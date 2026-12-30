"""fastapi-users wiring: JWT backend, user manager, permission-based guards."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi_users import BaseUserManager, FastAPIUsers, UUIDIDMixin
from fastapi_users.authentication import (
    AuthenticationBackend,
    BearerTransport,
    JWTStrategy,
)
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from pydantic import BaseModel

from app.config import settings
from app.db import get_async_session
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.user import User

# --- Transport + strategy ----------------------------------------------------

bearer_transport = BearerTransport(tokenUrl="auth/jwt/login")


class ObservedJWTStrategy(JWTStrategy):
    async def read_token(self, token, user_manager):
        user = await super().read_token(token, user_manager)
        from app.observability.diagnostics import account
        account(user)
        return user


def get_jwt_strategy() -> JWTStrategy:
    return ObservedJWTStrategy(
        secret=settings.jwt_secret,
        lifetime_seconds=settings.jwt_access_token_expires_min * 60,
    )


auth_backend = AuthenticationBackend(
    name="jwt",
    transport=bearer_transport,
    get_strategy=get_jwt_strategy,
)


# --- User database + manager -------------------------------------------------


async def get_user_db(
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> AsyncGenerator[SQLAlchemyUserDatabase, None]:
    # Reuse the request session. Holding a second connection for the JWT lookup
    # starves the pool when many authenticated requests arrive together.
    yield SQLAlchemyUserDatabase(session, User)


class UserManager(UUIDIDMixin, BaseUserManager[User, uuid.UUID]):
    reset_password_token_secret = settings.jwt_secret
    verification_token_secret = settings.jwt_secret

    async def on_after_register(self, user: User, request=None):
        print(f"[auth] Registered: {user.email} (role={user.role})")

    async def on_after_login(self, user: User, request=None, response=None):
        print(f"[auth] Login: {user.email}")


async def get_user_manager(
    user_db: Annotated[SQLAlchemyUserDatabase, Depends(get_user_db)],
) -> AsyncGenerator[UserManager, None]:
    yield UserManager(user_db)


# --- FastAPI Users instance --------------------------------------------------

fastapi_users = FastAPIUsers[User, uuid.UUID](get_user_manager, [auth_backend])

current_active_user = fastapi_users.current_user(active=True)
current_superuser = fastapi_users.current_user(active=True, superuser=True)


# --- Permission guards -------------------------------------------------------
# New system: check whether the user's Role contains a specific permission
# code (e.g. "runs.create"). Replaces the old require_viewer / require_tester /
# require_admin hierarchy.


def require_permission(*perms: str):
    """Dependency factory: require ALL of the listed permissions.

    Usage::

        @router.post("/api/runs")
        async def create_run(
            user: Annotated[User, Depends(require_permission("runs.create"))],
        ):
            ...
    """

    async def _guard(user: Annotated[User, Depends(current_active_user)]) -> User:
        if user.is_superuser:
            return user
        user_perms = set(user.permissions)
        missing = set(perms) - user_perms
        if missing:
            perms_list = ", ".join(sorted(missing))
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Недостаточно прав доступа ({perms_list})",
            )
        return user

    return _guard


def require_any_permission(*perms: str):
    """Dependency factory: require AT LEAST ONE of the listed permissions."""

    async def _guard(user: Annotated[User, Depends(current_active_user)]) -> User:
        if user.is_superuser:
            return user
        user_perms = set(user.permissions)
        if not (set(perms) & user_perms):
            perms_list = " | ".join(perms)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Недостаточно прав доступа ({perms_list})",
            )
        return user

    return _guard


# ── Permission shortcuts ─────────────────────────────────────────────────────
# PER-106 #10: the original ``require_viewer`` / ``require_tester``
# aliases were removed once every router migrated to the resource-
# specific permission codes (scenarios.create, test_data.edit, etc.).
# ``require_admin`` remains because every admin-only endpoint is by
# definition gated on the same ``users.view`` permission, and a single
# named shortcut makes the intent obvious at the call site.

require_admin = require_permission("users.view")


# ── Workspace access guard ───────────────────────────────────────────────────
# PER-106 #2/#3/#4: every workspace-scoped resource (runs / scenarios /
# test_data / knowledge / dashboards) must verify that the requesting
# user is a member of the workspace before listing, reading, creating,
# updating, or deleting. Several routers were filtering by ``workspace_id``
# without that check — a tester could pass a different workspace_id and
# read or write into it.
#
# Single helper, used everywhere, so the policy stays in one place and
# is easy to audit. Returns True/False rather than raising so callers
# can decide between 403 and 404 depending on whether they want to hide
# the workspace's existence.


async def is_workspace_member(
    session,
    user_id: "UUID",
    workspace_id: "UUID",
) -> bool:
    """True if ``user_id`` belongs to ``workspace_id`` as a member.

    Admins (superusers) are members of every workspace by definition —
    short-circuit to True. Non-admins must have an explicit
    ``workspace_members`` row.
    """
    from sqlalchemy import select
    from app.models.user import User as UserModel
    from app.models.workspace import WorkspaceMember

    user = await session.get(UserModel, user_id)
    if user is None:
        return False
    if user.is_superuser:
        return True
    stmt = select(WorkspaceMember).where(
        WorkspaceMember.user_id == user_id,
        WorkspaceMember.workspace_id == workspace_id,
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none() is not None


async def require_workspace_membership(
    session,
    user: "User",
    workspace_id: "UUID | None",
) -> None:
    """Raise 403 if the caller does not belong to ``workspace_id``.

    ``workspace_id=None`` is treated as "no workspace requested" and
    short-circuits to allow — callers wanting to forbid the workspace-
    less case should check explicitly.
    """
    if workspace_id is None:
        return
    ok = await is_workspace_member(session, user.id, workspace_id)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Вы не состоите в этом рабочем пространстве",
        )


# --- Refresh-token endpoint (PER-142) ----------------------------------------
# fastapi-users 14.x does NOT ship a refresh-token flow. The original
# `JWT_REFRESH_TOKEN_EXPIRES_DAYS=7` config was a placeholder that
# never had a code path — so every 15 minutes (default access lifetime)
# the user saw «Неверный email или пароль» and had to log in again.
#
# This implementation is deliberately the simplest viable refresh:
# the endpoint requires a currently-valid access token (via
# `current_active_user`) and mints a fresh one with the same full
# lifetime. The frontend interceptor must call it proactively
# (before the token actually expires) — there is no separate
# refresh-token storage to fall back on once the access has died.
#
# Trade-off: simpler ops (no refresh-token table, no httpOnly cookies,
# no rotation, no revocation list) at the cost of zero protection
# against a stolen long-lived refresh-token. For a dev tool / on-prem
# deployment where the alternative is an 8-hour access token AND no
# refresh at all, this is a strict improvement. Production hardening
# (cookie storage, rotation, revocation table) is a follow-up.

refresh_router = APIRouter(prefix="/auth/jwt", tags=["auth"])


class _RefreshOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


@refresh_router.post("/refresh", response_model=_RefreshOut)
async def refresh_access_token(
    user: Annotated[User, Depends(current_active_user)],
    strategy: Annotated[JWTStrategy, Depends(get_jwt_strategy)],
) -> _RefreshOut:
    """Issue a fresh access token for the authenticated user.

    Requires a currently-valid access token in the Authorization
    header (validated by `current_active_user`). Returns a new token
    with the full configured lifetime. The frontend is expected to
    call this proactively (before expiry) — once the access dies,
    refresh dies with it and the user must re-login.
    """
    new_token = await strategy.write_token(user)
    return _RefreshOut(access_token=new_token)

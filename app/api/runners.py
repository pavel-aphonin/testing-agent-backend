"""/api/runners — user-facing management of remote macOS Markov Agent nodes."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import current_active_user, require_workspace_membership
from app.db import get_async_session
from app.models.runner_node import RunnerNode
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.schemas.runner_node import (
    VALID_PROFILE_MODES,
    RunnerNodeCreate,
    RunnerNodeCreatedRead,
    RunnerNodeRead,
    RunnerNodeUpdate,
    default_supported_modes,
)

router = APIRouter(prefix="/api/runners", tags=["runners"])

# Allows remote macOS Markov Agent nodes on Vercel Cloud to enter 5.5-minute
# eco-sleep when idle (so Neon Postgres scales to zero at $0/mo) while keeping
# their badge Online ("В сети") in the UI.
HEARTBEAT_ONLINE_THRESHOLD_SEC = 420.0


def _compute_effective_status(node: RunnerNode, now: datetime) -> str:
    if not node.is_active:
        return "disabled"
    hb = node.last_heartbeat_at
    if hb is None:
        return "offline"
    if hb.tzinfo is None:
        hb = hb.replace(tzinfo=timezone.utc)
    if (now - hb).total_seconds() > HEARTBEAT_ONLINE_THRESHOLD_SEC:
        return "offline"
    if node.current_run_id is not None:
        return "busy"
    return "online"


def _extract_supported_modes(node: RunnerNode) -> list[str]:
    caps = node.capabilities_json
    if isinstance(caps, dict):
        raw_modes = caps.get("supported_modes")
        if isinstance(raw_modes, list) and raw_modes:
            cleaned = [str(m).strip() for m in raw_modes if str(m).strip()]
            if cleaned:
                return cleaned
    return default_supported_modes(node.profile_mode)


def _serialize_node(
    node: RunnerNode, now: datetime | None = None, *, owner: bool = True
) -> RunnerNodeRead:
    ref_now = now or datetime.now(timezone.utc)
    return RunnerNodeRead(
        id=node.id,
        workspace_id=node.workspace_id,
        created_by_id=node.created_by_id,
        name=node.name,
        is_shared=node.is_shared,
        token_prefix=node.token_prefix if owner else "",
        profile_mode=node.profile_mode,
        status=_compute_effective_status(node, ref_now),
        hostname=node.hostname if owner else None,
        os_info=node.os_info,
        chip_name=node.chip_name,
        ram_gb=node.ram_gb,
        capabilities_json=node.capabilities_json if owner else None,
        supported_modes=_extract_supported_modes(node),
        current_run_id=node.current_run_id if owner else None,
        last_heartbeat_at=node.last_heartbeat_at,
        is_active=node.is_active,
        created_at=node.created_at,
    )


def _resolve_workspace_uuid(
    workspace_id_query: UUID | None,
    x_workspace_id: str | None,
    body_workspace_id: UUID | None = None,
) -> UUID | None:
    if workspace_id_query is not None:
        return workspace_id_query
    if x_workspace_id and x_workspace_id.strip():
        try:
            return UUID(x_workspace_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Некорректный UUID в заголовке X-Workspace-Id",
            ) from exc
    return body_workspace_id


def _resolve_public_server_url(request: Request) -> str:
    xf_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    xf_host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or ""
    ).split(",")[0].strip()
    if xf_proto and xf_host:
        return f"{xf_proto}://{xf_host}".rstrip("/")
    if xf_host and request.url.scheme:
        return f"{request.url.scheme}://{xf_host}".rstrip("/")
    return str(request.base_url).rstrip("/")


async def _ensure_node_access(
    session: AsyncSession,
    user: User,
    node: RunnerNode,
) -> None:
    if node.created_by_id is not None and node.created_by_id != user.id:
        raise HTTPException(403, "Only the owner can manage this Mac")
    if node.created_by_id is None and not user.is_superuser:
        raise HTTPException(403, "Administrator required")
    if user.is_superuser and node.workspace_id is None:
        return
    if node.workspace_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Глобальные агенты доступны только администраторам",
        )
    await require_workspace_membership(session, user, node.workspace_id)


@router.get("", response_model=list[RunnerNodeRead])
async def list_runners(
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = Query(default=None),
    x_workspace_id: Annotated[str | None, Header(alias="X-Workspace-Id")] = None,
) -> list[RunnerNodeRead]:
    """List runner nodes for the active workspace (plus global nodes for superusers)."""
    ws_id = _resolve_workspace_uuid(workspace_id, x_workspace_id)
    stmt = select(RunnerNode).where(
        or_(RunnerNode.is_shared.is_(True), RunnerNode.created_by_id == user.id)
    )

    if ws_id is not None:
        await require_workspace_membership(session, user, ws_id)
        if user.is_superuser:
            stmt = stmt.where(
                or_(
                    RunnerNode.workspace_id == ws_id,
                    RunnerNode.workspace_id.is_(None),
                )
            )
        else:
            stmt = stmt.where(RunnerNode.workspace_id == ws_id)
    elif not user.is_superuser:
        ws_rows = (
            await session.execute(
                select(WorkspaceMember.workspace_id).where(
                    WorkspaceMember.user_id == user.id
                )
            )
        ).all()
        ws_ids = [r[0] for r in ws_rows]
        if not ws_ids:
            return []
        stmt = stmt.where(RunnerNode.workspace_id.in_(ws_ids))

    stmt = stmt.order_by(RunnerNode.created_at.desc())
    nodes = (await session.execute(stmt)).scalars().all()
    now = datetime.now(timezone.utc)
    return [_serialize_node(n, now, owner=n.created_by_id == user.id) for n in nodes]


@router.post(
    "",
    response_model=RunnerNodeCreatedRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_runner(
    payload: RunnerNodeCreate,
    request: Request,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = Query(default=None),
    x_workspace_id: Annotated[str | None, Header(alias="X-Workspace-Id")] = None,
) -> RunnerNodeCreatedRead:
    """Register a new macOS runner node and mint a one-time pairing token."""
    clean_name = payload.name.strip()
    if not clean_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Название агента не может быть пустым",
        )

    profile_mode = (payload.profile_mode or "core_only").strip().lower()
    if profile_mode not in VALID_PROFILE_MODES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"Недопустимый профиль '{profile_mode}'. "
                f"Допустимые значения: {', '.join(VALID_PROFILE_MODES)}"
            ),
        )

    ws_id = _resolve_workspace_uuid(
        workspace_id, x_workspace_id, payload.workspace_id
    )
    if ws_id is None and not user.is_superuser:
        first_ws = (
            await session.execute(
                select(WorkspaceMember.workspace_id)
                .where(WorkspaceMember.user_id == user.id)
                .limit(1)
            )
        ).scalar_one_or_none()
        if first_ws is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Не указано рабочее пространство (передайте X-Workspace-Id или workspace_id)",
            )
        ws_id = first_ws

    ws_name = "Global"
    if ws_id is not None:
        await require_workspace_membership(session, user, ws_id)
        ws = await session.get(Workspace, ws_id)
        if ws is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Рабочее пространство не найдено",
            )
        ws_name = ws.name

    raw_token = f"mkv_live_{secrets.token_hex(24)}"
    token_prefix = f"{raw_token[:17]}..."
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    node = RunnerNode(
        workspace_id=ws_id,
        created_by_id=user.id,
        name=clean_name,
        is_shared=ws_id is None,
        token_prefix=token_prefix,
        token_hash=token_hash,
        profile_mode=profile_mode,
        status="offline",
        capabilities_json={
            "supported_modes": default_supported_modes(profile_mode),
        },
        is_active=True,
    )
    session.add(node)
    await session.commit()
    await session.refresh(node)

    api_server_url = _resolve_public_server_url(request)
    pairing_uri = (
        f"markov://connect"
        f"?server={quote(api_server_url, safe='')}"
        f"&token={quote(raw_token, safe='')}"
        f"&name={quote(node.name, safe='')}"
        f"&workspace={quote(ws_name, safe='')}"
    )

    base_read = _serialize_node(node)
    return RunnerNodeCreatedRead(
        **base_read.model_dump(),
        token=raw_token,
        pairing_uri=pairing_uri,
        server_url=api_server_url,
    )


@router.patch("/{node_id}", response_model=RunnerNodeRead)
async def update_runner(
    node_id: UUID,
    payload: RunnerNodeUpdate,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> RunnerNodeRead:
    """Update runner display name, profile mode, or active state."""
    node = await session.get(RunnerNode, node_id, with_for_update=True)
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Агент не найден",
        )
    await _ensure_node_access(session, user, node)

    if payload.is_shared is not None:
        if node.current_run_id is not None and node.is_shared != payload.is_shared:
            raise HTTPException(409, "Wait for the current run to finish")
        if node.workspace_id is None or node.created_by_id != user.id:
            raise HTTPException(403, "Personal workspace runner required")
        node.is_shared = payload.is_shared

    if payload.name is not None:
        clean_name = payload.name.strip()
        if not clean_name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Название агента не может быть пустым",
            )
        node.name = clean_name

    if payload.profile_mode is not None:
        pm = payload.profile_mode.strip().lower()
        if pm not in VALID_PROFILE_MODES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Недопустимый профиль '{pm}'",
            )
        node.profile_mode = pm

    if payload.is_active is not None:
        node.is_active = payload.is_active
        if not payload.is_active:
            node.current_run_id = None
            node.status = "offline"

    await session.commit()
    await session.refresh(node)
    return _serialize_node(node)


@router.delete("/{node_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_runner(
    node_id: UUID,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> None:
    """Revoke and delete a runner node."""
    node = await session.get(RunnerNode, node_id, with_for_update=True)
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Агент не найден",
        )
    await _ensure_node_access(session, user, node)
    if node.current_run_id is not None:
        raise HTTPException(409, "Wait for the current run to finish")
    await session.delete(node)
    await session.commit()

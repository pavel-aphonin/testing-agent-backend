"""Reference dictionary endpoints + user table preferences.

GET endpoints are open to any authenticated user (frontend pickers
need them). POST/PATCH/DELETE require ``dictionaries.*`` permissions.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import current_active_user, require_permission
from app.db import get_async_session
from app.i18n_content import localize_ref_item, pick_request_lang
from app.models.defect import (
    DefectPriorityRef,
    DefectSeverityRef,
)
from app.models.reference import (
    RefActionType,
    RefAppCategory,
    RefAppStatus,
    RefDefectKind,
    RefDefectStatus,
    RefDeviceType,
    RefExplorationMode,
    RefLlmProvider,
    RefOsVersion,
    RefPlatform,
    RefRunStatus,
    RefTestDataType,
    WorkspaceActionSetting,
)
from app.models.user import User
from app.models.user_table_pref import UserTablePref
from app.models.workspace import WorkspaceMember, WsRole

router = APIRouter(prefix="/api/reference", tags=["reference"])
prefs_router = APIRouter(prefix="/api/me/table-prefs", tags=["table-prefs"])


# ── Schemas ──────────────────────────────────────────────────────────────────

class _RefBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    code: str
    name: str
    is_active: bool = True


class PlatformRead(_RefBase):
    sort_order: int = 0
    is_system: bool = False


class OsVersionRead(_RefBase):
    platform_code: str
    is_system: bool = False


class DeviceTypeRead(_RefBase):
    platform_code: str
    is_system: bool = False


class ActionTypeRead(_RefBase):
    description: str | None = None
    platform_scope: str = "universal"
    is_system: bool = True
    # PER-111 v2: JSON Schema for this action's args. ``{}`` means
    # "no arguments". Worker uses this to build response_format so
    # the LLM can't pick the action with wrong arguments. Admin edits
    # via the reference UI flow through the same field.
    arguments_schema: dict = {}


class ActionTypeUpdate(BaseModel):
    """PATCH payload for admin-edit of action types — only the fields
    that can change at runtime. ``code`` / ``platform_scope`` /
    ``is_system`` are immutable for system actions."""
    name: str | None = None
    description: str | None = None
    is_active: bool | None = None
    arguments_schema: dict | None = None


class TestDataTypeRead(_RefBase):
    is_system: bool = True


class AppCategoryRead(_RefBase):
    icon: str | None = None
    sort_order: int = 0
    is_system: bool = False


class _CreateBase(BaseModel):
    code: str
    name: str
    is_active: bool = True


class PlatformCreate(_CreateBase):
    sort_order: int = 0


class OsVersionCreate(_CreateBase):
    platform_code: str


class DeviceTypeCreate(_CreateBase):
    platform_code: str


class ActionTypeCreate(_CreateBase):
    description: str | None = None
    platform_scope: str = "universal"
    arguments_schema: dict = {}


class TestDataTypeCreate(_CreateBase):
    pass


class AppCategoryCreate(_CreateBase):
    icon: str | None = None
    sort_order: int = 0


# PER-120: shared shape for ref_defect_priorities / ref_defect_severities.
# Both reference tables expose the same columns (name + alias-style code
# + colour + free-form description + sort_order) so the admin UI can
# render them with one component. The only difference between Priority
# and Severity is the table they back; everything below is identical.


class _DefectRefRead(_RefBase):
    color: str = "#8c8c8c"
    description: str = ""
    sort_order: int = 0
    is_system: bool = False


class _DefectRefCreate(_CreateBase):
    color: str = "#8c8c8c"
    description: str = ""
    sort_order: int = 0


class DefectPriorityReadAdmin(_DefectRefRead):
    pass


class DefectSeverityReadAdmin(_DefectRefRead):
    pass


class DefectPriorityCreate(_DefectRefCreate):
    pass


class DefectSeverityCreate(_DefectRefCreate):
    pass


class ReorderPayload(BaseModel):
    """Body for the drag-and-drop reorder endpoint: just the ordered
    list of row ids. The backend overwrites ``sort_order`` with the
    index in this list so the client can be entirely declarative —
    it tells us what the new order looks like, not how to mutate
    individual rows."""
    ids: list[UUID]


# ── List endpoints (open to any user) ────────────────────────────────────────

@router.get("/platforms", response_model=list[PlatformRead])
async def list_platforms(
    request: Request,
    _u: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    lang = pick_request_lang(request)
    r = await session.execute(select(RefPlatform).order_by(RefPlatform.sort_order, RefPlatform.name))
    return [localize_ref_item("platforms", row, lang) for row in r.scalars().all()]


@router.get("/os-versions", response_model=list[OsVersionRead])
async def list_os_versions(
    request: Request,
    _u: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    platform: str | None = None,
):
    lang = pick_request_lang(request)
    q = select(RefOsVersion)
    if platform:
        q = q.where(RefOsVersion.platform_code == platform)
    q = q.order_by(RefOsVersion.name)
    r = await session.execute(q)
    return [localize_ref_item("os-versions", row, lang) for row in r.scalars().all()]


@router.get("/device-types", response_model=list[DeviceTypeRead])
async def list_device_types(
    request: Request,
    _u: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    platform: str | None = None,
):
    lang = pick_request_lang(request)
    q = select(RefDeviceType)
    if platform:
        q = q.where(RefDeviceType.platform_code == platform)
    q = q.order_by(RefDeviceType.name)
    r = await session.execute(q)
    return [localize_ref_item("device-types", row, lang) for row in r.scalars().all()]


@router.get("/action-types", response_model=list[ActionTypeRead])
async def list_action_types(
    request: Request,
    _u: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    platform: str | None = None,
):
    lang = pick_request_lang(request)
    q = select(RefActionType)
    if platform:
        q = q.where(
            (RefActionType.platform_scope == platform)
            | (RefActionType.platform_scope == "universal")
        )
    q = q.order_by(RefActionType.name)
    r = await session.execute(q)
    return [localize_ref_item("action-types", row, lang) for row in r.scalars().all()]


@router.get("/test-data-types", response_model=list[TestDataTypeRead])
async def list_test_data_types(
    request: Request,
    _u: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    lang = pick_request_lang(request)
    r = await session.execute(select(RefTestDataType).order_by(RefTestDataType.name))
    return [localize_ref_item("test-data-types", row, lang) for row in r.scalars().all()]


@router.get("/app-categories", response_model=list[AppCategoryRead])
async def list_app_categories(
    request: Request,
    _u: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    active_only: bool = False,
):
    lang = pick_request_lang(request)
    q = select(RefAppCategory)
    if active_only:
        q = q.where(RefAppCategory.is_active.is_(True))
    q = q.order_by(RefAppCategory.sort_order, RefAppCategory.name)
    r = await session.execute(q)
    return [localize_ref_item("app-categories", row, lang) for row in r.scalars().all()]


@router.get(
    "/defect-priorities",
    response_model=list[DefectPriorityReadAdmin],
)
async def list_defect_priorities(
    request: Request,
    _u: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    active_only: bool = False,
):
    """List defect-priority reference rows in admin order (lowest
    ``sort_order`` first, i.e. most urgent on top)."""
    lang = pick_request_lang(request)
    q = select(DefectPriorityRef)
    if active_only:
        q = q.where(DefectPriorityRef.is_active.is_(True))
    q = q.order_by(DefectPriorityRef.sort_order, DefectPriorityRef.name)
    rows = (await session.execute(q)).scalars().all()
    return [localize_ref_item("defect-priorities", row, lang) for row in rows]


@router.get(
    "/defect-severities",
    response_model=list[DefectSeverityReadAdmin],
)
async def list_defect_severities(
    request: Request,
    _u: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    active_only: bool = False,
):
    """List defect-severity reference rows in admin order."""
    lang = pick_request_lang(request)
    q = select(DefectSeverityRef)
    if active_only:
        q = q.where(DefectSeverityRef.is_active.is_(True))
    q = q.order_by(DefectSeverityRef.sort_order, DefectSeverityRef.name)
    rows = (await session.execute(q)).scalars().all()
    return [localize_ref_item("defect-severities", row, lang) for row in rows]


def _make_styled_list_route(model, prefix: str) -> None:
    @router.get(f"/{prefix}", response_model=list[_DefectRefRead])
    async def _list_styled(
        request: Request,
        _u: Annotated[User, Depends(current_active_user)],
        session: Annotated[AsyncSession, Depends(get_async_session)],
        active_only: bool = False,
    ):
        lang = pick_request_lang(request)
        q = select(model)
        if active_only:
            q = q.where(model.is_active.is_(True))
        q = q.order_by(model.sort_order, model.name)
        rows = (await session.execute(q)).scalars().all()
        return [localize_ref_item(prefix, row, lang) for row in rows]


_make_styled_list_route(RefDefectKind, "defect-kinds")
_make_styled_list_route(RefDefectStatus, "defect-statuses")
_make_styled_list_route(RefExplorationMode, "exploration-modes")
_make_styled_list_route(RefRunStatus, "run-statuses")
_make_styled_list_route(RefAppStatus, "app-statuses")
_make_styled_list_route(RefLlmProvider, "llm-providers")


# ── Generic mutation handler factory ─────────────────────────────────────────
# Admin CRUD for each ref table is largely identical. Factories below
# build the routes to avoid 200+ lines of copy-paste.

def _make_admin_routes(model, prefix: str, create_schema, read_schema):
    # With ``from __future__ import annotations`` all type hints become
    # strings at function-definition time. FastAPI's OpenAPI generator
    # tries to resolve ``"create_schema"`` and fails because that's a
    # local variable of this factory, not a module-level symbol — which
    # used to silently work until /openapi.json got exercised by the
    # new Settings → API tab. Fix: rewrite the annotation with the real
    # class object immediately after defining the function, so FastAPI
    # reads the actual Pydantic model via ``get_type_hints`` / direct
    # ``__annotations__`` access.
    async def _create(
        payload,  # annotation patched below
        _u: Annotated[User, Depends(require_permission("dictionaries.create"))],
        session: Annotated[AsyncSession, Depends(get_async_session)],
    ):
        exists = await session.execute(select(model).where(model.code == payload.code))
        if exists.scalar_one_or_none():
            raise HTTPException(409, "Запись с таким кодом уже существует")
        obj = model(**payload.model_dump())
        session.add(obj)
        await session.commit()
        await session.refresh(obj)
        return obj

    _create.__annotations__["payload"] = create_schema
    router.post(f"/{prefix}", response_model=read_schema, status_code=201)(_create)

    @router.patch(f"/{prefix}/{{item_id}}", response_model=read_schema)
    async def _update(
        item_id: UUID,
        payload: dict,
        _u: Annotated[User, Depends(require_permission("dictionaries.edit"))],
        session: Annotated[AsyncSession, Depends(get_async_session)],
    ):
        obj = await session.get(model, item_id)
        if obj is None:
            raise HTTPException(404, "Запись не найдена")
        is_sys = bool(getattr(obj, "is_system", False))
        for k, v in payload.items():
            if k == "id" or not hasattr(obj, k):
                continue
            if k == "is_system":
                if is_sys and not bool(v):
                    raise HTTPException(400, "Признак системной записи нельзя изменить")
                continue
            if k == "code":
                if is_sys and v != obj.code:
                    raise HTTPException(400, "Код системной записи нельзя изменить")
                if v != obj.code:
                    clash = await session.execute(
                        select(model).where(model.code == v, model.id != item_id)
                    )
                    if clash.scalar_one_or_none() is not None:
                        raise HTTPException(409, "Запись с таким кодом уже существует")
            setattr(obj, k, v)
        await session.commit()
        await session.refresh(obj)
        return obj

    @router.delete(f"/{prefix}/{{item_id}}", status_code=204)
    async def _delete(
        item_id: UUID,
        _u: Annotated[User, Depends(require_permission("dictionaries.delete"))],
        session: Annotated[AsyncSession, Depends(get_async_session)],
    ):
        obj = await session.get(model, item_id)
        if obj is None:
            raise HTTPException(404, "Запись не найдена")

        # App categories have special delete semantics: we allow removing
        # even the system-seeded rows if nothing uses them. The referenced
        # check queries AppPackage.category against this row's code — any
        # hit means some package in the catalog points at this category
        # and we'd leave it orphaned.
        if model is RefAppCategory:
            from app.models.app_package import AppPackage
            q = await session.execute(
                select(AppPackage.id, AppPackage.name)
                .where(AppPackage.category == obj.code)
                .limit(5)
            )
            using = q.all()
            if using:
                names = ", ".join(f"«{n}»" for _, n in using[:3])
                more = "" if len(using) < 4 else f" и ещё {len(using) - 3}"
                raise HTTPException(
                    409,
                    (
                        f"Нельзя удалить категорию — её используют приложения: "
                        f"{names}{more}. Сначала переведите их в другую "
                        f"категорию или удалите сами приложения."
                    ),
                )
            # No references → category can go even if it was a system seed.
            await session.delete(obj)
            await session.commit()
            return

        if hasattr(obj, "is_system") and obj.is_system:
            raise HTTPException(400, "Системные записи нельзя удалить")
        await session.delete(obj)
        await session.commit()


_make_admin_routes(RefPlatform, "platforms", PlatformCreate, PlatformRead)
_make_admin_routes(RefOsVersion, "os-versions", OsVersionCreate, OsVersionRead)
_make_admin_routes(RefDeviceType, "device-types", DeviceTypeCreate, DeviceTypeRead)
_make_admin_routes(RefActionType, "action-types", ActionTypeCreate, ActionTypeRead)
_make_admin_routes(RefTestDataType, "test-data-types", TestDataTypeCreate, TestDataTypeRead)
_make_admin_routes(RefAppCategory, "app-categories", AppCategoryCreate, AppCategoryRead)
_make_admin_routes(
    DefectPriorityRef, "defect-priorities",
    DefectPriorityCreate, DefectPriorityReadAdmin,
)
_make_admin_routes(
    DefectSeverityRef, "defect-severities",
    DefectSeverityCreate, DefectSeverityReadAdmin,
)
_make_admin_routes(RefDefectKind, "defect-kinds", _DefectRefCreate, _DefectRefRead)
_make_admin_routes(RefDefectStatus, "defect-statuses", _DefectRefCreate, _DefectRefRead)
_make_admin_routes(RefExplorationMode, "exploration-modes", _DefectRefCreate, _DefectRefRead)
_make_admin_routes(RefRunStatus, "run-statuses", _DefectRefCreate, _DefectRefRead)
_make_admin_routes(RefAppStatus, "app-statuses", _DefectRefCreate, _DefectRefRead)
_make_admin_routes(RefLlmProvider, "llm-providers", _DefectRefCreate, _DefectRefRead)


def _make_reorder_route(model, prefix: str) -> None:
    """Drag-and-drop reorder: the client posts the ordered list of
    ids; backend rewrites ``sort_order`` to the index of each id in
    the list. Atomic — either every row gets its new index or the
    transaction rolls back."""

    @router.put(f"/{prefix}/reorder", status_code=204)
    async def _reorder(
        payload: ReorderPayload,
        _u: Annotated[User, Depends(require_permission("dictionaries.edit"))],
        session: Annotated[AsyncSession, Depends(get_async_session)],
    ) -> None:
        # Fetch all rows in one round-trip and key by id so we don't
        # do N selects.
        rows = (
            await session.execute(select(model).where(model.id.in_(payload.ids)))
        ).scalars().all()
        by_id = {r.id: r for r in rows}
        missing = [pid for pid in payload.ids if pid not in by_id]
        if missing:
            raise HTTPException(
                404, "В списке сортировки указаны несуществующие записи",
            )
        for i, pid in enumerate(payload.ids):
            by_id[pid].sort_order = i
        await session.commit()


_make_reorder_route(DefectPriorityRef, "defect-priorities")
_make_reorder_route(DefectSeverityRef, "defect-severities")
_make_reorder_route(RefDefectKind, "defect-kinds")
_make_reorder_route(RefDefectStatus, "defect-statuses")
_make_reorder_route(RefExplorationMode, "exploration-modes")
_make_reorder_route(RefRunStatus, "run-statuses")
_make_reorder_route(RefAppStatus, "app-statuses")
_make_reorder_route(RefLlmProvider, "llm-providers")


# ── Workspace action settings ────────────────────────────────────────────────

async def _check_ws_action_settings_access(
    ws_id: UUID,
    user: User,
    session: AsyncSession,
    *,
    require_moderator: bool = False,
) -> None:
    if user.is_superuser or "dictionaries.edit" in (user.permissions or []):
        return
    res = await session.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == ws_id,
            WorkspaceMember.user_id == user.id,
        )
    )
    member = res.scalar_one_or_none()
    if member is None:
        raise HTTPException(403, "Вы не состоите в этом рабочем пространстве")
    if require_moderator and member.role not in (
        WsRole.OWNER.value,
        WsRole.MODERATOR.value,
    ):
        raise HTTPException(
            403,
            "Требуется роль владельца или модератора рабочего пространства",
        )


@router.get("/workspaces/{ws_id}/action-settings")
async def list_ws_action_settings(
    ws_id: UUID,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> list[dict]:
    await _check_ws_action_settings_access(ws_id, user, session, require_moderator=False)
    r = await session.execute(
        select(WorkspaceActionSetting).where(WorkspaceActionSetting.workspace_id == ws_id)
    )
    rows = r.scalars().all()
    return [
        {
            "id": str(s.id),
            "workspace_id": str(s.workspace_id),
            "action_type_id": str(s.action_type_id),
            "is_enabled": s.is_enabled,
        }
        for s in rows
    ]


@router.put("/workspaces/{ws_id}/action-settings")
async def upsert_ws_action_setting(
    ws_id: UUID,
    payload: dict,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    await _check_ws_action_settings_access(ws_id, user, session, require_moderator=True)
    raw_type_id = payload.get("action_type_id")
    if not raw_type_id:
        raise HTTPException(422, "Не указан идентификатор типа действия")
    try:
        type_id = UUID(str(raw_type_id))
    except ValueError as exc:
        raise HTTPException(422, "Некорректный идентификатор типа действия") from exc
    enabled = bool(payload.get("is_enabled", True))
    r = await session.execute(
        select(WorkspaceActionSetting).where(
            WorkspaceActionSetting.workspace_id == ws_id,
            WorkspaceActionSetting.action_type_id == type_id,
        )
    )
    existing = r.scalar_one_or_none()
    if existing is None:
        existing = WorkspaceActionSetting(
            workspace_id=ws_id, action_type_id=type_id, is_enabled=enabled,
        )
        session.add(existing)
    else:
        existing.is_enabled = enabled
    await session.commit()
    return {"action_type_id": str(type_id), "is_enabled": enabled}


# ── User table preferences ───────────────────────────────────────────────────

@prefs_router.get("/{table_key}")
async def get_prefs(
    table_key: str,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    r = await session.execute(
        select(UserTablePref).where(
            UserTablePref.user_id == user.id,
            UserTablePref.table_key == table_key,
        )
    )
    row = r.scalar_one_or_none()
    return row.prefs if row else {}


@prefs_router.put("/{table_key}")
async def set_prefs(
    table_key: str,
    payload: dict,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    r = await session.execute(
        select(UserTablePref).where(
            UserTablePref.user_id == user.id,
            UserTablePref.table_key == table_key,
        )
    )
    row = r.scalar_one_or_none()
    if row is None:
        row = UserTablePref(user_id=user.id, table_key=table_key, prefs=payload)
        session.add(row)
    else:
        row.prefs = payload
    await session.commit()
    return payload

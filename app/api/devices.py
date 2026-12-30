"""/api/devices and /api/admin/devices — Emulators & Physical Devices dictionary.

Manages 4 device categories:
- Cloud emulators   (scope="cloud", device_kind="emulator")  — shared across workspace
- Local emulators   (scope="local", device_kind="emulator")  — private to owner_user_id
- Cloud physical    (scope="cloud", device_kind="physical")  — shared across workspace
- Local physical    (scope="local", device_kind="physical")  — private to owner_user_id
"""

from __future__ import annotations

import json
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import current_active_user, require_workspace_membership
from app.db import get_async_session
from app.models.device_config import DeviceConfig
from app.models.runner_node import RunnerNode
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.redis_bus import get_redis
from app.schemas.run import (
    DeviceConfigCreate,
    DeviceConfigRead,
    DeviceConfigUpdate,
    DiscoveredDeviceItem,
    SimulatorConfigReport,
    SimulatorDeviceType,
    SimulatorRuntime,
)

logger = logging.getLogger(__name__)

admin_router = APIRouter(prefix="/api/admin/devices", tags=["devices"])
public_router = APIRouter(prefix="/api/devices", tags=["devices"])

_PROTECTED_UDID_PREFIXES: tuple[str, ...] = (
    "92002923-",
    "9202a70d-",
    "00505e35-",
    "e8293292-",
)

_PROTECTED_NAME_SUBSTRINGS: tuple[str, ...] = (
    "qa еда",
    "qa_еда",
    "qa-еда",
    "еда qa",
    "qa food",
    "qa_food",
    "qa-food",
    "food qa",
    "food_",
    "codex_",
    "pixel_10_pro_xl",
    "pixel 10 pro xl",
)


def is_protected_target(name: str | None = None, udid: str | None = None) -> bool:
    """Hard safety rule: never expose or mutate protected QA devices."""
    low_udid = (udid or "").strip().lower()
    if low_udid and any(low_udid.startswith(p) for p in _PROTECTED_UDID_PREFIXES):
        return True
    low_name = (name or "").strip().lower()
    if low_name and any(tok in low_name for tok in _PROTECTED_NAME_SUBSTRINGS):
        return True
    if low_udid and any(tok in low_udid for tok in _PROTECTED_NAME_SUBSTRINGS):
        return True
    return False


def _resolve_ws_id(
    workspace_id_q: UUID | None,
    x_workspace_id: str | None,
    body_ws_id: UUID | None = None,
) -> UUID | None:
    if workspace_id_q is not None:
        return workspace_id_q
    if x_workspace_id and x_workspace_id.strip():
        try:
            return UUID(x_workspace_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Некорректный UUID в заголовке X-Workspace-Id",
            ) from exc
    return body_ws_id


def _has_cloud_manage_perm(user: User, perm: str) -> bool:
    if user.is_superuser:
        return True
    perms = getattr(user, "_permissions", None) or getattr(user, "permissions", None) or []
    return perm in perms or "dictionaries.edit" in perms or getattr(user, "role", "") == "admin"


def _visibility_clause(user: User, ws_id: UUID | None):
    """Build SQLAlchemy WHERE clause enforcing:
    - scope == 'local' -> ONLY owner_user_id == user.id
    - scope == 'cloud' -> workspace_id == ws_id OR workspace_id IS NULL
    """
    local_clause = and_(
        DeviceConfig.scope == "local",
        DeviceConfig.owner_user_id == user.id,
        or_(DeviceConfig.workspace_id == ws_id, DeviceConfig.workspace_id.is_(None)),
    )
    if ws_id is not None:
        cloud_clause = and_(
            DeviceConfig.scope == "cloud",
            or_(
                DeviceConfig.workspace_id == ws_id,
                DeviceConfig.workspace_id.is_(None),
            ),
        )
    else:
        cloud_clause = and_(
            DeviceConfig.scope == "cloud",
            DeviceConfig.workspace_id.is_(None),
        )
    visible_nodes = select(RunnerNode.id).where(
        or_(RunnerNode.workspace_id == ws_id, RunnerNode.workspace_id.is_(None)),
        or_(RunnerNode.is_shared.is_(True), RunnerNode.created_by_id == user.id),
    )
    return and_(
        DeviceConfig.provisioning_state != "pending_delete",
        or_(DeviceConfig.runner_node_id.is_(None), DeviceConfig.runner_node_id.in_(visible_nodes)),
        or_(cloud_clause, local_clause),
    )


async def ensure_user_can_use_device(
    session: AsyncSession,
    user: User,
    device: DeviceConfig,
) -> None:
    """Enforce strict isolation on Run creation:
    - Local devices can ONLY be used by owner_user_id.
    - Cloud workspace devices require membership in that workspace.
    """
    if device.runner_node_id is not None:
        node = await session.get(RunnerNode, device.runner_node_id)
        if (not node or (node.workspace_id and node.workspace_id != device.workspace_id)
                or (not node.is_shared and node.created_by_id != user.id)):
            raise HTTPException(403, "Computer unavailable")
    if device.provisioning_state == "pending_delete":
        raise HTTPException(400, "Выбранное устройство удаляется")
    if device.scope == "local":
        if device.owner_user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Локальное устройство доступно только его владельцу",
            )
        return
    if device.workspace_id is not None and not user.is_superuser:
        await require_workspace_membership(session, user, device.workspace_id)


# ────────────────────────── public (active devices for New Run modal) ──


@public_router.get("", response_model=list[DeviceConfigRead])
async def list_active_devices(
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = Query(default=None),
    x_workspace_id: Annotated[str | None, Header(alias="X-Workspace-Id")] = None,
) -> list[DeviceConfig]:
    """Return active cloud (workspace) + user's own local emulators and physical devices."""
    ws_id = _resolve_ws_id(workspace_id, x_workspace_id)
    if ws_id is not None and not user.is_superuser:
        await require_workspace_membership(session, user, ws_id)

    result = await session.execute(
        select(DeviceConfig)
        .where(
            DeviceConfig.is_active.is_(True),
            _visibility_clause(user, ws_id),
        )
        .order_by(
            DeviceConfig.scope.asc(),
            DeviceConfig.device_kind.asc(),
            DeviceConfig.platform.asc(),
            DeviceConfig.name.asc(),
            DeviceConfig.device_type.asc(),
        )
    )
    return [
        d
        for d in result.scalars().all()
        if not is_protected_target(d.name, d.target_udid)
    ]


# ──────────────────────────── dictionary CRUD (cloud + personal local) ──


@admin_router.get("", response_model=list[DeviceConfigRead])
async def list_all_devices(
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = Query(default=None),
    x_workspace_id: Annotated[str | None, Header(alias="X-Workspace-Id")] = None,
) -> list[DeviceConfig]:
    ws_id = _resolve_ws_id(workspace_id, x_workspace_id)
    if ws_id is not None and not user.is_superuser:
        await require_workspace_membership(session, user, ws_id)

    result = await session.execute(
        select(DeviceConfig)
        .where(_visibility_clause(user, ws_id))
        .order_by(
            DeviceConfig.scope.asc(),
            DeviceConfig.device_kind.asc(),
            DeviceConfig.platform.asc(),
            DeviceConfig.name.asc(),
            DeviceConfig.device_type.asc(),
        )
    )
    return [
        d
        for d in result.scalars().all()
        if not is_protected_target(d.name, d.target_udid)
    ]


@admin_router.post(
    "",
    response_model=DeviceConfigRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_device_config(
    payload: DeviceConfigCreate,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = Query(default=None),
    x_workspace_id: Annotated[str | None, Header(alias="X-Workspace-Id")] = None,
) -> DeviceConfig:
    ws_id = _resolve_ws_id(workspace_id, x_workspace_id, payload.workspace_id)
    if ws_id is not None and not user.is_superuser:
        await require_workspace_membership(session, user, ws_id)

    scope = payload.scope
    device_kind = payload.device_kind
    clean_udid = (payload.target_udid or "").strip() or None
    clean_name = (payload.name or "").strip() or f"{payload.device_type} · {payload.os_version}"

    if is_protected_target(clean_name, clean_udid):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Защищённое устройство не может быть добавлено в справочник",
        )

    if scope == "cloud":
        if not _has_cloud_manage_perm(user, "devices.create"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Недостаточно прав для добавления облачных устройств рабочего пространства",
            )
    if device_kind == "physical" and not clean_udid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Для физического устройства необходимо указать серийный номер или UDID",
        )

    # Validate runner_node_id ownership if supplied
    resolved_runner_id = payload.runner_node_id
    if resolved_runner_id is not None:
        node = await session.get(RunnerNode, resolved_runner_id)
        if node is None:
            raise HTTPException(404, "Узел агента не найден")
        if node.workspace_id and node.workspace_id != ws_id:
            raise HTTPException(403, "Computer belongs to another workspace")
        if scope == "cloud" and not node.is_shared:
            raise HTTPException(403, "Share this computer before adding team devices")
        if scope == "local" and node.created_by_id != user.id:
            raise HTTPException(403, "Локальное устройство можно привязать только к своему узлу агента")
    elif scope == "local":
        # Automatically bind to user's active RunnerNode in this workspace if present
        personal_node = (
            await session.execute(
                select(RunnerNode)
                .where(
                    RunnerNode.created_by_id == user.id,
                    RunnerNode.workspace_id == ws_id,
                    RunnerNode.is_active.is_(True),
                )
                .order_by(RunnerNode.last_heartbeat_at.desc().nullslast())
                .limit(1)
            )
        ).scalar_one_or_none()
        if personal_node is not None:
            resolved_runner_id = personal_node.id

    # Pre-populate installed_apps_json if attaching an already-discovered target_udid
    initial_apps: list[dict] = []
    initial_status: str | None = None
    if clean_udid:
        avail = await _collect_available_report(session, user, ws_id)
        for disc in avail.discovered_devices:
            if disc.target_udid == clean_udid:
                initial_apps = [a.model_dump() for a in disc.installed_apps]
                initial_status = disc.state
                break

    prov_state = "ready" if clean_udid else "provisioning"

    device = DeviceConfig(
        name=clean_name,
        device_kind=device_kind,
        scope=scope,
        workspace_id=ws_id,
        owner_user_id=user.id,
        runner_node_id=resolved_runner_id,
        platform=payload.platform.strip().lower(),
        device_type=payload.device_type.strip(),
        device_identifier=payload.device_identifier.strip(),
        os_version=payload.os_version.strip(),
        os_identifier=payload.os_identifier.strip(),
        target_udid=clean_udid,
        provisioning_state=prov_state,
        status_detail=initial_status,
        installed_apps_json=initial_apps,
        is_active=payload.is_active,
        created_by_user_id=user.id,
    )
    session.add(device)
    await session.commit()
    await session.refresh(device)
    return device


@admin_router.patch("/{device_id}", response_model=DeviceConfigRead)
async def update_device_config(
    device_id: UUID,
    payload: DeviceConfigUpdate,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> DeviceConfig:
    device = await session.get(DeviceConfig, device_id)
    if device is None or device.provisioning_state == "pending_delete":
        raise HTTPException(404, "Устройство не найдено")

    await ensure_user_can_use_device(session, user, device)
    if device.scope == "local":
        if device.owner_user_id != user.id:
            raise HTTPException(403, "Локальное устройство доступно только его владельцу")
    else:
        if not _has_cloud_manage_perm(user, "devices.edit"):
            raise HTTPException(403, "Недостаточно прав для изменения облачного устройства")

    if payload.name is not None and payload.name.strip():
        if is_protected_target(payload.name.strip(), device.target_udid):
            raise HTTPException(400, "Недопустимое название защищённого устройства")
        device.name = payload.name.strip()
    if payload.is_active is not None:
        device.is_active = payload.is_active
    if payload.scope is not None and payload.scope != device.scope:
        if payload.scope == "cloud" and not _has_cloud_manage_perm(user, "devices.edit"):
            raise HTTPException(403, "Недостаточно прав для перевода в облачные устройства")
        if device.runner_node_id:
            node = await session.get(RunnerNode, device.runner_node_id)
            if not node or (payload.scope == "cloud" and not node.is_shared):
                raise HTTPException(403, "Computer not shared")
            if payload.scope == "local" and node.created_by_id != user.id:
                raise HTTPException(403, "Personal computer required")
        device.scope = payload.scope
        if payload.scope == "local":
            device.owner_user_id = user.id

    await session.commit()
    await session.refresh(device)
    return device


@admin_router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_device_config(
    device_id: UUID,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    destroy_on_host: bool = Query(default=False),
) -> None:
    device = await session.get(DeviceConfig, device_id)
    if device is None:
        raise HTTPException(404, "Устройство не найдено")

    await ensure_user_can_use_device(session, user, device)
    if device.scope == "local":
        if device.owner_user_id != user.id:
            raise HTTPException(403, "Локальное устройство доступно только его владельцу")
    else:
        if not _has_cloud_manage_perm(user, "devices.delete"):
            raise HTTPException(403, "Недостаточно прав для удаления облачного устройства")

    if (
        destroy_on_host
        and device.device_kind == "emulator"
        and device.target_udid
        and not is_protected_target(device.name, device.target_udid)
    ):
        device.is_active = False
        device.provisioning_state = "pending_delete"
        await session.commit()
        return

    await session.delete(device)
    await session.commit()


# ─────────────── worker-reported available configs & discovered targets ──


async def _collect_available_report(
    session: AsyncSession,
    user: User,
    ws_id: UUID | None,
) -> SimulatorConfigReport:
    runtimes: list[SimulatorRuntime] = []
    device_types: list[SimulatorDeviceType] = []
    discovered: list[DiscoveredDeviceItem] = []
    seen_rt: set[tuple[str, str, str]] = set()
    seen_dt: set[tuple[str, str, str]] = set()
    seen_disc: set[tuple[str, str]] = set()

    def _merge_report(rep: SimulatorConfigReport, default_scope: str = "cloud", node_id: str | None = None, node_name: str | None = None) -> None:
        for r in rep.runtimes:
            key = (r.name, r.identifier, r.platform)
            if key not in seen_rt:
                seen_rt.add(key)
                runtimes.append(r)
        for d in rep.device_types:
            key = (d.name, d.identifier, d.platform)
            if key not in seen_dt:
                seen_dt.add(key)
                device_types.append(d)
        for item in rep.discovered_devices:
            if is_protected_target(item.name, item.target_udid):
                continue
            dkey = (item.target_udid, node_id or item.runner_node_id or "")
            if dkey not in seen_disc:
                seen_disc.add(dkey)
                copied = item.model_copy(
                    update={
                        "runner_node_id": node_id or item.runner_node_id,
                        "runner_name": node_name or item.runner_name,
                        "scope_hint": "local" if default_scope == "local" else item.scope_hint,
                    }
                )
                discovered.append(copied)

    # 1. Host / workspace Redis cache
    try:
        redis = get_redis()
        raw: str | None = None
        if ws_id is not None:
            cached = await redis.get(f"host:simulator:config:{ws_id}")
            raw = cached if isinstance(cached, str) else None
        if raw is None:
            cached = await redis.get("host:simulator:config")
            raw = cached if isinstance(cached, str) else None
        if raw:
            _merge_report(SimulatorConfigReport.model_validate_json(raw), default_scope="cloud")
    except Exception as exc:
        logger.debug("Redis unavailable while reading host:simulator:config: %s", exc)

    # 2. Active RunnerNodes (user's own personal nodes -> local; workspace shared nodes -> cloud)
    node_stmt = select(RunnerNode).where(
        RunnerNode.is_active.is_(True),
        or_(RunnerNode.is_shared.is_(True), RunnerNode.created_by_id == user.id),
        or_(RunnerNode.workspace_id == ws_id, RunnerNode.workspace_id.is_(None)),
    )
    nodes = (await session.execute(node_stmt)).scalars().all()
    for node in nodes:
        is_owner = node.created_by_id == user.id
        caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
        sim_blob = caps.get("simulator_report")
        if isinstance(sim_blob, dict):
            try:
                rep = SimulatorConfigReport.model_validate(sim_blob)
                if is_owner:
                    _merge_report(rep, default_scope="local", node_id=str(node.id), node_name=node.name)
                else:
                    # Non-owner workspace members only see runtimes/device_types (not another user's local simulators)
                    _merge_report(
                        SimulatorConfigReport(
                            runtimes=rep.runtimes,
                            device_types=rep.device_types,
                            discovered_devices=[],
                        ),
                        default_scope="cloud",
                        node_id=str(node.id),
                        node_name=node.name,
                    )
            except Exception:
                pass

    # 3. Fallback runtimes/device_types from existing DeviceConfig rows when offline
    if not runtimes or not device_types:
        existing_devices = (
            await session.execute(
                select(DeviceConfig).where(_visibility_clause(user, ws_id))
            )
        ).scalars().all()
        for dc in existing_devices:
            rt_key = (dc.os_version, dc.os_identifier, dc.platform)
            if rt_key not in seen_rt:
                seen_rt.add(rt_key)
                runtimes.append(
                    SimulatorRuntime(
                        name=dc.os_version,
                        identifier=dc.os_identifier,
                        platform=dc.platform,
                    )
                )
            dt_key = (dc.device_type, dc.device_identifier, dc.platform)
            if dt_key not in seen_dt:
                seen_dt.add(dt_key)
                device_types.append(
                    SimulatorDeviceType(
                        name=dc.device_type,
                        identifier=dc.device_identifier,
                        platform=dc.platform,
                    )
                )

    return SimulatorConfigReport(
        runtimes=runtimes,
        device_types=device_types,
        discovered_devices=discovered,
    )


@admin_router.get("/available", response_model=SimulatorConfigReport)
async def get_available_configs(
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = Query(default=None),
    x_workspace_id: Annotated[str | None, Header(alias="X-Workspace-Id")] = None,
) -> SimulatorConfigReport:
    ws_id = _resolve_ws_id(workspace_id, x_workspace_id)
    if ws_id is not None and not user.is_superuser:
        await require_workspace_membership(session, user, ws_id)
    return await _collect_available_report(session, user, ws_id)

"""/api/internal/runs/* — endpoints for local and remote explorer workers.

Supports both:
- Legacy host-daemon workers authenticating with ``Bearer <WORKER_TOKEN>``
- Workspace-scoped remote macOS "Markov Agent" nodes authenticating with
  ``Bearer mkv_live_<hex>`` paired via ``/api/runners``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from app.services import local_demo
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_async_session
from app.models.device_config import DeviceConfig
from app.models.run import Edge, Run, RunStatus, Screen
from app.models.runner_node import RunnerNode
from app.models.user import User
from app.observability.product import run_transition
from app.redis_bus import get_redis, publish_run_event
from app.schemas.run import (
    DiscoveredDeviceItem,
    InstalledAppBuild,
    SimulatorConfigReport,
    SimulatorDeviceType,
    SimulatorRuntime,
)
from app.schemas.run_event import RunClaimResponse, RunEventIn
from app.schemas.runner_node import VALID_PROFILE_MODES, default_supported_modes
from app.services.blob_storage import (
    is_blob_enabled,
    load_upload_meta,
    upload_bytes_to_blob,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/internal/runs", tags=["internal"])


@dataclass
class AuthenticatedWorker:
    node: RunnerNode | None = None
    workspace_id: UUID | None = None


class WorkerHeartbeatIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    hostname: str | None = None
    os_info: str | None = None
    chip_name: str | None = None
    ram_gb: int | None = None
    profile_mode: str | None = None
    status: str | None = None
    capabilities: dict[str, Any] | None = None
    simulators: SimulatorConfigReport | dict[str, Any] | None = None


async def _touch_redis_worker_heartbeat() -> None:
    try:
        redis = get_redis()
        await redis.set("worker:heartbeat", str(time.time()), ex=60)
    except Exception:
        pass


async def _safe_publish_run_event(run_id: str, payload: dict[str, Any]) -> None:
    try:
        await publish_run_event(run_id, payload)
    except Exception as exc:
        logger.debug("Redis publish_run_event skipped for %s: %s", run_id, exc)


async def require_worker_auth(
    session: Annotated[AsyncSession, Depends(get_async_session)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthenticatedWorker:
    """Authenticate either legacy global WORKER_TOKEN or workspace RunnerNode token."""
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Worker token required",
        )

    if settings.worker_token and authorization == f"Bearer {settings.worker_token}":
        await _touch_redis_worker_heartbeat()
        return AuthenticatedWorker(node=None, workspace_id=None)

    if authorization.startswith("Bearer mkv_live_"):
        raw_token = authorization[len("Bearer ") :].strip()
        if raw_token:
            token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            node = (
                await session.execute(
                    select(RunnerNode).where(
                        RunnerNode.token_hash == token_hash,
                        RunnerNode.is_active.is_(True),
                    )
                )
            ).scalar_one_or_none()
            if node is not None:
                now = datetime.now(timezone.utc)
                if (node.status == "busy" and node.last_heartbeat_at
                        and (now - node.last_heartbeat_at).total_seconds() < 25):
                    return AuthenticatedWorker(node=node, workspace_id=node.workspace_id)
                node.last_heartbeat_at = now
                if node.status == "offline":
                    node.status = "busy" if node.current_run_id else "online"
                await session.commit()
                await _touch_redis_worker_heartbeat()
                return AuthenticatedWorker(
                    node=node, workspace_id=node.workspace_id
                )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Worker token required",
    )


async def require_worker_token(
    _auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
) -> None:
    """Backwards-compatible dependency wrapper accepting WORKER_TOKEN or mkv_live_*."""
    return None


def _expand_supported_modes(modes: list[str]) -> list[str]:
    """Map runner capability labels onto Run.mode DB codes and vice versa.

    Runner nodes report ``deterministic`` / ``hybrid`` / ``llm_only``, while
    Run rows store ``mc`` / ``hybrid`` / ``ai``. Accepting both guarantees
    that a 16 GB ``core_only`` Mac claims ``mc``/``deterministic`` runs while
    never claiming LLM-dependent runs.
    """
    expanded: set[str] = set()
    for raw in modes:
        m = str(raw).strip().lower()
        if not m:
            continue
        expanded.add(m)
        if m in ("deterministic", "mc", "monte_carlo"):
            expanded.update({"deterministic", "mc"})
        elif m in ("llm_only", "ai"):
            expanded.update({"llm_only", "ai"})
        elif m == "hybrid":
            expanded.add("hybrid")
    return sorted(expanded)


def _apply_node_telemetry(node: RunnerNode, data: dict[str, Any]) -> None:
    """Update RunnerNode hardware/profile fields from heartbeat or claim payload."""
    if data.get("hostname"):
        node.hostname = str(data["hostname"])[:255]
    if data.get("os_info"):
        node.os_info = str(data["os_info"])[:255]
    if data.get("chip_name"):
        node.chip_name = str(data["chip_name"])[:128]
    if data.get("ram_gb") is not None:
        try:
            node.ram_gb = int(data["ram_gb"])
        except (TypeError, ValueError):
            pass
    pm = data.get("profile_mode")
    if isinstance(pm, str) and pm.strip().lower() in VALID_PROFILE_MODES:
        node.profile_mode = pm.strip().lower()

    existing_caps = (
        dict(node.capabilities_json)
        if isinstance(node.capabilities_json, dict)
        else {}
    )
    incoming_caps = data.get("capabilities")
    if isinstance(incoming_caps, dict):
        existing_caps.update(incoming_caps)
    incoming_modes = data.get("supported_modes")
    if isinstance(incoming_modes, list) and incoming_modes:
        existing_caps["supported_modes"] = [
            str(m).strip() for m in incoming_modes if str(m).strip()
        ]
    elif "supported_modes" not in existing_caps:
        existing_caps["supported_modes"] = default_supported_modes(node.profile_mode)
    node.capabilities_json = existing_caps
    node.last_heartbeat_at = datetime.now(timezone.utc)


def _version_tuple(label: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", label or "")]
    return tuple(nums) if nums else (0,)


def _device_rank(platform: str, name: str) -> tuple[int, tuple[int, ...], str]:
    low = (name or "").lower()
    if platform == "ios":
        if "iphone" in low and "pro" in low:
            tier = 3
        elif "iphone" in low:
            tier = 2
        elif "ipad" in low:
            tier = 1
        else:
            tier = 0
    else:
        if "pixel" in low and "pro" in low:
            tier = 3
        elif "pixel" in low:
            tier = 2
        elif "phone" in low or "galaxy" in low:
            tier = 1
        else:
            tier = 0
    return (tier, _version_tuple(name), name)


def _coerce_simulator_report(
    raw: SimulatorConfigReport | dict[str, Any],
) -> SimulatorConfigReport | None:
    if isinstance(raw, SimulatorConfigReport):
        return raw
    if not isinstance(raw, dict):
        return None
    try:
        return SimulatorConfigReport.model_validate(raw)
    except Exception:
        runtimes: list[SimulatorRuntime] = []
        device_types: list[SimulatorDeviceType] = []
        discovered_devices: list[DiscoveredDeviceItem] = []
        for item in raw.get("runtimes") or []:
            if isinstance(item, dict) and item.get("name") and item.get("identifier"):
                runtimes.append(
                    SimulatorRuntime(
                        name=str(item["name"]),
                        identifier=str(item["identifier"]),
                        platform=str(item.get("platform") or "ios").lower(),
                    )
                )
        for item in raw.get("device_types") or []:
            if isinstance(item, dict) and item.get("name") and item.get("identifier"):
                device_types.append(
                    SimulatorDeviceType(
                        name=str(item["name"]),
                        identifier=str(item["identifier"]),
                        platform=str(item.get("platform") or "ios").lower(),
                    )
                )
        for item in raw.get("discovered_devices") or []:
            if isinstance(item, dict) and item.get("target_udid") and item.get("name"):
                try:
                    discovered_devices.append(DiscoveredDeviceItem.model_validate(item))
                except Exception:
                    pass
        return SimulatorConfigReport(
            runtimes=runtimes,
            device_types=device_types,
            discovered_devices=discovered_devices,
        )


def _worker_device_visibility(auth: AuthenticatedWorker):
    """Keep discovery, pending work and worker callbacks under the same ownership rules."""
    from sqlalchemy import and_, or_

    node = auth.node
    if node is None:
        return DeviceConfig.runner_node_id.is_(None)
    assigned = or_(DeviceConfig.runner_node_id == node.id, DeviceConfig.runner_node_id.is_(None))
    own_local = and_(
        DeviceConfig.scope == "local",
        DeviceConfig.owner_user_id.is_not(None),
        DeviceConfig.owner_user_id == node.created_by_id,
        DeviceConfig.workspace_id == auth.workspace_id,
    )
    if not node.is_shared:
        return and_(assigned, own_local)
    cloud = and_(
        DeviceConfig.scope == "cloud",
        or_(DeviceConfig.workspace_id == auth.workspace_id, DeviceConfig.workspace_id.is_(None)),
    )
    return and_(assigned, or_(own_local, cloud))


async def _sync_discovered_devices_to_db(
    session: AsyncSession,
    auth: AuthenticatedWorker,
    report: SimulatorConfigReport,
) -> None:
    """Sync live state + installed_apps of matching dictionary DeviceConfigs
    and persist simulator_report on RunnerNode capabilities_json."""
    from app.api.devices import is_protected_target

    if auth.node is not None:
        caps = dict(auth.node.capabilities_json) if isinstance(auth.node.capabilities_json, dict) else {}
        caps["simulator_report"] = report.model_dump()
        auth.node.capabilities_json = caps

    if not report.discovered_devices:
        if auth.node:
            await session.commit()
        return

    by_udid: dict[str, DiscoveredDeviceItem] = {
        d.target_udid: d
        for d in report.discovered_devices
        if d.target_udid and not is_protected_target(d.name, d.target_udid)
    }
    if not by_udid:
        return

    stmt = select(DeviceConfig).where(
        DeviceConfig.provisioning_state != "pending_delete"
    )
    stmt = stmt.where(_worker_device_visibility(auth))

    rows = (await session.execute(stmt)).scalars().all()
    dirty = False
    claimed_udids: set[str] = {r.target_udid for r in rows if r.target_udid}

    for row in rows:
        if row.target_udid and row.target_udid in by_udid:
            disc = by_udid[row.target_udid]
            row.status_detail = disc.state
            row.installed_apps_json = [a.model_dump() for a in disc.installed_apps]
            if row.provisioning_state != "ready":
                row.provisioning_state = "ready"
            dirty = True
        elif not row.target_udid and row.device_kind == "emulator" and row.provisioning_state == "ready":
            # Auto-bind legacy template rows (from before v0.17) to an unclaimed matching emulator if available
            for udid, disc in by_udid.items():
                if (
                    udid not in claimed_udids
                    and disc.device_kind == "emulator"
                    and disc.platform == row.platform
                    and (
                        disc.device_identifier == row.device_identifier
                        or disc.device_type == row.device_type
                    )
                    and not disc.name.startswith(("TA-", "Markov-warm-", "Markov-baseline-"))
                ):
                    row.target_udid = udid
                    row.status_detail = disc.state
                    row.installed_apps_json = [a.model_dump() for a in disc.installed_apps]
                    claimed_udids.add(udid)
                    dirty = True
                    break

    if dirty or auth.node is not None:
        await session.commit()


async def _collect_pending_device_ops(
    session: AsyncSession,
    auth: AuthenticatedWorker,
) -> list[dict[str, Any]]:
    """Return pending emulator create/delete operations assigned to this worker."""
    stmt = select(DeviceConfig).where(
        DeviceConfig.provisioning_state.in_(["provisioning", "pending_delete"]),
        DeviceConfig.device_kind == "emulator",
    )
    stmt = stmt.where(_worker_device_visibility(auth))

    rows = (await session.execute(stmt.order_by(DeviceConfig.created_at.asc()).limit(5))).scalars().all()
    ops: list[dict[str, Any]] = []
    for r in rows:
        ops.append(
            {
                "op": "delete" if r.provisioning_state == "pending_delete" else "create",
                "device_config_id": str(r.id),
                "name": r.name or f"{r.device_type} ({r.os_version})",
                "platform": r.platform,
                "device_identifier": r.device_identifier,
                "os_identifier": r.os_identifier,
                "target_udid": r.target_udid,
            }
        )
    return ops


async def _cache_and_autoseed_simulators(
    session: AsyncSession,
    auth: AuthenticatedWorker,
    raw_simulators: SimulatorConfigReport | dict[str, Any],
) -> None:
    """Cache simulator inventory in Redis and auto-seed up to 3 active DeviceConfigs
    per platform when a fresh deployment has 0 active rows."""
    report = _coerce_simulator_report(raw_simulators)
    if report is None:
        return

    # A paired Mac's inventory is personal, even when the computer is shared.
    # Only the legacy host can populate the shared Redis inventory.
    if auth.node is not None:
        await _sync_discovered_devices_to_db(session, auth, report)
        return

    report_json = report.model_dump_json()
    try:
        redis = get_redis()
        await redis.setex("host:simulator:config", 300, report_json)
        if auth.workspace_id is not None:
            await redis.setex(
                f"host:simulator:config:{auth.workspace_id}", 300, report_json
            )
    except Exception as exc:
        logger.debug("Redis cache for host:simulator:config unavailable: %s", exc)

    # Resolve a valid user_id for DeviceConfig.created_by_user_id (non-nullable FK)
    creator_id: UUID | None = None
    if auth.node and auth.node.created_by_id:
        existing_creator = await session.get(User, auth.node.created_by_id)
        if existing_creator is not None:
            creator_id = existing_creator.id
    if creator_id is None:
        creator_id = (
            await session.execute(
                select(User.id).order_by(User.is_superuser.desc()).limit(1)
            )
        ).scalar_one_or_none()
    if creator_id is None:
        return

    seeded_any = False
    for platform in ("ios", "android"):
        plat_runtimes = [
            r for r in report.runtimes if (r.platform or "").lower() == platform
        ]
        plat_devices = [
            d for d in report.device_types if (d.platform or "").lower() == platform
        ]
        if not plat_runtimes or not plat_devices:
            continue

        if platform == "ios":
            ios_only_rt = [
                r
                for r in plat_runtimes
                if "ios" in r.name.lower() or "ios" in r.identifier.lower()
            ]
            if ios_only_rt:
                plat_runtimes = ios_only_rt

        active_count = (
            await session.execute(
                select(func.count())
                .select_from(DeviceConfig)
                .where(
                    DeviceConfig.platform == platform,
                    DeviceConfig.is_active.is_(True),
                )
            )
        ).scalar_one()
        if active_count and active_count > 0:
            continue

        best_runtime = sorted(
            plat_runtimes,
            key=lambda r: (_version_tuple(r.name), _version_tuple(r.identifier)),
            reverse=True,
        )[0]
        ranked_devices = sorted(
            plat_devices,
            key=lambda d: _device_rank(platform, d.name),
            reverse=True,
        )

        seen_identifiers: set[str] = set()
        picked: list[SimulatorDeviceType] = []
        for dev in ranked_devices:
            if dev.identifier in seen_identifiers:
                continue
            seen_identifiers.add(dev.identifier)
            picked.append(dev)
            if len(picked) >= 3:
                break

        for dev in picked:
            session.add(
                DeviceConfig(
                    name=f"{dev.name} · {best_runtime.name}"[:200],
                    device_kind="emulator",
                    scope="cloud",
                    workspace_id=auth.workspace_id,
                    owner_user_id=creator_id,
                    platform=platform,
                    device_type=dev.name[:200],
                    device_identifier=dev.identifier[:300],
                    os_version=best_runtime.name[:50],
                    os_identifier=best_runtime.identifier[:300],
                    provisioning_state="provisioning",
                    installed_apps_json=[],
                    is_active=True,
                    created_by_user_id=creator_id,
                )
            )
            seeded_any = True

    if seeded_any:
        await session.commit()

    await _sync_discovered_devices_to_db(session, auth, report)


@router.post("/heartbeat")
async def worker_heartbeat(
    payload: WorkerHeartbeatIn,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict[str, Any]:
    """Receive periodic hardware/capability heartbeat from a Markov Agent node."""
    if auth.node is not None:
        raw_dict = payload.model_dump(exclude_none=True)
        _apply_node_telemetry(auth.node, raw_dict)
        if payload.status in ("online", "busy", "offline"):
            auth.node.status = payload.status
        else:
            auth.node.status = "busy" if auth.node.current_run_id else "online"
        await session.commit()

    if payload.simulators is not None:
        await _cache_and_autoseed_simulators(session, auth, payload.simulators)

    pending_ops = await _collect_pending_device_ops(session, auth)
    return {
        "ok": True,
        "node_id": str(auth.node.id) if auth.node else None,
        "workspace_id": str(auth.workspace_id) if auth.workspace_id else None,
        "pending_device_ops": pending_ops,
    }


class DeviceOpCompleteIn(BaseModel):
    status: str  # "ready" | "deleted" | "error"
    target_udid: str | None = None
    state_detail: str | None = None
    installed_apps: list[InstalledAppBuild] = Field(default_factory=list)


@router.post("/device-ops/{device_config_id}/complete")
async def complete_device_op(
    device_config_id: UUID,
    payload: DeviceOpCompleteIn,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict[str, Any]:
    """Worker confirms physical creation, deletion, or update of an emulator target."""
    dc = await session.scalar(
        select(DeviceConfig).where(DeviceConfig.id == device_config_id, _worker_device_visibility(auth))
        .with_for_update()
    )
    if dc is None:
        return {"ok": True, "deleted": True}

    if payload.status == "deleted":
        await session.delete(dc)
        await session.commit()
        return {"ok": True, "deleted": True}

    if payload.target_udid:
        dc.target_udid = payload.target_udid.strip()
    if payload.status == "error":
        dc.provisioning_state = "error"
    else:
        dc.provisioning_state = "ready"
    if payload.state_detail is not None:
        dc.status_detail = payload.state_detail[:500]
    if payload.installed_apps is not None:
        dc.installed_apps_json = [a.model_dump() for a in payload.installed_apps]
    if auth.node is not None and dc.runner_node_id is None and dc.scope == "local":
        dc.runner_node_id = auth.node.id
    await session.commit()
    return {"ok": True, "target_udid": dc.target_udid, "provisioning_state": dc.provisioning_state}


class DeviceInstalledAppsUpdateIn(BaseModel):
    target_udid: str | None = None
    state_detail: str | None = None
    installed_apps: list[InstalledAppBuild] = Field(default_factory=list)


@router.post("/devices/{device_config_id}/installed-apps")
async def update_device_installed_apps(
    device_config_id: UUID,
    payload: DeviceInstalledAppsUpdateIn,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict[str, Any]:
    """Worker updates the live coexisting builds list on a persistent dictionary device."""
    dc = await session.scalar(
        select(DeviceConfig).where(DeviceConfig.id == device_config_id, _worker_device_visibility(auth))
        .with_for_update()
    )
    if dc is None:
        raise HTTPException(404, "DeviceConfig not found")
    if payload.target_udid and not dc.target_udid:
        dc.target_udid = payload.target_udid.strip()
    if payload.state_detail:
        dc.status_detail = payload.state_detail[:500]
    dc.provisioning_state = "ready"
    dc.installed_apps_json = [a.model_dump() for a in payload.installed_apps]
    await session.commit()
    return {"ok": True, "count": len(dc.installed_apps_json)}


@router.post(
    "/claim",
    response_model=RunClaimResponse | None,
    openapi_extra={
        "requestBody": {
            "required": False,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "profile_mode": {"type": "string"},
                            "supported_modes": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "hostname": {"type": "string"},
                            "ram_gb": {"type": "integer"},
                        },
                    }
                }
            },
        }
    },
)
async def claim_next_pending_run(
    request: Request,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> RunClaimResponse | None:
    """Atomically claim the oldest matching pending run and transition it to running.

    Supports both empty-body POSTs from legacy workers and JSON capability
    filters from remote macOS Markov Agent clients.
    """
    payload: dict[str, Any] | None = None
    raw_body = await request.body()
    if raw_body and raw_body.strip():
        try:
            parsed = json.loads(raw_body)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid JSON body: {exc}",
            ) from exc

    if auth.node is not None:
        # Serialize claims with revocation or removal. Never claim using a stale sharing decision.
        locked = await session.scalar(
            select(RunnerNode)
            .where(RunnerNode.id == auth.node.id, RunnerNode.is_active.is_(True))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked is None:
            raise HTTPException(403, "Computer unavailable")
        if payload:
            _apply_node_telemetry(auth.node, payload)
        else:
            auth.node.last_heartbeat_at = datetime.now(timezone.utc)

    stmt = select(Run).outerjoin(DeviceConfig, Run.device_config_id == DeviceConfig.id).where(
        Run.status == RunStatus.PENDING.value
    )

    if auth.node is not None and auth.workspace_id is not None:
        stmt = stmt.where(Run.workspace_id == auth.workspace_id)

    from sqlalchemy import or_ as _or, and_ as _and

    if auth.node is not None:
        if not auth.node.is_shared:
            if auth.node.created_by_id is None:
                return None
            stmt = stmt.where(Run.user_id == auth.node.created_by_id)
        stmt = stmt.where(
            _or(
                Run.device_config_id.is_(None),
                DeviceConfig.runner_node_id == auth.node.id,
                _and(
                    DeviceConfig.runner_node_id.is_(None),
                    _or(
                        DeviceConfig.scope != "local",
                        DeviceConfig.owner_user_id == auth.node.created_by_id,
                    ),
                ),
            )
        )
    else:
        stmt = stmt.where(
            _or(
                Run.device_config_id.is_(None),
                DeviceConfig.runner_node_id.is_(None),
            )
        )

    # A build reference exists only on the Mac that selected it.
    eligible = Run.demo_sequence.is_(None)
    if auth.node and auth.workspace_id and payload and payload.get("local_demo_v1") is True:
        eligible = eligible | (Run.demo_sequence.is_not(None)
                               & Run.app_file_path.startswith(f"local:{auth.node.id}:")
                               & (Run.user_id == auth.node.created_by_id))
    if payload and payload.get("local_demo_only") is True:
        eligible = eligible & Run.demo_sequence.is_not(None)
    stmt = stmt.where(eligible)

    raw_supported_modes = payload.get("supported_modes") if payload else None
    if isinstance(raw_supported_modes, list) and raw_supported_modes:
        expanded_modes = _expand_supported_modes(
            [str(m) for m in raw_supported_modes]
        )
        if expanded_modes:
            stmt = stmt.where(Run.mode.in_(expanded_modes))

    result = await session.execute(
        stmt.order_by(Run.created_at.asc())
        .limit(1)
        .with_for_update(of=Run, skip_locked=True)
    )
    run = result.scalar_one_or_none()
    if run is None:
        if auth.node is not None:
            await session.commit()
        return None

    now = datetime.now(timezone.utc)
    previous_status = run.status
    run.status = RunStatus.RUNNING.value
    run.started_at = now
    if auth.node is not None:
        auth.node.current_run_id = run.id
        auth.node.status = "busy"
    await session.commit()
    await run_transition(previous_status, run.status)
    await session.refresh(run)

    # Tell anyone watching that the run started.
    await _safe_publish_run_event(
        str(run.id),
        {
            "type": "status_change",
            "new_status": RunStatus.RUNNING.value,
            "timestamp": run.started_at.isoformat(),
        },
    )

    from app.models.test_data import TestData

    test_data: dict[str, str] = {}
    if run.test_data_ids is not None:
        selected_uuids: list[UUID] = []
        for raw_tid in run.test_data_ids:
            try:
                selected_uuids.append(UUID(str(raw_tid)))
            except (ValueError, TypeError):
                continue
        if selected_uuids:
            td_rows = (
                await session.execute(
                    select(TestData.key, TestData.value)
                    .where(
                        TestData.workspace_id == run.workspace_id,
                        TestData.id.in_(selected_uuids),
                    )
                    .order_by(TestData.created_at.desc())
                )
            ).all()
            for key, value in td_rows:
                test_data.setdefault(key, value)
    else:
        td_rows = (
            await session.execute(
                select(TestData.key, TestData.value)
                .where(TestData.workspace_id == run.workspace_id)
                .order_by(TestData.created_at.desc())
            )
        ).all()
        for key, value in td_rows:
            test_data.setdefault(key, value)

    from app.models.reference import RefActionType, WorkspaceActionSetting

    actions_q = await session.execute(
        select(
            RefActionType.code,
            RefActionType.name,
            RefActionType.description,
            RefActionType.platform_scope,
            RefActionType.arguments_schema,
            WorkspaceActionSetting.is_enabled,
        )
        .outerjoin(
            WorkspaceActionSetting,
            (WorkspaceActionSetting.action_type_id == RefActionType.id)
            & (WorkspaceActionSetting.workspace_id == run.workspace_id),
        )
        .where(RefActionType.is_active.is_(True))
    )
    actions: list[dict] = []
    platform_lower = (run.platform or "").lower()
    for code, name, descr, scope, args_schema, ws_enabled in actions_q.all():
        if ws_enabled is False:
            continue
        if scope not in ("universal", "", None) and scope != platform_lower:
            continue
        actions.append(
            {
                "code": code,
                "name": name,
                "description": descr or "",
                "arguments_schema": args_schema or {},
            }
        )

    scenarios: list[dict] = []
    linked_scenarios: list[dict] = []
    if run.scenario_ids:
        from uuid import UUID as _UUID

        from app.models.scenario import Scenario
        from app.models.scenario_shape import ScenarioShape
        from app.schemas.scenario_graph import is_v2 as _is_v2

        shape_rows = (await session.execute(select(ScenarioShape))).scalars().all()
        shape_by_code: dict[str, ScenarioShape] = {s.code: s for s in shape_rows}

        def _resolve_shape(node: dict) -> dict:
            data = dict(node.get("data") or {})
            code = (data.get("shape_code") or node.get("type") or "").strip()
            shape = shape_by_code.get(code) if code else None
            if shape is None:
                return node
            if shape.category == "action" and not data.get("action"):
                if shape.action_code:
                    data["action"] = shape.action_code
            return {
                **node,
                "type": shape.category or node.get("type"),
                "data": data,
            }

        def _serialize(s: Scenario) -> dict:
            steps_raw = s.steps_json or {}
            if _is_v2(steps_raw):
                resolved_nodes = [
                    _resolve_shape(n) if isinstance(n, dict) else n
                    for n in steps_raw.get("nodes", [])
                ]
                resolved_graph = {**steps_raw, "nodes": resolved_nodes}
                flat_steps = [
                    n.get("data") or {}
                    for n in resolved_nodes
                    if isinstance(n, dict) and n.get("type") == "action"
                ]
            else:
                resolved_graph = None
                flat_steps = steps_raw.get("steps", [])
            return {
                "id": str(s.id),
                "title": s.title,
                "steps": flat_steps,
                "graph": resolved_graph,
                "rag_document_ids": [str(d) for d in (s.rag_document_ids or [])],
            }

        def _referenced_ids(steps_raw: dict) -> set[str]:
            if not isinstance(steps_raw, dict):
                return set()
            out: set[str] = set()
            for n in steps_raw.get("nodes", []):
                if isinstance(n, dict) and n.get("type") == "sub_scenario":
                    target = (
                        (n.get("data") or {}).get("linked_scenario_id") or ""
                    ).strip()
                    if target:
                        out.add(target)
            return out

        sc_rows = (
            await session.execute(
                select(Scenario)
                .where(Scenario.id.in_([_UUID(sid) for sid in run.scenario_ids]))
                .where(Scenario.is_active.is_(True))
            )
        ).scalars().all()
        sc_by_id = {str(s.id): s for s in sc_rows}
        entry_ids: list[str] = []
        for sid in run.scenario_ids:
            if sid in sc_by_id:
                entry_ids.append(sid)
                scenarios.append(_serialize(sc_by_id[sid]))

        seen: set[str] = set(entry_ids)
        frontier: set[str] = set()
        for s in sc_rows:
            frontier |= _referenced_ids(s.steps_json or {})
        frontier -= seen
        depth = 0
        while frontier and depth < 10:
            depth += 1
            try:
                new_uuids = [_UUID(x) for x in frontier]
            except ValueError:
                break
            new_rows = (
                await session.execute(
                    select(Scenario)
                    .where(Scenario.id.in_(new_uuids))
                    .where(Scenario.is_active.is_(True))
                )
            ).scalars().all()
            next_frontier: set[str] = set()
            for s in new_rows:
                sid = str(s.id)
                if sid in seen:
                    continue
                seen.add(sid)
                linked_scenarios.append(_serialize(s))
                next_frontier |= _referenced_ids(s.steps_json or {})
            frontier = next_frontier - seen

    llm_model_name: str | None = None
    supports_thinking: bool = False
    thinking_activation: str | None = None
    thinking_extract_regex: str | None = None
    provider: str = "llama_cpp"
    endpoint_url: str | None = None
    supports_json_schema: bool = True
    supports_multimodal_image: bool = False
    max_context_tokens: int = 32768
    tap_at_coord_space: str = "points"
    screenshot_max_dim: int | None = None
    default_temperature: float = 0.7
    default_top_p: float = 0.9
    default_top_k: int | None = None
    default_min_p: float | None = None
    if run.llm_model_id is not None:
        from app.models.llm_model import LLMModel as _LLMModel

        model = await session.get(_LLMModel, run.llm_model_id)
        if model is not None and model.is_active:
            llm_model_name = model.name
            supports_thinking = bool(model.supports_thinking)
            thinking_activation = model.thinking_activation
            thinking_extract_regex = model.thinking_extract_regex
            provider = model.provider or "llama_cpp"
            endpoint_url = model.endpoint_url
            supports_json_schema = bool(model.supports_json_schema)
            supports_multimodal_image = bool(model.supports_multimodal_image)
            max_context_tokens = int(model.max_context_tokens or 32768)
            tap_at_coord_space = model.tap_at_coord_space or "points"
            screenshot_max_dim = model.screenshot_max_dim
            default_temperature = float(model.default_temperature)
            default_top_p = float(model.default_top_p)
            default_top_k = model.default_top_k
            default_min_p = model.default_min_p

    run_dc: DeviceConfig | None = None
    if getattr(run, "device_config_id", None) is not None:
        run_dc = await session.get(DeviceConfig, run.device_config_id)

    return RunClaimResponse(
        run_id=run.id,
        bundle_id=run.bundle_id,
        device_id=run.device_id,
        device_config_id=getattr(run, "device_config_id", None),
        device_name=(run_dc.name if run_dc else None),
        device_kind=(run_dc.device_kind if run_dc else "emulator"),
        device_scope=(run_dc.scope if run_dc else "cloud"),
        target_udid=(run_dc.target_udid if run_dc else None),
        platform=run.platform,
        mode=run.mode,
        max_steps=run.max_steps,
        parallel_workers=getattr(run, "parallel_workers", 1) or 1,
        c_puct=run.c_puct,
        rollout_depth=run.rollout_depth,
        llm_model_name=llm_model_name,
        device_type=run.device_type,
        os_version=run.os_version,
        app_file_path=run.app_file_path,
        byok_selection=getattr(run, "byok_selection", None),
        install_mode=getattr(run, "install_mode", "side_by_side") or "side_by_side",
        reset_app_data=bool(getattr(run, "reset_app_data", False)),
        auth_scenario_id=(
            str(run.auth_scenario_id)
            if getattr(run, "auth_scenario_id", None) is not None
            else None
        ),
        screenshot_max_dim=screenshot_max_dim,
        test_data=test_data,
        scenarios=scenarios,
        linked_scenarios=linked_scenarios,
        pbt_enabled=run.pbt_enabled,
        replay_actions=run.replay_actions_json or [],
        actions=actions,
        supports_thinking=supports_thinking,
        thinking_activation=thinking_activation,
        thinking_extract_regex=thinking_extract_regex,
        provider=provider,
        endpoint_url=endpoint_url,
        supports_json_schema=supports_json_schema,
        supports_multimodal_image=supports_multimodal_image,
        max_context_tokens=max_context_tokens,
        tap_at_coord_space=tap_at_coord_space,
        default_temperature=default_temperature,
        default_top_p=default_top_p,
        default_top_k=default_top_k,
        default_min_p=default_min_p,
        **(
            _settle_fields(workspace)
            if (workspace := await _get_workspace(session, run.workspace_id))
            else {}
        ),
    )


async def _get_workspace(session, ws_id):  # type: ignore[no-untyped-def]
    if ws_id is None:
        return None
    from app.models.workspace import Workspace

    return (
        await session.execute(select(Workspace).where(Workspace.id == ws_id))
    ).scalar_one_or_none()


def _settle_fields(workspace) -> dict[str, object]:  # type: ignore[no-untyped-def]
    return {
        "settle_timeout_ms": workspace.settle_timeout_ms or 5000,
        "settle_poll_ms": workspace.settle_poll_ms or 500,
        "loading_indicator_keywords": list(
            workspace.loading_indicator_keywords or []
        ),
    }


async def _persist_screenshot_b64(
    run_id: UUID,
    filename: str,
    b64_data: str,
) -> str | None:
    """Persist base64 PNG screenshot to local disk + optional Vercel Blob."""
    try:
        png_bytes = base64.b64decode(b64_data)
    except Exception:
        return None

    from app.services.screenshot_store import safe_screenshot_filename, screenshot_relpath

    safe_name = safe_screenshot_filename(filename)
    rel_path = screenshot_relpath(run_id, filename)
    if safe_name is None or rel_path is None:
        return None
    try:
        screenshots_dir = (
            Path(settings.app_uploads_dir) / "screenshots" / str(run_id)
        )
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        (screenshots_dir / safe_name).write_bytes(png_bytes)
    except Exception:
        pass

    if is_blob_enabled():
        blob_url = await upload_bytes_to_blob(
            rel_path, png_bytes, content_type="image/png"
        )
        if blob_url:
            return blob_url

    return rel_path


@router.post(
    "/{run_id}/event",
    status_code=status.HTTP_202_ACCEPTED,
)
async def post_run_event(
    run_id: UUID,
    event: RunEventIn,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    """Worker posts one event from the live exploration."""
    return await _accept_events(run_id, [event], None, auth, session)


@router.get("/expire-demos", include_in_schema=False)
async def expire_demos(request: Request, session: Annotated[AsyncSession, Depends(get_async_session)]):
    secret = os.getenv("CRON_SECRET")
    if not secret or not secrets.compare_digest(
        request.headers.get("authorization", "").encode(), ("Bearer " + secret).encode()
    ):
        raise HTTPException(403, "Scheduler authorization required")
    count = await local_demo.expire(session)
    await session.commit()
    from app.observability.diagnostics import clean
    await clean(session)
    await session.commit()
    return {"deleted": count}


class DemoBatch(BaseModel):
    sequence: int = Field(ge=1)
    events: list[RunEventIn] = Field(min_length=1, max_length=20)


@router.post("/{run_id}/events", status_code=202)
async def post_demo_events(
    run_id: UUID, batch: DemoBatch,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    return await _accept_events(run_id, batch.events, batch.sequence, auth, session)


async def _accept_events(run_id, events, sequence, auth, session):
    run = await session.scalar(select(Run).where(Run.id == run_id).with_for_update())
    if not run or (auth.workspace_id and auth.workspace_id != run.workspace_id):
        raise HTTPException(404, "Run not found")
    if run.demo_sequence is not None:
        if (not auth.node or not auth.workspace_id or not run.app_file_path
                or not run.app_file_path.startswith(f"local:{auth.node.id}:")
                or run.user_id != auth.node.created_by_id or sequence is None):
            raise HTTPException(403, "Local runner required")
        if sequence <= run.demo_sequence:
            return {"accepted": True, "duplicate": True}
        if sequence != run.demo_sequence + 1 or auth.node.current_run_id != run.id:
            raise HTTPException(409, "Unexpected demo batch")
        run.demo_sequence = sequence
    elif sequence is not None:
        raise HTTPException(422, "Local demo required")
    previous_status = run.status
    messages = []
    for event in events:
        if run.demo_sequence is not None:
            if event.screenshot_path or (event.new_status and event.new_status not in
                                         {"running", "completed", "failed", "cancelled"}):
                raise HTTPException(422, "Invalid local event")
        messages.append(await _apply_event(run, event, auth, session))
    await session.commit()
    await run_transition(previous_status, run.status)
    for message in messages:
        await _safe_publish_run_event(str(run_id), message)
    pending_ops = await _collect_pending_device_ops(session, auth)
    return {"accepted": True, "pending_device_ops": pending_ops}


async def _apply_event(run, event, auth, session):
    async def persist(run_id, filename, encoded):
        if run.demo_sequence is not None:
            return await local_demo.store_preview(session, run_id, encoded)
        return await _persist_screenshot_b64(run_id, filename, encoded)

    terminal = {
        RunStatus.COMPLETED.value,
        RunStatus.FAILED.value,
        RunStatus.CANCELLED.value,
    }
    if run.status in terminal and event.type != "log":
        raise HTTPException(
            status_code=409,
            detail=f"Run is already in terminal state: {run.status}",
        )

    timestamp = event.timestamp or datetime.now(timezone.utc)
    entered_terminal = False

    if event.type == "status_change" and event.new_status:
        run.status = event.new_status
        if event.new_status == RunStatus.RUNNING.value and run.started_at is None:
            run.started_at = timestamp
        if event.new_status in terminal:
            run.finished_at = timestamp
            entered_terminal = True
            if event.message:
                run.error_message = event.message

    elif event.type == "screen_discovered":
        if not event.screen_id_hash:
            raise HTTPException(
                status_code=422, detail="screen_id_hash is required"
            )
        existing = await session.execute(
            select(Screen).where(
                Screen.run_id == run.id,
                Screen.screen_id_hash == event.screen_id_hash,
            )
        )
        screen = existing.scalar_one_or_none()
        from app.services.screenshot_store import accept_worker_screenshot_path

        saved_screenshot_path = accept_worker_screenshot_path(run.id, event.screenshot_path)
        if event.screenshot_b64 and not saved_screenshot_path:
            saved_screenshot_path = await persist(
                run.id,
                f"{event.screen_id_hash}.png",
                event.screenshot_b64,
            )

        if screen is None:
            screen = Screen(
                run_id=run.id,
                screen_id_hash=event.screen_id_hash,
                name=event.screen_name or "Без названия",
                visit_count=1,
                screenshot_path=saved_screenshot_path,
                elements_json=event.elements_json,
            )
            session.add(screen)
        else:
            screen.visit_count += 1
            if saved_screenshot_path:
                screen.screenshot_path = saved_screenshot_path
            if event.elements_json and not screen.elements_json:
                screen.elements_json = event.elements_json
            placeholders = {"Главный экран", "(unnamed)", "Без имени", ""}
            if (
                event.screen_name
                and screen.name in placeholders
                and event.screen_name not in placeholders
            ):
                screen.name = event.screen_name

    elif event.type == "edge_discovered":
        if (
            not event.source_screen_hash
            or not event.target_screen_hash
            or not event.action_type
        ):
            raise HTTPException(
                status_code=422,
                detail="source_screen_hash, target_screen_hash, and action_type are required",
            )
        before_path: str | None = None
        after_path: str | None = None
        if event.screenshot_before_b64:
            before_path = await persist(
                run.id,
                f"step{event.step_idx}-before.png",
                event.screenshot_before_b64,
            )
        if event.screenshot_after_b64:
            after_path = await persist(
                run.id,
                f"step{event.step_idx}-after.png",
                event.screenshot_after_b64,
            )
        edge = Edge(
            run_id=run.id,
            source_screen_hash=event.source_screen_hash,
            target_screen_hash=event.target_screen_hash,
            action_type=event.action_type,
            action_details_json=event.action_details,
            success=event.success if event.success is not None else True,
            step_idx=event.step_idx,
            screenshot_before_path=before_path,
            screenshot_after_path=after_path,
            llm_reasoning=event.llm_reasoning,
            rag_verdict_json=event.rag_verdict_json,
        )
        session.add(edge)

    elif event.type == "stats_update" and event.stats is not None:
        run.stats_json = event.stats

    elif event.type == "error":
        run.error_message = event.message
        run.status = RunStatus.FAILED.value
        run.finished_at = timestamp
        entered_terminal = True

    if entered_terminal:
        if auth.node is not None and auth.node.current_run_id == run.id:
            auth.node.current_run_id = None
            auth.node.status = "online"
        await session.execute(
            update(RunnerNode)
            .where(RunnerNode.current_run_id == run.id)
            .values(current_run_id=None, status="online")
        )

    return {
        "type": event.type,
        "step_idx": event.step_idx,
        "timestamp": timestamp.isoformat(),
        "new_status": (
            RunStatus.FAILED.value
            if event.type == "error" and not event.new_status
            else event.new_status
        ),
        "screen_id_hash": event.screen_id_hash,
        "screen_name": event.screen_name,
        "is_new": event.is_new,
        "source_screen_hash": event.source_screen_hash,
        "target_screen_hash": event.target_screen_hash,
        "action_type": event.action_type,
        "action_details": event.action_details,
        "success": event.success,
        "message": event.message,
        "stats": event.stats,
        "inner_step": event.inner_step,
        "action": event.action,
        "element_label": event.element_label,
        "value_source": event.value_source,
        "reasoning": event.reasoning,
        "node_id": event.node_id,
        "scenario_id": event.scenario_id,
    }


def _zip_app_directory_sync(app_dir: Path, target_zip: Path) -> Path:
    """Create <upload_dir>/archive.zip from an extracted .app bundle, preserving
    Mach-O executable bits and framework symlinks."""
    tmp_zip = target_zip.with_suffix(f".{os.getpid()}.tmp")
    parent_root = app_dir.parent
    try:
        with zipfile.ZipFile(
            tmp_zip, "w", compression=zipfile.ZIP_DEFLATED
        ) as zf:
            for root, dirs, files in os.walk(app_dir, followlinks=False):
                root_path = Path(root)
                # Handle directory symlinks cleanly
                real_dirs: list[str] = []
                for d in dirs:
                    dp = root_path / d
                    rel_arc = dp.relative_to(parent_root).as_posix()
                    if dp.is_symlink():
                        st = os.lstat(dp)
                        zi = zipfile.ZipInfo(rel_arc)
                        zi.create_system = 3
                        zi.external_attr = (st.st_mode & 0xFFFF) << 16
                        zf.writestr(zi, os.readlink(dp))
                    else:
                        real_dirs.append(d)
                dirs[:] = real_dirs

                for f in files:
                    fp = root_path / f
                    rel_arc = fp.relative_to(parent_root).as_posix()
                    st = os.lstat(fp)
                    if stat.S_ISLNK(st.st_mode):
                        zi = zipfile.ZipInfo(rel_arc)
                        zi.create_system = 3
                        zi.external_attr = (st.st_mode & 0xFFFF) << 16
                        zf.writestr(zi, os.readlink(fp))
                    else:
                        zi = zipfile.ZipInfo.from_file(fp, rel_arc)
                        zi.create_system = 3
                        zi.external_attr = (st.st_mode & 0xFFFF) << 16
                        with open(fp, "rb") as src, zf.open(zi, "w") as dst:
                            while chunk := src.read(1024 * 1024):
                                dst.write(chunk)
        os.replace(tmp_zip, target_zip)
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)
    return target_zip


@router.get("/{run_id}/app-archive")
async def download_run_app_archive(
    run_id: UUID,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    """Stream the uploaded app archive (.zip / .ipa / .apk) to a remote worker."""
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")

    if (
        auth.workspace_id is not None
        and run.workspace_id is not None
        and run.workspace_id != auth.workspace_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Run belongs to another workspace",
        )

    if not run.app_file_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run has no uploaded app archive",
        )

    if run.demo_sequence is not None:
        raise HTTPException(404, "Local build stays on device")
    app_rel = run.app_file_path.strip()
    uploads_root = Path(settings.app_uploads_dir).resolve()

    # Extract upload_id (first path component of "<upload_id>/<bundle_or_apk>")
    parts = Path(app_rel).parts
    upload_id = parts[0] if parts else ""
    meta: dict[str, Any] | None = (
        await load_upload_meta(upload_id) if upload_id else None
    )

    upload_dir = (uploads_root / upload_id).resolve() if upload_id else uploads_root
    try:
        upload_dir.relative_to(uploads_root)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid app_file_path") from exc

    target_path = (uploads_root / app_rel).resolve()
    try:
        target_path.relative_to(uploads_root)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid app_file_path") from exc

    orig_filename = (
        str(meta.get("original_filename"))
        if isinstance(meta, dict) and meta.get("original_filename")
        else None
    )

    # 1. Check preserved raw archive files on local disk first
    candidates: list[Path] = []
    if isinstance(meta, dict) and meta.get("archive_filename"):
        cand = (upload_dir / Path(str(meta["archive_filename"])).name).resolve()
        if cand.parent == upload_dir:
            candidates.append(cand)
    for stem in ("raw_archive", "archive"):
        for ext in (".zip", ".ipa", ".apk"):
            candidates.append(upload_dir / f"{stem}{ext}")
    if target_path.is_file():
        candidates.append(target_path)

    for cand in candidates:
        if cand.is_file():
            dl_name = orig_filename or cand.name
            media_type = (
                "application/vnd.android.package-archive"
                if dl_name.lower().endswith(".apk")
                else "application/zip"
            )
            return FileResponse(
                cand,
                media_type=media_type,
                filename=dl_name,
            )

    # 2. Check cloud blob_url in meta.json (or direct URL in app_file_path)
    blob_url = (
        str(meta.get("blob_url"))
        if isinstance(meta, dict) and meta.get("blob_url")
        else (app_rel if app_rel.startswith(("http://", "https://")) else None)
    )
    if blob_url:
        dl_name = orig_filename or f"{run.bundle_id}.zip"
        client = httpx.AsyncClient(timeout=180.0, follow_redirects=True)
        req_headers: dict[str, str] = {}
        if settings.blob_read_write_token and "vercel-storage.com" in blob_url:
            req_headers["Authorization"] = f"Bearer {settings.blob_read_write_token}"
        try:
            upstream = await client.stream(
                "GET", blob_url, headers=req_headers
            ).__aenter__()
        except httpx.HTTPError as exc:
            await client.aclose()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to fetch cloud app archive: {exc}",
            ) from exc

        if upstream.status_code != 200:
            code = upstream.status_code
            await upstream.aclose()
            await client.aclose()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Cloud blob storage returned HTTP {code}",
            )

        async def _proxy_blob():
            try:
                async for chunk in upstream.aiter_bytes(chunk_size=1024 * 1024):
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        resp_headers = {
            "Content-Disposition": f'attachment; filename="{dl_name}"',
        }
        if "content-length" in upstream.headers:
            resp_headers["Content-Length"] = upstream.headers["content-length"]
        return StreamingResponse(
            _proxy_blob(),
            media_type=upstream.headers.get(
                "content-type", "application/octet-stream"
            ),
            headers=resp_headers,
        )

    # 3. Legacy upload where only an extracted .app directory exists on disk:
    # zip it on the fly into <upload_dir>/archive.zip once and stream FileResponse.
    if target_path.is_dir():
        archive_zip = upload_dir / "archive.zip"
        if not archive_zip.is_file():
            await asyncio.to_thread(
                _zip_app_directory_sync, target_path, archive_zip
            )
        dl_name = orig_filename or f"{target_path.name}.zip"
        return FileResponse(
            archive_zip,
            media_type="application/zip",
            filename=dl_name,
        )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="App archive file not found on server",
    )


@router.post("/config")
async def report_simulator_config(
    payload: SimulatorConfigReport,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    """Worker reports available runtimes + device types on startup."""
    await _cache_and_autoseed_simulators(session, auth, payload)
    pending_ops = await _collect_pending_device_ops(session, auth)
    return {"accepted": True, "pending_device_ops": pending_ops}


@router.post("/knowledge-query")
async def worker_knowledge_query(
    payload: dict,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    """Top-K similar chunks for the worker's RAG verification."""
    from app.models.knowledge import KnowledgeChunk, KnowledgeDocument
    from app.services.embedding import EmbeddingClient

    query_text = (payload.get("query") or "").strip()
    if not query_text:
        raise HTTPException(status_code=422, detail="query is required")
    top_k = int(payload.get("top_k") or 5)
    doc_ids = payload.get("document_ids") or None
    run_id_str = payload.get("run_id")

    workspace_id: UUID | None = None
    if run_id_str:
        try:
            run_uuid = UUID(str(run_id_str))
        except (ValueError, TypeError):
            raise HTTPException(status_code=422, detail="run_id must be a UUID")
        run = (
            await session.execute(select(Run).where(Run.id == run_uuid))
        ).scalar_one_or_none()
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        workspace_id = run.workspace_id
        if auth.workspace_id is not None and workspace_id != auth.workspace_id:
            raise HTTPException(status_code=403, detail="Run belongs to another workspace")

    if not doc_ids and workspace_id is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "knowledge-query requires either document_ids or a "
                "run_id with a workspace — corpus-wide RAG is not "
                "allowed for worker queries"
            ),
        )

    embedder = EmbeddingClient()
    try:
        result = await embedder.embed([query_text])
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    distance = KnowledgeChunk.embedding.cosine_distance(
        result.vectors[0]
    ).label("distance")
    stmt = select(
        KnowledgeChunk.id,
        KnowledgeChunk.document_id,
        KnowledgeChunk.chunk_idx,
        KnowledgeChunk.text,
        KnowledgeDocument.title,
        distance,
    ).join(KnowledgeDocument, KnowledgeChunk.document_id == KnowledgeDocument.id)
    if doc_ids:
        from uuid import UUID as _UUID

        parsed_ids = [_UUID(d) for d in doc_ids]
        stmt = stmt.where(KnowledgeChunk.document_id.in_(parsed_ids))
        if auth.workspace_id is not None:
            foreign = (
                await session.execute(
                    select(KnowledgeDocument.id).where(
                        KnowledgeDocument.id.in_(parsed_ids),
                        KnowledgeDocument.workspace_id != auth.workspace_id,
                    )
                )
            ).first()
            if foreign is not None:
                raise HTTPException(status_code=403, detail="Document belongs to another workspace")
    if workspace_id is None and auth.workspace_id is not None:
        workspace_id = auth.workspace_id
    if workspace_id is not None:
        stmt = stmt.where(KnowledgeDocument.workspace_id == workspace_id)
    stmt = stmt.order_by(distance).limit(top_k)
    rows = (await session.execute(stmt)).all()
    return {
        "embedding_model": result.model_name,
        "matches": [
            {
                "chunk_id": str(r.id),
                "document_id": str(r.document_id),
                "chunk_idx": r.chunk_idx,
                "text": r.text,
                "document_title": r.title,
                "distance": float(r.distance),
            }
            for r in rows
        ],
    }


@router.post("/{run_id}/byok")
async def authorize_personal_request(
    run_id: UUID,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    """Re-evaluate the exact personal selection immediately before each request."""
    from app.services.byok import resolve

    node = auth.node
    if not node or not node.is_active or node.current_run_id != run_id:
        raise HTTPException(403, "Active paired node required")
    run = await session.get(Run, run_id)
    if (not run or not run.byok_selection or run.workspace_id != node.workspace_id
            or run.user_id != node.created_by_id or run.status != RunStatus.RUNNING.value
            or not (run.app_file_path or "").startswith(f"local:{node.id}:")):
        raise HTTPException(403, "Run does not authorize BYOK")
    selection = await resolve(session, run.user_id, run.workspace_id, "PLANNER", node=node.id)
    if selection != run.byok_selection:
        raise HTTPException(409, "Personal model selection changed")
    return {"selection": selection}


@router.get("/byok/selection/current")
async def personal_selection(
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    from app.services.byok import resolve
    if not auth.node or not auth.node.created_by_id or not auth.workspace_id:
        raise HTTPException(403, "Personal node required")
    return await resolve(session, auth.node.created_by_id, auth.workspace_id,
                         "PLANNER", node=auth.node.id)


@router.get("/byok/services/{service}")
async def personal_service(
    service: str,
    auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    from app.services.byok import membership, policy, require_access
    if not auth.node or not auth.node.created_by_id or not auth.workspace_id:
        raise HTTPException(403, "Personal node required")
    await membership(session, auth.node.created_by_id, auth.workspace_id)
    _, doc = await policy(session)
    require_access(doc, auth.node.created_by_id, auth.workspace_id, service)
    return doc.provider(service)

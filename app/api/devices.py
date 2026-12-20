"""/api/devices and /api/admin/devices — device configuration management.

Admin endpoints let administrators curate which device + OS version
combinations are available to testers in the "New Run" modal. The
worker reports all physically available runtimes on startup; the admin
picks which ones to expose.

The public ``GET /api/devices`` returns only ``is_active=True`` entries
for the tester's dropdown.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import (
    current_active_user,
    require_any_permission,
    require_permission,
)
from app.config import settings
from app.db import get_async_session
from app.models.device_config import DeviceConfig
from app.models.runner_node import RunnerNode
from app.redis_bus import get_redis
from app.models.user import User
from app.schemas.run import (
    DeviceConfigCreate,
    DeviceConfigRead,
    DeviceConfigUpdate,
    SimulatorConfigReport,
    SimulatorDeviceType,
    SimulatorRuntime,
)

logger = logging.getLogger(__name__)

admin_router = APIRouter(prefix="/api/admin/devices", tags=["devices"])
public_router = APIRouter(prefix="/api/devices", tags=["devices"])


# ────────────────────────── public (active devices for testers) ──

@public_router.get("", response_model=list[DeviceConfigRead])
async def list_active_devices(
    _user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> list[DeviceConfig]:
    """Return only is_active=True device configs (for New Run dropdown)."""
    result = await session.execute(
        select(DeviceConfig)
        .where(DeviceConfig.is_active.is_(True))
        .order_by(DeviceConfig.platform, DeviceConfig.device_type)
    )
    return list(result.scalars().all())


# ──────────────────────────── admin CRUD ──

@admin_router.get("", response_model=list[DeviceConfigRead])
async def list_all_devices(
    _user: Annotated[
        User,
        Depends(require_any_permission("devices.view", "dictionaries.view")),
    ],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> list[DeviceConfig]:
    result = await session.execute(
        select(DeviceConfig).order_by(DeviceConfig.platform, DeviceConfig.device_type)
    )
    return list(result.scalars().all())


@admin_router.post(
    "",
    response_model=DeviceConfigRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_device_config(
    payload: DeviceConfigCreate,
    user: Annotated[User, Depends(require_permission("devices.create"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> DeviceConfig:
    device = DeviceConfig(
        platform=payload.platform,
        device_type=payload.device_type,
        device_identifier=payload.device_identifier,
        os_version=payload.os_version,
        os_identifier=payload.os_identifier,
        is_active=True,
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
    _user: Annotated[User, Depends(require_permission("devices.edit"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> DeviceConfig:
    result = await session.execute(
        select(DeviceConfig).where(DeviceConfig.id == device_id)
    )
    device = result.scalar_one_or_none()
    if device is None:
        raise HTTPException(404, "Конфигурация устройства не найдена")
    if payload.is_active is not None:
        device.is_active = payload.is_active
    await session.commit()
    await session.refresh(device)
    return device


@admin_router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_device_config(
    device_id: UUID,
    _user: Annotated[User, Depends(require_permission("devices.delete"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> None:
    result = await session.execute(
        select(DeviceConfig).where(DeviceConfig.id == device_id)
    )
    device = result.scalar_one_or_none()
    if device is None:
        raise HTTPException(404, "Конфигурация устройства не найдена")
    await session.delete(device)
    await session.commit()


# ─────────────── worker-reported available configs (Redis cache) ──

@admin_router.get("/available", response_model=SimulatorConfigReport)
async def get_available_configs(
    _user: Annotated[
        User,
        Depends(require_any_permission("devices.view", "dictionaries.view")),
    ],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = None,
) -> SimulatorConfigReport:
    """Return all runtimes + device types the worker reported as available,
    falling back on serverless to Postgres DeviceConfig / active RunnerNode rows."""
    raw: str | None = None
    try:
        redis = get_redis()
        if workspace_id is not None:
             cached = await redis.get(f"simulator:config:{workspace_id}")
             raw = cached if isinstance(cached, str) else None
        if raw is None:
            cached = await redis.get("simulator:config")
            raw = cached if isinstance(cached, str) else None
    except Exception as exc:
        logger.warning("Redis unavailable while reading simulator:config: %s", exc)

    if raw is not None:
        return SimulatorConfigReport.model_validate_json(raw)

    # Serverless fallback: reconstruct from existing DeviceConfig rows or active RunnerNodes
    existing_devices = (
        await session.execute(
            select(DeviceConfig).order_by(
                DeviceConfig.platform, DeviceConfig.device_type
            )
        )
    ).scalars().all()
    if existing_devices:
        seen_rt: set[tuple[str, str, str]] = set()
        seen_dt: set[tuple[str, str, str]] = set()
        runtimes: list[SimulatorRuntime] = []
        device_types: list[SimulatorDeviceType] = []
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
        return SimulatorConfigReport(runtimes=runtimes, device_types=device_types)

    has_runner = (
        await session.execute(
            select(RunnerNode.id).where(RunnerNode.is_active.is_(True)).limit(1)
        )
    ).scalar_one_or_none()
    if has_runner is not None:
        return SimulatorConfigReport(
            runtimes=[
                SimulatorRuntime(
                    name="iOS 26.4",
                    identifier="com.apple.CoreSimulator.SimRuntime.iOS-26-4",
                    platform="ios",
                ),
                SimulatorRuntime(
                    name="Android 16 (API 36)",
                    identifier="system-images;android-36;google_apis_playstore;arm64-v8a",
                    platform="android",
                ),
            ],
            device_types=[
                SimulatorDeviceType(
                    name="iPhone 17 Pro",
                    identifier="com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro",
                    platform="ios",
                ),
                SimulatorDeviceType(
                    name="Pixel 9 Pro",
                    identifier="pixel_9_pro",
                    platform="android",
                ),
            ],
        )

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "Ни один воркер ещё не передал список доступных симуляторов. "
            "Убедитесь, что хост-воркер или macOS-агент запущен."
        ),
    )

"""/api/baseline-snapshots — manage authenticated simulator session snapshots."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.internal_runs import require_worker_token
from app.auth.users import current_active_user, require_permission, require_workspace_membership
from app.db import get_async_session
from app.models.baseline_snapshot import BaselineSnapshot
from app.models.run import Run
from app.models.user import User

public_router = APIRouter(prefix="/api/baseline-snapshots", tags=["runs"])
internal_router = APIRouter(prefix="/api/internal/runs", tags=["internal"])


class BaselineSnapshotRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID | None = None
    name: str
    bundle_id: str
    platform: str
    simulator_udid: str
    device_type: str | None = None
    os_version: str | None = None
    source_run_id: UUID | None = None
    created_by_user_id: UUID | None = None
    created_at: datetime


class BaselineSnapshotCreate(BaseModel):
    workspace_id: UUID | None = None
    name: str = Field(..., min_length=1, max_length=200)
    bundle_id: str = Field(..., min_length=1, max_length=200)
    platform: str = Field(default="ios", max_length=20)
    simulator_udid: str = Field(..., min_length=1, max_length=64)
    device_type: str | None = Field(default=None, max_length=200)
    os_version: str | None = Field(default=None, max_length=200)


class WorkerBaselineSnapshotReport(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    simulator_udid: str = Field(..., min_length=1, max_length=64)
    device_type: str | None = None
    os_version: str | None = None


@public_router.get("", response_model=list[BaselineSnapshotRead])
async def list_baseline_snapshots(
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = None,
    bundle_id: str | None = None,
    platform: str | None = None,
) -> list[BaselineSnapshot]:
    if workspace_id is not None:
        await require_workspace_membership(session, user, workspace_id)
    q = select(BaselineSnapshot).order_by(BaselineSnapshot.created_at.desc())
    if workspace_id is not None:
        q = q.where(BaselineSnapshot.workspace_id == workspace_id)
    elif "users.view" not in user.permissions:
        q = q.where(BaselineSnapshot.created_by_user_id == user.id)
    if bundle_id:
        q = q.where(BaselineSnapshot.bundle_id == bundle_id)
    if platform:
        q = q.where(BaselineSnapshot.platform == platform)
    return list((await session.execute(q)).scalars().all())


@public_router.post(
    "",
    response_model=BaselineSnapshotRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("runs.create"))],
)
async def create_baseline_snapshot(
    payload: BaselineSnapshotCreate,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> BaselineSnapshot:
    if payload.workspace_id is not None:
        await require_workspace_membership(session, user, payload.workspace_id)
    snap = BaselineSnapshot(
        workspace_id=payload.workspace_id,
        name=payload.name.strip(),
        bundle_id=payload.bundle_id.strip(),
        platform=payload.platform.strip().lower() or "ios",
        simulator_udid=payload.simulator_udid.strip(),
        device_type=(payload.device_type or "").strip() or None,
        os_version=(payload.os_version or "").strip() or None,
        created_by_user_id=user.id,
    )
    session.add(snap)
    await session.commit()
    await session.refresh(snap)
    return snap


@public_router.delete(
    "/{snapshot_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission("runs.create"))],
)
async def delete_baseline_snapshot(
    snapshot_id: UUID,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> None:
    snap = await session.get(BaselineSnapshot, snapshot_id)
    if snap is None:
        raise HTTPException(status_code=404, detail="Слепок сессии не найден")
    if snap.workspace_id is not None:
        await require_workspace_membership(session, user, snap.workspace_id)
    elif "users.view" not in user.permissions and snap.created_by_user_id != user.id:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    await session.delete(snap)
    await session.commit()


@internal_router.post(
    "/{run_id}/baseline-snapshot",
    response_model=BaselineSnapshotRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_worker_token)],
)
async def register_worker_baseline_snapshot(
    run_id: UUID,
    payload: WorkerBaselineSnapshotReport,
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> BaselineSnapshot:
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Запуск не найден")
    snap = BaselineSnapshot(
        workspace_id=run.workspace_id,
        name=payload.name.strip(),
        bundle_id=run.bundle_id,
        platform=run.platform,
        simulator_udid=payload.simulator_udid.strip(),
        device_type=payload.device_type or run.device_type,
        os_version=payload.os_version or run.os_version,
        source_run_id=run.id,
        created_by_user_id=run.user_id,
    )
    session.add(snap)
    await session.commit()
    await session.refresh(snap)
    return snap

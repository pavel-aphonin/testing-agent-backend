"""Local-only builds. Store small authenticated previews for seven days."""
import base64
import binascii
import hashlib
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException, Response
from sqlalchemy import Date, ForeignKey, LargeBinary, String, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, async_session_maker
from app.models.run import Run
from app.models.runner_node import RunnerNode

RETENTION = timedelta(days=7)
MAX_PREVIEW_BYTES = 100_000
MAX_RUN_BYTES = 2_000_000


MONTHLY_LIMIT = 5


class DemoUsage(Base):
    __tablename__ = "demo_usage"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    used: Mapped[int]


def period(now):
    start = now.astimezone(timezone.utc).date().replace(day=1)
    return start, (start + timedelta(days=32)).replace(day=1)


async def quota(session, user_id):
    month, reset = period(datetime.now(timezone.utc))
    usage = await session.get(DemoUsage, (user_id, month))
    used = usage.used if usage else 0
    return {"used": used, "limit": MONTHLY_LIMIT, "remaining": MONTHLY_LIMIT - used,
            "reset_at": reset.isoformat() + "T00:00:00Z"}


async def reserve(session, user_id):
    # ON CONFLICT serializes concurrent creates for this user across all workspaces.
    # Rollback on any subsequent creation error also undoes the reservation.
    now = datetime.now(timezone.utc)
    month, reset = period(now)
    stmt = insert(DemoUsage).values(user_id=user_id, month=month, used=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=[DemoUsage.user_id, DemoUsage.month],
        set_={"used": DemoUsage.used + 1},
        where=DemoUsage.used < MONTHLY_LIMIT,
    ).returning(DemoUsage.used)
    if await session.scalar(stmt) is None:
        until = datetime.combine(reset, datetime.min.time(), tzinfo=timezone.utc)
        raise HTTPException(429, "demo_monthly_limit", headers={
            "Retry-After": str(max(1, int((until - now).total_seconds()) + 1)),
            "Cache-Control": "no-store",
        })


class DemoPreview(Base):
    __tablename__ = "demo_previews"
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    jpeg: Mapped[bytes] = mapped_column(LargeBinary)


async def validate_build(session, payload, user):
    try:
        _, raw_id, handle = payload.app_file_id.split(":")
        node_id = UUID(raw_id)
        if str(node_id) != raw_id or UUID(handle).hex != handle:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Invalid local reference")
    node = await session.get(RunnerNode, node_id)
    if not (node and node.is_active and payload.workspace_id
            and node.workspace_id == payload.workspace_id and node.created_by_id == user.id):
        raise HTTPException(403, "Select a paired personal runner in this workspace")
    if not payload.local_bundle_id or not payload.local_platform or payload.mode != "mc" or payload.parallel_workers != 1:
        raise HTTPException(422, "Local demo requires one deterministic runner")
    return {"app_relative_path": payload.app_file_id, "bundle_id": payload.local_bundle_id,
            "platform": payload.local_platform}


async def store_preview(session, run_id, encoded):
    # Resolve only content already stored under this run. Do not read
    # JPEG bytes back from Postgres when checking repeated edge references.
    if encoded.startswith("preview:"):
        key = encoded[8:]
        if len(key) == 64 and await session.scalar(select(DemoPreview.key).where(
            DemoPreview.run_id == run_id, DemoPreview.key == key
        )):
            return encoded
        raise HTTPException(422, "Unknown demo preview")
    try:
        if len(encoded) > 134_000:
            raise ValueError
        jpeg = base64.b64decode(encoded, validate=True)
        if len(jpeg) > MAX_PREVIEW_BYTES or not jpeg.startswith(b"\xff\xd8\xff") or not jpeg.endswith(b"\xff\xd9"):
            raise ValueError
    except (ValueError, binascii.Error):
        raise HTTPException(422, "Invalid demo preview")
    key = hashlib.sha256(jpeg).hexdigest()
    if not await session.scalar(select(DemoPreview.key).where(
        DemoPreview.run_id == run_id, DemoPreview.key == key
    )):
        used = await session.scalar(select(func.sum(func.octet_length(DemoPreview.jpeg)))
                                    .where(DemoPreview.run_id == run_id))
        if (used or 0) + len(jpeg) > MAX_RUN_BYTES:
            return None
        await session.execute(insert(DemoPreview).values(run_id=run_id, key=key, jpeg=jpeg)
                              .on_conflict_do_nothing())
    return "preview:" + key


async def preview_response(session, run_id, name):
    row = await session.get(DemoPreview, (run_id, name.removeprefix("preview:")))
    if not row:
        raise HTTPException(404, "Preview unavailable")
    return Response(row.jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


async def expire(session, limit=100):
    now = datetime.now(timezone.utc)
    ids = select(Run.id).where(
        Run.demo_sequence.is_not(None),
        ((Run.status.in_(["completed", "failed", "cancelled"])) & (Run.finished_at < now - RETENTION))
        | ((Run.status.in_(["pending", "running"])) & (Run.created_at < now - RETENTION)),
    ).limit(limit).with_for_update(skip_locked=True)
    rows = await session.execute(delete(Run).where(Run.id.in_(ids)).returning(Run.id)
                                 .execution_options(synchronize_session=False))
    return len(rows.all())


async def sweep():
    async with async_session_maker() as session:
        while True:
            count = await expire(session)
            await session.commit()
            if count < 100:
                return

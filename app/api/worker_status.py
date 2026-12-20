"""/api/worker/status — public endpoint for the UI's "Connected" indicator."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.internal_runs import require_worker_token
from app.db import get_async_session
from app.models.runner_node import RunnerNode
from app.redis_bus import get_redis

HEARTBEAT_FRESHNESS_SEC = 15
# 7-minute window covers remote Mac nodes in 5.5-minute cloud eco-sleep
# (preserving Neon Postgres scale-to-zero when no runs are queued).
RUNNER_NODE_FRESHNESS_SEC = 420
HEARTBEAT_KEY = "worker:heartbeat"

public_router = APIRouter(prefix="/api/worker", tags=["worker"])
internal_router = APIRouter(prefix="/api/internal/worker", tags=["worker", "internal"])


@public_router.get("/status")
async def get_worker_status(
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    """Return the worker's connection status across Redis heartbeat and RunnerNodes."""
    best_age: float | None = None
    has_online_runner = False

    try:
        redis = get_redis()
        raw = await redis.get(HEARTBEAT_KEY)
        if raw is not None:
            best_age = max(0.0, time.time() - float(raw))
    except Exception:
        pass

    try:
        latest_hb = (
            await session.execute(
                select(RunnerNode.last_heartbeat_at)
                .where(
                    RunnerNode.is_active.is_(True),
                    RunnerNode.last_heartbeat_at.is_not(None),
                )
                .order_by(RunnerNode.last_heartbeat_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest_hb is not None:
            if latest_hb.tzinfo is None:
                latest_hb = latest_hb.replace(tzinfo=timezone.utc)
            node_age = max(
                0.0, (datetime.now(timezone.utc) - latest_hb).total_seconds()
            )
            if node_age <= RUNNER_NODE_FRESHNESS_SEC:
                has_online_runner = True
            if best_age is None or node_age < best_age:
                best_age = node_age
    except Exception:
        pass

    if best_age is None:
        return {"status": "unknown", "last_heartbeat_ago_sec": None}

    if has_online_runner or best_age <= HEARTBEAT_FRESHNESS_SEC:
        state = "connected"
    else:
        state = "stale"
    return {"status": state, "last_heartbeat_ago_sec": round(best_age, 1)}


@internal_router.post(
    "/heartbeat",
    dependencies=[Depends(require_worker_token)],
)
async def post_heartbeat() -> dict:
    """Worker pings this every few seconds so the UI knows it's alive."""
    try:
        redis = get_redis()
        await redis.set(HEARTBEAT_KEY, str(time.time()), ex=60)
        return {"ok": True}
    except Exception:
        return {"ok": False}

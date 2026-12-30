"""Anonymous client counters and a system-admin-only summary."""

from collections import deque
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import current_active_user
from app.config import settings
from app.db import get_async_session
from app.models.user import User
from app.observability.performance import WEB_MEASURES, report
from app.observability.product import count

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])
WEB_EVENTS = frozenset(
    {
        "client_error",
        "client_rejection",
        "api_network_error",
        "api_server_error",
        "api_timeout",
        "landing_viewed",
        "login_clicked",
        "access_opened",
        "agent_download_clicked",
        "login_viewed",
        "login_submitted",
        "login_succeeded",
        "login_failed",
        "login_offline",
        "boot_slow",
        "boot_failed",
        "boot_retry",
        "dashboard_viewed",
        "run_form_opened",
        "local_build_selected",
        "run_submitted",
        "demo_limit_reached",
        "agent_wake_failed",
        "results_viewed",
        "export_clicked",
    }
)
WEB_EVENTS |= frozenset(
    "view_" + name
    for name in [
        "runs",
        "progress",
        "results",
        "dashboard",
        "templates",
        "packages",
        "settings",
        "profile",
        "byok",
        "help",
        "releases",
        "prompts",
        "scenarios",
        "knowledge",
        "feedback",
        "test_data",
        "users",
        "models",
        "assignments",
        "devices",
        "dictionaries",
        "runners",
        "members",
        "store",
        "apps",
        "admin_apps",
        "other",
    ]
)
# Cap the total public write rate per process. No IP or visitor registry.
_recent: deque[float] = deque(maxlen=240)


@router.post("/web", status_code=204, include_in_schema=False)
async def collect(request: Request):
    if not settings.product_analytics_enabled:
        return Response(status_code=204)
    if request.headers.get("origin") not in settings.cors_allowed_origins:
        raise HTTPException(403)
    if request.headers.get("content-type", "").split(";")[0] != "text/plain":
        raise HTTPException(415)
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > 512:
            raise HTTPException(413)
        body.extend(part)
    names = body.decode("ascii", errors="replace").split(",")
    if len(names) > 12:
        raise HTTPException(400)
    events, samples = [], []
    for name in names:
        if name in WEB_EVENTS:
            events.append((name, "observed", "none"))
            continue
        measure, _, raw = name.partition(":")
        if measure not in WEB_MEASURES or not raw.isdecimal() or len(raw) > 7 or int(raw) > 3600000:
            raise HTTPException(400)
        samples.append((measure, 0, int(raw)))
    now = monotonic()
    if len(_recent) == _recent.maxlen and now - _recent[0] < 60:
        raise HTTPException(429)
    _recent.append(now)
    if samples:
        await count("web", events, samples)
    else:
        await count("web", events)
    return Response(status_code=204)


@router.get("/summary")
async def summary(
    response: Response,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    days: Annotated[int, Query(ge=1, le=90)] = 7,
):
    if not user.is_superuser:
        raise HTTPException(403, "System administrator required")
    response.headers["Cache-Control"] = "private, no-store"
    start = datetime.now(UTC).date() - timedelta(days=days - 1)
    result = await session.execute(
        text("""
        SELECT day, source, event, outcome, latency, total FROM product_counts
        WHERE day >= :start ORDER BY day DESC, source, event, outcome, latency
    """),
        {"start": start},
    )
    traffic = await session.execute(
        text("""
        SELECT day, SUM(total)::bigint AS requests,
               COALESCE(SUM(total) FILTER (WHERE status >= 500), 0)::bigint AS errors
        FROM performance_counts WHERE day >= :start AND source = 'api'
        GROUP BY day ORDER BY day
    """),
        {"start": start},
    )
    return {
        "traffic": [dict(row) for row in traffic.mappings()],
        "enabled": settings.product_analytics_enabled,
        "since_utc": start,
        "counts": [dict(row) for row in result.mappings()],
        "performance": await report(session, start),
    }

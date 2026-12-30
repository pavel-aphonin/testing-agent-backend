"""Bounded, anonymous operational counters. Never pass payloads or actual URLs."""

import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime

from sqlalchemy import text
from starlette.routing import compile_path

from app.config import settings
from app.db import async_session_maker
from app.observability import performance

logger = logging.getLogger(__name__)

# FastAPI route templates, never raw paths. Do not count polling as views.
OPERATIONS = {
    ("POST", "/api/scenarios"): "scenario_created",
    ("POST", "/api/admin/devices"): "device_created",
    ("POST", "/api/workspaces"): "workspace_created",
    ("POST", "/api/invitations"): "invitation_created",
    ("POST", "/api/invitations/{inv_id}/accept"): "invitation_accepted",
    ("POST", "/api/invitations/{inv_id}/decline"): "invitation_declined",
    ("POST", "/api/assistant/chat"): "assistant_request",
    ("POST", "/api/admin/knowledge/documents/upload"): "document_uploaded",
    ("POST", "/api/help/admin/articles"): "article_created",
    ("PUT", "/api/help/admin/articles/{slug}"): "article_updated",
    ("POST", "/auth/jwt/login"): "login",
    ("POST", "/api/help/access-requests"): "access_request",
    ("POST", "/api/help/feedback"): "feedback",
    ("POST", "/api/runners"): "pairing_key_created",
    ("DELETE", "/api/runners/{node_id}"): "runner_removed",
    ("POST", "/api/runs"): "run_created",
    ("POST", "/api/runs/v2"): "run_created",
    ("POST", "/api/runs/{run_id}/cancel"): "run_cancel_requested",
    ("GET", "/api/runs/{run_id}/results"): "results_fetched",
    ("GET", "/api/branding"): "branding_fetched",
    ("PUT", "/api/byok/me/{workspace}/roles/{role}"): "byok_role_assigned",
    ("PUT", "/api/byok/me/{workspace}/keys/{key}"): "byok_key_linked",
    ("DELETE", "/api/byok/me/{workspace}/keys/{key}"): "byok_key_removed",
    ("POST", "/api/byok/admin"): "byok_policy_changed",
}
RUN_STATES = {"running", "completed", "failed", "cancelled"}


# Nested FastAPI routers can expose only the suffix (e.g. /login) in
# scope.route.path. Match the whole path against a fixed list locally.
_MATCHERS = [
    (method, compile_path(template)[0], event) for (method, template), event in OPERATIONS.items()
]


def operation(method: str, path: str) -> str | None:
    return next(
        (event for verb, regex, event in _MATCHERS if verb == method and regex.fullmatch(path)),
        None,
    )


def classify(status: int) -> str:
    if 200 <= status < 300:
        return "ok"
    if status == 429:
        return "limited"
    if status in (401, 403):
        return "denied"
    if status >= 500:
        return "error"
    return "rejected"


def latency(ms: float) -> str:
    for limit in (250, 1000, 3000, 8000, 15000):
        if ms < limit:
            return f"lt_{limit}"
    return "gte_15000"


async def count(
    source: str, events: list[tuple[str, str, str]], samples=(), diagnostic=None
) -> None:
    if not settings.product_analytics_enabled or not (events or samples):
        return
    day = datetime.now(UTC).date()
    rows = [
        {
            "day": day,
            "source": source,
            "event": event,
            "outcome": outcome,
            "latency": bucket,
            "total": n,
        }
        for (event, outcome, bucket), n in sorted(Counter(events).items())
    ]
    try:
        async with asyncio.timeout(1.5), async_session_maker.begin() as session:
            if diagnostic:
                from app.observability.diagnostics import save

                await save(session, day, *diagnostic)
            if samples:
                await session.execute(
                    performance.INSERT, performance.rows_for(day, source, samples)
                )
            if rows:
                await session.execute(
                    text("""
                    INSERT INTO product_counts (day, source, event, outcome, latency, total)
                    VALUES (:day, :source, :event, :outcome, :latency, :total)
                    ON CONFLICT (day, source, event, outcome, latency) DO UPDATE
                    SET total = product_counts.total + EXCLUDED.total
                """),
                    rows,
                )
    except Exception as exc:  # noqa: BLE001 - best effort, separate from business transactions
        logger.warning("Product counters unavailable (%s)", type(exc).__name__)


async def run_transition(before: str, after: str) -> None:
    if before != after and after in RUN_STATES:
        await count("api", [("run_" + after, "ok", "none")])


async def request_metrics(request, status: int, elapsed: float):
    if not settings.product_analytics_enabled:
        return
    try:
        name = operation(request.method, request.scope["path"])
        label = performance.route_label(request)
        events = [(name, classify(status), latency(elapsed))] if name else []
        profile = getattr(request.state, "diagnostics", None)
        await count(
            "api",
            events,
            [(label, status, elapsed)] if label else [],
            diagnostic=(profile, label, status, elapsed) if profile and label else None,
        )
    except Exception as exc:  # noqa: BLE001 - telemetry must fail open
        logger.warning("Request metrics unavailable (%s)", type(exc).__name__)

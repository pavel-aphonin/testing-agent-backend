"""No request content, SQL, identifiers, tokens or local variables in traces."""

import asyncio
import hmac
import json
import logging
import re
import uuid
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter

from sqlalchemy import event, text

from app.config import settings
from app.db import engine

log = logging.getLogger(__name__)
TRACE = re.compile(r"00-([a-f0-9]{32})-([a-f0-9]{16})-0[01]")
_current = ContextVar("request_profile", default=None)


@dataclass
class Profile:
    trace_id: uuid.UUID = field(default_factory=uuid.uuid4)
    parent_id: str | None = None
    cold: bool = False
    init: float = 0
    queries: int = 0
    db: float = 0
    sent: int = 0
    received: int = 0
    actor: bytes | None = None
    samples: Counter = field(default_factory=Counter)

    def __post_init__(self):
        self.started = perf_counter()

    @classmethod
    def from_request(cls, request, cold):
        item = cls(cold=cold)
        parent = TRACE.fullmatch(request.headers.get("traceparent", ""))
        if parent and int(parent[1], 16) and int(parent[2], 16):
            item.trace_id, item.parent_id = uuid.UUID(hex=parent[1]), parent[2]
        request.state.diagnostics = item
        return item


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def before_sql(conn, cursor, statement, parameters, context, executemany):
    item = _current.get()
    if item is not None:
        item.queries += 1
        context.markov_start = perf_counter()


@event.listens_for(engine.sync_engine, "after_cursor_execute")
def after_sql(conn, cursor, statement, parameters, context, executemany):
    item = _current.get()
    start = getattr(context, "markov_start", None)
    if item is not None and start is not None:
        item.db += (perf_counter() - start) * 1000


def account(user):
    item = _current.get()
    if item and user and user.is_active:
        # Domain-separated pseudonym. Only daily distinct membership is persisted.
        item.actor = hmac.digest(
            settings.jwt_secret.encode(), b"activity-v1/" + user.id.bytes, "sha256"
        )


def sample(task, item):
    """Cooperative wall-clock samples, not CPU time. Bound depth and overhead."""
    if task.done():
        return
    frame = task.get_coro()
    stack = []
    for _ in range(48):
        f = getattr(frame, "cr_frame", None)
        if not f:
            break
        module = f.f_globals.get("__name__", "")
        if module.startswith("app."):
            stack.append(module + "." + f.f_code.co_name)
        frame = getattr(frame, "cr_await", None)
    item.samples[" > ".join(stack[-4:]) or "framework"] += 1
    if sum(item.samples.values()) < 100:
        item.timer = asyncio.get_running_loop().call_later(0.05, sample, task, item)


class Instrument:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if not settings.product_analytics_enabled:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await self.websocket(scope, receive, send)
        item = scope.get("state", {}).get("diagnostics")
        if item is None:
            return await self.app(scope, receive, send)
        token = _current.set(item)
        item.timer = asyncio.get_running_loop().call_later(
            0.05, sample, asyncio.current_task(), item
        )
        try:
            await self.app(scope, receive, send)
        finally:
            item.timer.cancel()
            _current.reset(token)

    async def websocket(self, scope, receive, send):
        from app.observability.product import count

        item = Profile()
        code = 1006
        accepted = False

        async def incoming():
            nonlocal code
            msg = await receive()
            if msg["type"] == "websocket.disconnect":
                code = msg.get("code", 1006)
            elif msg["type"] == "websocket.receive":
                item.received += 1
            return msg

        async def outgoing(msg):
            nonlocal code, accepted
            await send(msg)
            if msg["type"] == "websocket.accept":
                accepted = True
            elif msg["type"] == "websocket.send":
                item.sent += 1
            elif msg["type"] == "websocket.close" and code == 1006:
                code = msg.get("code", 1000)

        try:
            await self.app(scope, incoming, outgoing)
        except Exception:
            code = 1011
            raise
        finally:
            template = getattr(scope.get("route"), "path", "")
            route = "WS " + (
                template
                if template in {"/ws/runs/{run_id}", "/ws/admin/downloads/{download_id}"}
                else "(unmatched)"
            )
            status = code if code in (1000, 1001, 1006, 1008, 1011) else 0
            elapsed = (perf_counter() - item.started) * 1000
            await count(
                "ws",
                [("ws_open" if accepted else "ws_rejected", "observed", "none")],
                [(route, status, elapsed)],
                diagnostic=(item, route, status, elapsed),
            )


async def save(session, day, item, route, status, elapsed):
    ws = route.startswith("WS ")
    await session.execute(
        text("""
        INSERT INTO request_profiles
        (trace_id,parent_id,route,status,elapsed_ms,init_ms,db_ms,queries,cold,sent,received,profile)
        VALUES (:id,:parent,:route,:status,:elapsed,:init,:db,:queries,:cold,:sent,:received,CAST(:profile AS jsonb))
    """),
        {
            "id": item.trace_id,
            "parent": item.parent_id,
            "route": route,
            "status": status,
            "elapsed": round(elapsed),
            "init": round(item.init),
            "db": round(item.db),
            "queries": item.queries,
            "cold": item.cold,
            "sent": item.sent,
            "received": item.received,
            "profile": json.dumps(item.samples.most_common(8)),
        },
    )
    if item.actor and not route.startswith(
        (
            "GET /api/notifications",
            "GET /api/worker/status",
            "GET /api/release-notes",
            "GET /api/runners",
        )
    ):
        await session.execute(
            text("INSERT INTO activity_days VALUES (:day,:actor) ON CONFLICT DO NOTHING"),
            {"day": day, "actor": item.actor},
        )
    reason = None
    if ws and status in (1006, 1011):
        reason = "websocket"
    elif not ws and status >= 500:
        reason = "http_5xx"
    elif not ws and elapsed >= 3000:
        reason = "slow_api"
    if reason:
        await session.execute(
            text("""
            WITH incident AS (
                INSERT INTO diagnostic_alerts VALUES (date_bin('15 min',now(),timestamptz '2000-01-01 UTC'),:reason,:route,1)
                ON CONFLICT (window_start,reason,route) DO UPDATE SET hits=diagnostic_alerts.hits+1
                RETURNING hits
            )
            INSERT INTO notifications(id,user_id,type,title,body,action_url,is_read)
            SELECT gen_random_uuid(),users.id,'monitoring',:title,:body,'/settings?tab=metrics',false
            FROM users CROSS JOIN incident
            WHERE is_superuser AND is_active AND hits=:threshold
        """),
            {
                "reason": reason,
                "route": route,
                "title": {
                    "http_5xx": "API · HTTP 5xx",
                    "slow_api": "API ≥ 3 s × 3",
                    "websocket": "WebSocket × 3",
                }[reason],
                "body": route,
                "threshold": 1 if reason == "http_5xx" else 3,
            },
        )


async def clean(session):
    await session.execute(
        text("DELETE FROM request_profiles WHERE recorded_at < now()-interval '24 hours'")
    )
    await session.execute(
        text("DELETE FROM activity_days WHERE day < (now() AT TIME ZONE 'UTC')::date - 89")
    )
    await session.execute(
        text("DELETE FROM diagnostic_alerts WHERE window_start < now()-interval '30 days'")
    )


async def audience(session, today):
    rows = await session.execute(
        text("""
      WITH activity AS (
        SELECT actor, min(day) AS first_day, max(day) AS last_day, array_agg(day) AS active
        FROM activity_days WHERE day BETWEEN CAST(:today AS date)-89 AND :today GROUP BY actor
      )
      SELECT count(*) FILTER (WHERE last_day=:today) AS dau,
        count(*) FILTER (WHERE last_day>CAST(:today AS date)-7) AS wau,
        count(*) FILTER (WHERE last_day>CAST(:today AS date)-30) AS mau,
        n, count(*) FILTER (WHERE first_day+n<:today) AS eligible,
        count(*) FILTER (WHERE first_day+n<:today AND first_day+n=ANY(active)) AS returned
      FROM (VALUES (1),(7),(30)) intervals(n) LEFT JOIN activity ON true GROUP BY n ORDER BY n
    """),
        {"today": today},
    )
    items = [dict(row) for row in rows.mappings()]
    return {
        **{k: items[0][k] for k in ("dau", "wau", "mau")},
        "cohorts": [{k: r[k] for k in ("n", "eligible", "returned")} for r in items],
    }


async def engineering(session, start, panel, trace=None):
    from app.observability.performance import report

    async def rows(query, **params):
        return [dict(r) for r in (await session.execute(text(query), params)).mappings()]

    if panel == "routes":
        metrics = await report(session, start)
        routes = []
        for m in metrics:
            if m["source"] not in {"api", "ws"}:
                continue
            codes = m.pop("statuses")
            routes.append(
                {
                    **m,
                    "codes": ", ".join(f"{k} × {v}" for k, v in sorted(codes.items())),
                    "errors": sum(
                        v
                        for k, v in codes.items()
                        if (k >= 500 if m["source"] == "api" else k in (1006, 1011))
                    ),
                }
            )
        routes.sort(key=lambda m: -m["max"])
        return {"routes": routes}
    if panel == "profiles":
        profiles = await rows(
            """
            SELECT recorded_at,route,status,elapsed_ms,db_ms,queries,init_ms,cold,sent,received,
              replace(trace_id::text,'-','') AS trace_id, parent_id, profile::text AS stack
            FROM request_profiles WHERE recorded_at >= now()-interval '24 hours'
              AND (CAST(:trace AS uuid) IS NULL OR trace_id=CAST(:trace AS uuid))
            ORDER BY elapsed_ms DESC LIMIT 100
        """,
            trace=trace,
        )
        return {"profiles": profiles}
    if panel == "windows":
        windows = await rows("""
            SELECT date_bin('5 min',recorded_at,timestamptz '2000-01-01 UTC') AS time,
            count(*) AS requests, count(*) FILTER (WHERE status>=500) AS errors,
            count(*) FILTER (WHERE cold) AS cold_starts,
            percentile_disc(.95) WITHIN GROUP (ORDER BY elapsed_ms) AS p95,
            max(elapsed_ms) AS peak, max(db_ms) AS db_peak, sum(queries) AS queries
            FROM request_profiles WHERE recorded_at >= now()-interval '24 hours' AND route NOT LIKE 'WS %'
            GROUP BY 1 ORDER BY 1
        """)
        return {"windows": windows}
    if panel == "alerts":
        alerts = await rows(
            """
            SELECT window_start,reason,route,hits FROM diagnostic_alerts WHERE window_start>=:start
            AND (reason='http_5xx' OR hits>=3) ORDER BY window_start DESC LIMIT 100
        """,
            start=start,
        )
        return {"alerts": alerts}
    if panel == "events":
        events = await rows(
            """
            SELECT event,outcome,sum(total)::bigint AS total FROM product_counts
            WHERE day>=:start AND source IN ('api','ws') GROUP BY event,outcome ORDER BY 3 DESC
        """,
            start=start,
        )
        return {"events": events}

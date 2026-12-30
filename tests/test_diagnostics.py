import asyncio
import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from starlette.requests import Request

from app.api import product as routes
from app.observability import diagnostics as d
from app.observability import product


def test_profile_no_raw_input():
    for header in ("", "CANARY", "00-" + "0" * 32 + "-" + "f" * 16 + "-01"):
        req = Request({"type": "http", "headers": [(b"traceparent", header.encode())]})
        item = d.Profile.from_request(req, True)
        assert item.trace_id.int and item.parent_id is None
    req = Request(
        {
            "type": "http",
            "headers": [(b"traceparent", b"00-" + b"a" * 32 + b"-" + b"b" * 16 + b"-01")],
        }
    )
    item = d.Profile.from_request(req, False)
    assert item.trace_id.hex == "a" * 32 and item.parent_id == "b" * 16


def test_socket_no_url_or_message(monkeypatch):
    async def handler(scope, receive, send):
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.send", "text": "CANARY"})
        await receive()
        await send({"type": "websocket.close", "code": 1000})

    write = AsyncMock()
    monkeypatch.setattr(product, "count", write)
    monkeypatch.setattr(d.settings, "product_analytics_enabled", True)
    scope = {
        "type": "websocket",
        "route": SimpleNamespace(path="/ws/runs/{run_id}"),
        "path": "/ws/runs/CANARY",
    }
    asyncio.run(
        d.Instrument(handler)(
            scope,
            AsyncMock(return_value={"type": "websocket.receive", "text": "CANARY"}),
            AsyncMock(),
        )
    )
    assert "CANARY" not in repr(write.await_args)
    item, route, status, _ = write.await_args.kwargs["diagnostic"]
    assert item.sent == item.received == 1 and status == 1000 and route == "WS /ws/runs/{run_id}"


@pytest.mark.asyncio
async def test_reader_scope(monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    read = AsyncMock(return_value={"routes": []})
    monkeypatch.setattr(d, "engineering", read)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        url = "/api/telemetry/engineering"
        monkeypatch.delenv("GRAFANA_READER_SHA256", raising=False)
        assert (await client.get(url)).status_code == 403
        import hashlib

        secret = uuid.uuid4().hex * 2
        monkeypatch.setenv("GRAFANA_READER_SHA256", hashlib.sha256(secret.encode()).hexdigest())
        assert (
            await client.get(url, headers={"Authorization": "Bearer " + "a" * 64})
        ).status_code == 403
        client.headers.update({"Authorization": "Bearer " + secret})
        assert (await client.get(url + "?panel=users")).status_code == 422
        assert (await client.get(url + "?trace=CANARY")).status_code == 422
        assert (await client.get(url + "?trace=")).status_code == 200
        assert (await client.get("/api/telemetry/summary")).status_code == 401
        read.assert_awaited_once()


@pytest.mark.skipif(
    os.getenv("MARKOV_DIAGNOSTICS_TEST_DB") != "1", reason="Disposable migrated PostgreSQL only"
)
@pytest.mark.asyncio
async def test_profile_alerts_and_return_days():
    from datetime import UTC, datetime, timedelta

    from app.db import async_session_maker

    today = datetime.now(UTC).date()
    async with async_session_maker() as session:
        await session.execute(
            text(
                "CREATE TEMP TABLE activity_days (LIKE public.activity_days INCLUDING ALL) ON COMMIT DROP"
            )
        )
        await session.execute(
            text(
                "CREATE TEMP TABLE diagnostic_alerts (LIKE public.diagnostic_alerts INCLUDING ALL) ON COMMIT DROP"
            )
        )
        await session.execute(
            text(
                "CREATE TEMP TABLE notifications (LIKE public.notifications INCLUDING ALL) ON COMMIT DROP"
            )
        )
        await session.execute(
            text(
                "CREATE TEMP TABLE users (id uuid, is_superuser boolean, is_active boolean) ON COMMIT DROP"
            )
        )
        await session.execute(
            text(
                "INSERT INTO users VALUES (gen_random_uuid(),true,true),(gen_random_uuid(),false,true)"
            )
        )
        item = d.Profile(actor=b"daily")
        for days in (31, 30, 24, 1, 0, 0):
            await d.save(session, today - timedelta(days=days), item, "GET /api/example", 200, 3355)
        for code in (500, 502):
            await d.save(session, today, item, "GET /api/example", code, 1)
        assert await session.scalar(text("SELECT count(*) FROM notifications")) == 2
        data = await d.audience(session, today)
        assert data["dau"] == data["wau"] == data["mau"] == 1
        assert [v["returned"] for v in data["cohorts"]] == [1, 1, 1]
        await d.clean(session)
        await session.rollback()

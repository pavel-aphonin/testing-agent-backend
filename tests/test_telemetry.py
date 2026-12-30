import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI
from starlette.responses import Response

from app.api import product as api
from app.observability import product, sentry


def test_error_payload_contains_no_input():
    hint = {"attachments": ["CANARY"]}
    event = sentry._safe_event(
        {
            "request": {"url": "CANARY"},
            "user": {"email": "CANARY"},
            "extra": {"x": "CANARY"},
            "exception": {
                "values": [
                    {
                        "type": "KeyError",
                        "value": "CANARY",
                        "stacktrace": {
                            "frames": [{"module": "app.main", "vars": {"secret": "CANARY"}}]
                        },
                    }
                ]
            },
        },
        hint,
    )
    assert "CANARY" not in repr((event, hint))
    assert event["exception"]["values"][0]["type"] == "KeyError"


def test_only_known_actions():
    assert product.operation("POST", "/auth/jwt/login") == "login"
    assert product.operation("GET", "/api/runs/CANARY/results") == "results_fetched"
    assert product.operation("PUT", "/api/byok/me/CANARY/keys/CANARY") == "byok_key_linked"
    assert product.operation("GET", "/api/runs/CANARY") is None
    assert product.classify(429) == "limited"
    assert product.latency(3000) == "lt_8000"


def test_accept_only_bounded_batches(monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    origin = "https://web.example.org"
    monkeypatch.setattr(api.settings, "cors_allowed_origins_csv", origin)
    monkeypatch.setattr(api.settings, "product_analytics_enabled", True)
    monkeypatch.setattr(api, "_recent", api.deque(maxlen=1))
    write = AsyncMock()
    monkeypatch.setattr(api, "count", write)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin
        ) as client:
            url = "/api/telemetry/web"
            assert (await client.post(url, content="login_viewed")).status_code == 403
            client.headers.update({"Origin": origin, "Content-Type": "text/plain"})
            for invalid in [
                "run_completed",
                "login_viewed,email",
                ",".join(["login_clicked"] * 13),
            ]:
                assert (await client.post(url, content=invalid)).status_code == 400
            assert (await client.post(url, content="x" * 513)).status_code == 413
            assert (await client.post(url, content="login_viewed")).status_code == 204
            assert (await client.post(url, content="login_viewed")).status_code == 429
            monkeypatch.setattr(api.settings, "product_analytics_enabled", False)
            assert (await client.post(url, content="login_viewed")).status_code == 204
            write.assert_awaited_once_with("web", [("login_viewed", "observed", "none")])

    asyncio.run(check())


def test_non_admin_rejected_before_query():
    import pytest

    session = AsyncMock()
    with pytest.raises(api.HTTPException) as error:
        asyncio.run(api.summary(Response(), SimpleNamespace(is_superuser=False), session))
    assert error.value.status_code == 403
    session.execute.assert_not_called()


def test_duplicate_status_ignored(monkeypatch):
    write = AsyncMock()
    monkeypatch.setattr(product, "count", write)
    asyncio.run(product.run_transition("completed", "completed"))
    asyncio.run(product.run_transition("running", "completed"))
    write.assert_awaited_once_with("api", [("run_completed", "ok", "none")])

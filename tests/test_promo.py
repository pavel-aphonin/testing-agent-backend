"""Exercise the public contract without any external services.

The integration test uses only a temporary table on an explicitly configured
local PostgreSQL socket. Run with python -m unittest discover -s tests.
"""
import os
import secrets
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

with patch.dict(os.environ, {
    "JWT_SECRET": secrets.token_hex(32), "WORKER_TOKEN": secrets.token_hex(32),
    "INITIAL_ADMIN_PASSWORD": secrets.token_hex(24), "INITIAL_ADMIN_EMAIL": "demo@example.org",
    "DATABASE_URL": "postgresql+asyncpg://localhost/postgres",
}):
    from app.api.help import AccessRequest, router
    from app.auth.users import current_active_user
    from app.db import get_async_session

BASE = {"language": "ru", "email": "promo@example.org"}
TAGS = {"utm_source": "youtube", "utm_medium": "social",
        "utm_campaign": "markov_vertical", "utm_content": "ru-a"}
POST = "/api/help/access-requests"
STATS = "/api/help/admin/access-requests/stats"


class Contract(unittest.TestCase):
    def test_unmarked_and_marked(self):
        self.assertIsNone(AccessRequest(**BASE).attribution)
        request = AccessRequest(**BASE, attribution=TAGS)
        self.assertEqual(request.attribution.model_dump(), TAGS)

    def test_invalid_fields(self):
        for fields in [{"utm_source": "name@example.org"}, {"utm_content": "en-qr"},
                       {"utm_medium": "qr"}, {"utm_source": "qr"}, {"utm_content": "ru-c"},
                       {"utm_campaign": "other"}, {"utm_source": "x"*49}, {"extra": "url"}]:
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                AccessRequest(**BASE, attribution={**TAGS, **fields})


@unittest.skipUnless(os.getenv("PROMO_TEST_SOCKET"), "Set PROMO_TEST_SOCKET to a test PostgreSQL socket directory")
class PromoIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_access_and_report(self):
        socket = os.environ["PROMO_TEST_SOCKET"]
        self.assertTrue(os.path.isabs(socket))
        engine = create_async_engine("postgresql+asyncpg://localhost/postgres", connect_args={
            "host": socket, "port": int(os.getenv("PROMO_TEST_PORT", "5432"))})
        self.addAsyncCleanup(engine.dispose)
        async with engine.connect() as conn:
            await conn.execute(text("""CREATE TEMP TABLE feedback_tickets (
                id uuid PRIMARY KEY, user_id uuid, user_email text, kind text, subject text,
                body text, context jsonb, status text, external_id text, admin_notes text,
                created_at timestamptz DEFAULT now(), updated_at timestamptz
            ) ON COMMIT DROP"""))
            async def session():
                async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint") as db:
                    yield db

            app = FastAPI()
            app.include_router(router)
            app.dependency_overrides[get_async_session] = session
            today = datetime.now(timezone.utc).date().isoformat()
            dates = {"start": today, "end": today}
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
                for email, tags in [
                    ("one", TAGS), ("two", {**TAGS, "utm_content": "ru-b"}),
                    ("ONE", {**TAGS, "utm_content": "ru-b"}),
                    ("qr", {**TAGS, "utm_medium": "qr", "utm_source": "qr", "utm_content": "en-qr"}),
                    ("plain", None),
                ]:
                    body = {**BASE, "email": email+"@example.org"}
                    if tags:
                        body["attribution"] = tags
                    r = await api.post(POST, json=body)
                    self.assertEqual((r.status_code, r.json()), (202, {"accepted": True}))
                self.assertEqual(await conn.scalar(text("SELECT count(*) FROM pg_temp.feedback_tickets")), 4)
                self.assertEqual((await api.get(STATS, params=dates)).status_code, 401)
                user = SimpleNamespace(is_superuser=False, permissions=[])
                app.dependency_overrides[current_active_user] = lambda: user
                self.assertEqual((await api.get(STATS, params=dates)).status_code, 403)
                user.permissions.append("users.view")
                await conn.execute(text("UPDATE pg_temp.feedback_tickets SET status='closed'"))
                report = await api.get(STATS, params=dates)
                self.assertEqual(report.json(), [
                    {"source": "qr", "content": "en-qr", "requests": 1},
                    {"source": "youtube", "content": "ru-a", "requests": 1},
                    {"source": "youtube", "content": "ru-b", "requests": 1},
                ])
                timed = await api.get(STATS, params={**dates, "include_last": "true"})
                self.assertEqual(timed.status_code, 200)
                rows = timed.json()
                timestamps = [datetime.fromisoformat(row.pop("last_request")) for row in rows]
                self.assertTrue(all(value.tzinfo is not None for value in timestamps))
                self.assertEqual(rows, report.json())
                empty = await api.get(STATS, params={"start": "2000-01-01", "end": "2000-01-01"})
                self.assertEqual(empty.json(), [])
                invalid = await api.get(STATS, params={"start": "2026-03-01", "end": "2026-01-01"})
                self.assertEqual(invalid.status_code, 422)

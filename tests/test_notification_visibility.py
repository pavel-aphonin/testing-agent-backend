"""Keep the notification list and counter in sync across invitation responses."""
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.api.notifications import list_notifications, unread_count


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("PROMO_TEST_SOCKET"), reason="Needs a temporary PostgreSQL socket")
async def test_invitation_visibility():
    engine = create_async_engine("postgresql+asyncpg://localhost/postgres", connect_args={
        "host": os.environ["PROMO_TEST_SOCKET"], "port": int(os.getenv("PROMO_TEST_PORT", "5432")),
    })
    me, other, invite = uuid4(), uuid4(), uuid4()
    actor = SimpleNamespace(id=me)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("""CREATE TEMP TABLE notifications (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid, type text, title text,
                body text, payload jsonb, action_url text, is_read boolean DEFAULT false,
                created_at timestamptz DEFAULT now()
            ) ON COMMIT DROP"""))
            await conn.execute(text("""CREATE TEMP TABLE workspace_invitations (
                id uuid PRIMARY KEY, invitee_user_id uuid, status text
            ) ON COMMIT DROP"""))
            await conn.execute(text("""INSERT INTO workspace_invitations VALUES (:id, :me, 'pending')"""),
                               {"id": invite, "me": me})
            await conn.execute(text("""INSERT INTO notifications (user_id, type, payload) VALUES
                (:me, 'run_completed', NULL),
                (:other, 'run_completed', NULL),
                (:me, 'workspace_invite', jsonb_build_object('invitation_id', CAST(:id AS text))),
                (:other, 'workspace_invite', jsonb_build_object('invitation_id', CAST(:id AS text))),
                (:me, 'workspace_invite', '{}')"""), {"me": me, "other": other, "id": str(invite)})
            async with AsyncSession(bind=conn) as db:
                assert len(await list_notifications(actor, db)) == 2
                assert await unread_count(actor, db) == {"count": 2}
                assert await unread_count(SimpleNamespace(id=other), db) == {"count": 1}
                for status in ("accepted", "declined"):
                    await db.execute(text("UPDATE workspace_invitations SET status = :s"), {"s": status})
                    assert [n.type for n in await list_notifications(actor, db)] == ["run_completed"]
                    assert await unread_count(actor, db) == {"count": 1}
                await db.execute(text("UPDATE notifications SET is_read = true"))
                assert await list_notifications(actor, db, unread_only=True) == []
                assert await unread_count(actor, db) == {"count": 0}
                assert len(await list_notifications(actor, db)) == 1
    finally:
        await engine.dispose()

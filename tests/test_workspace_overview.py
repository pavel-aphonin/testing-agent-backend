"""Access and local-calendar contract for the workspace overview."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from app.api import dashboards


@pytest.mark.asyncio
async def test_non_member_cannot_read_overview(monkeypatch):
    monkeypatch.setattr(dashboards, "_ws_member_role", AsyncMock(return_value=None))
    db = AsyncMock()
    user = SimpleNamespace(id=uuid4(), permissions=[])
    with pytest.raises(HTTPException) as exc:
        await dashboards.workspace_overview(uuid4(), user, db, 7, "UTC")
    assert exc.value.status_code == 403
    db.execute.assert_not_awaited()
    db.scalar.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", ["invalid/timezone", "../unsafe", ""])
async def test_invalid_time_zone_rejected_before_aggregation(zone):
    db = AsyncMock()
    user = SimpleNamespace(permissions=["users.view"])
    with pytest.raises(HTTPException) as exc:
        await dashboards.workspace_overview(uuid4(), user, db, 7, zone)
    assert exc.value.status_code == 422
    db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_zero_days_filled_and_today_uses_request_zone(monkeypatch):
    fixed = datetime.fromisoformat("2026-12-27T23:30:00+00:00")
    clock = Mock()
    clock.now.side_effect = fixed.astimezone
    monkeypatch.setattr(dashboards, "datetime", clock)
    zone = "Asia/Vladivostok"
    today = fixed.astimezone(ZoneInfo(zone)).date()
    rows = Mock()
    rows.all.return_value = [(today, 3, 2)]
    apps = Mock()
    apps.mappings.return_value.all.return_value = [{"bundle_id": "demo", "total": 3}]
    recent = Mock()
    recent.mappings.return_value.all.return_value = []
    db = AsyncMock()
    db.execute.side_effect = [rows, apps, recent]
    db.scalar.side_effect = [6, 1]
    user = SimpleNamespace(permissions=["users.view"])
    data = await dashboards.workspace_overview(uuid4(), user, db, 2, zone)
    assert jsonable_encoder(data["series"]) == [
        {"day": "2026-12-27", "total": 0, "completed": 0},
        {"day": "2026-12-28", "total": 3, "completed": 2},
    ]
    assert data["apps"] == [{"bundle_id": "demo", "total": 3}]
    assert data["screens"] == 6
    assert data["defects"] == 1

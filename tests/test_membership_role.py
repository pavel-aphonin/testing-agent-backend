"""Workspace role changes must never change global permissions or transfer ownership."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import workspaces as api


@pytest.mark.parametrize("payload", [{"role": "owner"}, {"role": "admin"}, {"role": "member", "user_id": 1}])
def test_reject_invalid_payload(payload):
    with pytest.raises(ValidationError):
        api.MembershipRoleChange(**payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("case,code", [
    ("ordinary", 403), ("self", 403), ("owner", 409), ("missing", 404),
    ("moderator", 200), ("manager", 200),
])
async def test_change_role(monkeypatch, case, code):
    ws = uuid4()
    actor = SimpleNamespace(id=uuid4(), permissions=["users.manage"] if case == "manager" else [])
    target = actor.id if case == "self" else uuid4()
    member = SimpleNamespace(id=uuid4(), role="owner" if case == "owner" else "member", joined_at=None)
    db = AsyncMock()
    db.scalar.side_effect = [None if case == "missing" else member, "example@example.org"]
    monkeypatch.setattr(api, "_get_workspace", AsyncMock())
    require = AsyncMock(side_effect=HTTPException(403) if case == "ordinary" else None)
    monkeypatch.setattr(api, "_require_ws_role", require)
    change = api.change_member_role(ws, target, api.MembershipRoleChange(role="moderator"), actor, db)
    if code == 200:
        result = await change
        assert result["role"] == member.role == "moderator"
        assert (result["workspace_id"], result["user_id"]) == (ws, target)
        db.commit.assert_awaited_once()
    else:
        with pytest.raises(HTTPException) as error:
            await change
        assert error.value.status_code == code
        db.commit.assert_not_awaited()
    if case == "manager":
        require.assert_not_awaited()
    else:
        require.assert_awaited_once_with(ws, actor, db, api.WsRole.MODERATOR)

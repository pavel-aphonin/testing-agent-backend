"""Sharing a Mac permits workspace work, never control of someone else's Mac."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select

from app.api.internal_runs import AuthenticatedWorker, _worker_device_visibility
from app.api.runners import _ensure_node_access, _serialize_node
from app.models.device_config import DeviceConfig
from app.models.runner_node import RunnerNode
from app.models.user import User


@pytest.fixture
def node():
    return RunnerNode(
        id=uuid4(), workspace_id=uuid4(), created_by_id=uuid4(),
        is_shared=False, is_active=True, name="test Mac", profile_mode="core_only",
        current_run_id=uuid4(), hostname="private", token_prefix="masked",
        capabilities_json={"simulator_report": {"local": True}},
        last_heartbeat_at=datetime.now(UTC), created_at=datetime.now(UTC),
    )


def test_team_projection_redacts_private_inventory(node):
    node.is_shared = True
    public = _serialize_node(node, owner=False)
    assert public.status == "busy"
    assert not public.token_prefix
    assert public.capabilities_json is public.hostname is public.current_run_id is None
    assert _serialize_node(node).current_run_id == node.current_run_id


@pytest.mark.asyncio
@pytest.mark.parametrize("admin", [True, False])
async def test_sharing_does_not_delegate_control(node, admin):
    node.is_shared = True
    member = User(id=uuid4(), is_superuser=admin)
    with pytest.raises(HTTPException) as denied:
        await _ensure_node_access(None, member, node)
    assert denied.value.status_code == 403


@pytest.mark.parametrize("shared", [True, False])
def test_worker_can_manage_only_assigned_local_and_opted_in_cloud_devices(node, shared):
    node.is_shared = shared
    auth = AuthenticatedWorker(node=node, workspace_id=node.workspace_id)
    space, owner, runner = node.workspace_id.hex, node.created_by_id.hex, node.id.hex
    other = uuid4().hex
    with create_engine("sqlite://").connect() as db:
        db.exec_driver_sql(
            "CREATE TABLE device_configs (name TEXT, scope TEXT, workspace_id TEXT,"
            " owner_user_id TEXT, runner_node_id TEXT)"
        )
        db.exec_driver_sql(
            "INSERT INTO device_configs VALUES (?, ?, ?, ?, ?)",
            [
                ("personal", "local", space, owner, runner),
                ("unbound", "local", space, owner, None),
                ("foreign_owner", "local", space, other, None),
                ("foreign_mac", "local", space, owner, other),
                ("foreign_space", "local", other, owner, None),
                ("team", "cloud", space, None, runner),
                ("team_unbound", "cloud", space, None, None),
                ("other_team", "cloud", other, None, None),
                ("other_mac", "cloud", space, None, other),
            ],
        )
        visible = db.scalars(select(DeviceConfig.name).where(_worker_device_visibility(auth)))
        expected = {"personal", "unbound"}
        if shared:
            expected.update({"team", "team_unbound"})
        assert set(visible) == expected

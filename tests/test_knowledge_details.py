"""Metadata edits and fragment reads leave content and embeddings intact."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import knowledge as api
from app.schemas.knowledge import KnowledgeDocumentRename


@pytest.mark.parametrize("payload", [{"title": "  "}, {"title": "a"*301}, {"title": "A", "content": "B"}])
def test_invalid_metadata(payload):
    with pytest.raises(ValidationError):
        KnowledgeDocumentRename(**payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_rename_checks_scope(monkeypatch, allowed):
    doc = SimpleNamespace(workspace_id=uuid4(), title="before", content="original")
    session = AsyncMock()
    session.get.return_value = doc
    gate = AsyncMock(side_effect=None if allowed else HTTPException(403))
    monkeypatch.setattr(api, "require_workspace_membership", gate)
    user = object()
    call = api.rename_document(uuid4(), KnowledgeDocumentRename(title="  after "), user, session)
    if allowed:
        assert (await call).title == "after"
        session.commit.assert_awaited_once()
    else:
        with pytest.raises(HTTPException) as err:
            await call
        assert err.value.status_code == 403 and doc.title == "before"
        session.commit.assert_not_awaited()
    gate.assert_awaited_once_with(session, user, doc.workspace_id)
    assert doc.content == "original"


@pytest.mark.asyncio
@pytest.mark.parametrize("position,code", [(0, 404), (2, 200), (3, 404), (1, 403)])
async def test_fragment_access_and_range(monkeypatch, position, code):
    session = AsyncMock()
    session.get.return_value = SimpleNamespace(workspace_id=uuid4(), chunk_count=2)
    session.scalar.return_value = "Second"
    gate = AsyncMock(side_effect=HTTPException(403) if code == 403 else None)
    monkeypatch.setattr(api, "require_workspace_membership", gate)
    call = api.read_chunk(uuid4(), position, object(), session)
    if code == 200:
        assert await call == {"text": "Second"}
    else:
        with pytest.raises(HTTPException) as error:
            await call
        assert error.value.status_code == code
        session.scalar.assert_not_awaited()
    gate.assert_awaited_once()

"""Pydantic schemas for the knowledge base."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class KnowledgeDocumentSummary(BaseModel):
    """Lightweight projection used for the admin list view."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    source_filename: str | None
    source_type: str
    embedding_model: str
    embedding_dim: int
    chunk_count: int
    uploaded_by_user_id: uuid.UUID
    # PER-106 #4: surface the workspace so the UI can filter and badge
    # cross-workspace docs distinctly. Legacy rows uploaded before the
    # column was wired stay nullable.
    workspace_id: uuid.UUID | None = None
    uploaded_at: datetime


class KnowledgeDocumentDetail(KnowledgeDocumentSummary):
    """Detail view: includes the full original text."""

    content: str


class KnowledgeDocumentRename(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=300)


class KnowledgeDocumentCreate(BaseModel):
    """JSON-only upload (paste text or markdown into the form)."""

    title: str = Field(min_length=1, max_length=300)
    source_type: str = Field(default="text", pattern="^(text|markdown)$")
    content: str = Field(min_length=1)
    source_filename: str | None = Field(default=None, max_length=300)
    # PER-106 #4: every new document must be pinned to a workspace.
    # Without it the document leaks across tenants when the worker
    # falls back to a corpus-wide search.
    workspace_id: uuid.UUID


class KnowledgeQuery(BaseModel):
    """Search the knowledge base by similarity to a free-form query."""

    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=20)
    # PER-35: when non-empty, restrict the search to chunks belonging
    # to these documents only. Lets a scenario sweep its own spec
    # instead of the whole workspace corpus, killing the "wrong-doc
    # shouts ‘matched’" failure mode.
    document_ids: list[uuid.UUID] | None = Field(default=None)
    # PER-106 #4: optional broader scope when ``document_ids`` is not
    # provided. The admin UI passes the currently-selected workspace
    # so the "Test RAG" panel only searches that workspace's corpus.
    workspace_id: uuid.UUID | None = Field(default=None)


class KnowledgeMatch(BaseModel):
    """One returned chunk + its parent document title + similarity score."""

    document_id: uuid.UUID
    document_title: str
    chunk_id: uuid.UUID
    chunk_idx: int
    text: str
    # Cosine distance from pgvector — lower is more similar (0 == identical).
    distance: float


class KnowledgeQueryResponse(BaseModel):
    embedding_model: str
    answer: str | None = None  # LLM-generated answer based on retrieved chunks
    # Exact text fragments from the source chunks that back up the answer.
    # The UI highlights these in yellow inside the source chunks. Empty list
    # means the LLM didn't return citations (e.g. reranker-only mode or the
    # model ignored the instruction).
    citations: list[str] = []
    matches: list[KnowledgeMatch]

"""/api/admin/knowledge — RAG document management.

Admin-only endpoints for uploading reference documents that the agent
can query during exploration runs. Documents are split into ~500-token
chunks, each chunk is embedded via the LLM embedding endpoint, and
embeddings are stored in pgvector. The previous "hash fallback" path
was removed when it became clear silently-meaningless embeddings
corrupted the index — embedding failures now raise.

The admin query endpoint is paired with a worker-token-protected
variant under /api/internal/runs/knowledge-query that ScenarioRunner
uses at run-time to verify expected_result against linked specs.
"""

from __future__ import annotations

import logging
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import require_permission, require_workspace_membership
from app.db import get_async_session
from app.models.knowledge import EMBEDDING_DIM, KnowledgeChunk, KnowledgeDocument
from app.models.user import User
from app.schemas.knowledge import (
    KnowledgeDocumentCreate,
    KnowledgeDocumentRename,
    KnowledgeDocumentDetail,
    KnowledgeDocumentSummary,
    KnowledgeMatch,
    KnowledgeQuery,
    KnowledgeQueryResponse,
)
from app.services.embedding import EmbeddingClient, split_into_chunks

router = APIRouter(prefix="/api/admin/knowledge", tags=["knowledge"])


# ----------------------------------------------------------------- list ----


@router.get("/documents", response_model=list[KnowledgeDocumentSummary])
async def list_documents(
    user: Annotated[User, Depends(require_permission("knowledge.view"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: UUID | None = None,
) -> list[KnowledgeDocument]:
    # PER-106 #4: scope to the requested workspace + verify membership.
    await require_workspace_membership(session, user, workspace_id)
    q = select(KnowledgeDocument)
    if workspace_id is not None:
        q = q.where(KnowledgeDocument.workspace_id == workspace_id)
    else:
        from app.services.access_scope import visible_workspace_ids, workspace_filter
        allowed = await visible_workspace_ids(session, user)
        scope = workspace_filter(
            KnowledgeDocument.workspace_id,
            KnowledgeDocument.uploaded_by_user_id,
            user.id,
            allowed,
        )
        if scope is not None:
            q = q.where(scope)
    q = q.order_by(KnowledgeDocument.uploaded_at.desc())
    result = await session.execute(q)
    return list(result.scalars().all())


# --------------------------------------------------------------- create ----


@router.post(
    "/documents",
    response_model=KnowledgeDocumentSummary,
    status_code=status.HTTP_201_CREATED,
)
async def create_document(
    payload: KnowledgeDocumentCreate,
    user: Annotated[User, Depends(require_permission("knowledge.create"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> KnowledgeDocument:
    # PER-106 #4: refuse uploads to a workspace the caller doesn't
    # belong to (admins pass the membership check trivially).
    await require_workspace_membership(session, user, payload.workspace_id)

    # 1. Chunk the text
    chunks = split_into_chunks(payload.content)
    if not chunks:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Содержимое документа пусто после разбиения на фрагменты",
        )

    # 2. Embed the chunks (retries on failure, raises on total failure)
    embedder = EmbeddingClient()
    try:
        embedding_result = await embedder.embed(chunks)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        )

    if len(embedding_result.vectors) != len(chunks):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                f"Сервис эмбеддингов вернул {len(embedding_result.vectors)} "
                f"векторов вместо ожидаемых {len(chunks)}"
            ),
        )

    # 3. Insert document + chunks in one transaction
    document = KnowledgeDocument(
        title=payload.title,
        source_filename=payload.source_filename,
        source_type=payload.source_type,
        content=payload.content,
        embedding_model=embedding_result.model_name,
        embedding_dim=embedding_result.dim,
        chunk_count=len(chunks),
        uploaded_by_user_id=user.id,
        workspace_id=payload.workspace_id,
    )
    session.add(document)
    await session.flush()  # populate document.id

    for idx, (text, vec) in enumerate(zip(chunks, embedding_result.vectors)):
        session.add(
            KnowledgeChunk(
                document_id=document.id,
                chunk_idx=idx,
                text=text,
                embedding=vec,
            )
        )

    await session.commit()
    await session.refresh(document)
    return document


# -------------------------------------------------------------- file upload ----


_KNOWN_SOURCE_EXTS: frozenset[str] = frozenset({
    "pdf", "docx", "doc", "xlsx", "xls", "pptx", "ppt",
    "odt", "ods", "odp", "md", "csv", "json", "yaml", "yml",
    "xml", "html", "htm", "rtf", "rst",
})


def _derive_source_type(filename: str) -> str:
    ext = filename.rsplit(".", 1)[-1].strip().lower() if "." in filename else ""
    if ext in ("txt", "text"):
        return "text"
    if ext == "markdown":
        return "md"
    if ext in _KNOWN_SOURCE_EXTS:
        return ext
    return "document"


@router.post(
    "/documents/upload",
    response_model=KnowledgeDocumentSummary,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document_file(
    file: UploadFile,
    user: Annotated[User, Depends(require_permission("knowledge.create"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    workspace_id: Annotated[UUID, Form()],
) -> KnowledgeDocument:
    """Upload a document file (PDF, DOCX, XLSX, PPTX, TXT, etc.).

    The server extracts text from the file, chunks it, embeds it, and
    stores it — same as the JSON endpoint but accepts any file format.

    PER-106 #4: ``workspace_id`` is required so the uploaded corpus is
    scoped from the start — there is no "global" knowledge tier.
    """
    if not file.filename:
        raise HTTPException(400, "Имя файла не указано")

    # PER-106 #4: same membership check as the JSON variant. Admins
    # pass trivially via the superuser short-circuit.
    await require_workspace_membership(session, user, workspace_id)

    content_bytes = await file.read()
    if len(content_bytes) > 50_000_000:  # 50 MB
        raise HTTPException(413, "Файл слишком большой (макс. 50 МБ)")

    # Extract text from file
    from app.services.document_parser import extract_text

    try:
        text = extract_text(content_bytes, file.filename)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    if not text.strip():
        raise HTTPException(400, "Файл не содержит текста")

    title = file.filename.rsplit(".", 1)[0] if "." in file.filename else file.filename

    # Chunk + embed (same as JSON endpoint)
    chunks = split_into_chunks(text)
    if not chunks:
        raise HTTPException(400, "Не удалось разбить текст на фрагменты")

    embedder = EmbeddingClient()
    try:
        embedding_result = await embedder.embed(chunks)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        )

    if len(embedding_result.vectors) != len(chunks):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Сервис эмбеддингов вернул некорректное количество векторов",
        )

    document = KnowledgeDocument(
        title=title,
        source_filename=file.filename,
        source_type=_derive_source_type(file.filename),
        content=text,
        embedding_model=embedding_result.model_name,
        embedding_dim=embedding_result.dim,
        chunk_count=len(chunks),
        uploaded_by_user_id=user.id,
        workspace_id=workspace_id,
    )
    session.add(document)
    await session.flush()

    for idx, (chunk_text, vec) in enumerate(zip(chunks, embedding_result.vectors)):
        session.add(
            KnowledgeChunk(
                document_id=document.id,
                chunk_idx=idx,
                text=chunk_text,
                embedding=vec,
            )
        )

    await session.commit()
    await session.refresh(document)
    return document


# ----------------------------------------------------------------- read ----


@router.get(
    "/documents/{document_id}", response_model=KnowledgeDocumentDetail
)
async def get_document(
    document_id: UUID,
    user: Annotated[User, Depends(require_permission("knowledge.view"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> KnowledgeDocument:
    result = await session.execute(
        select(KnowledgeDocument).where(KnowledgeDocument.id == document_id)
    )
    document = result.scalar_one_or_none()
    if document is None:
        raise HTTPException(status_code=404, detail="Документ не найден")
    # PER-106 #4: enforce workspace membership for non-admin callers.
    # Legacy documents without ``workspace_id`` stay readable for admins
    # so they can backfill them.
    await require_workspace_membership(session, user, document.workspace_id)
    return document


@router.patch("/documents/{document_id}", response_model=KnowledgeDocumentSummary)
async def rename_document(
    document_id: UUID,
    payload: KnowledgeDocumentRename,
    user: Annotated[User, Depends(require_permission("knowledge.edit"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> KnowledgeDocument:
    document = await session.get(KnowledgeDocument, document_id)
    if document is None:
        raise HTTPException(404, "Document not found")
    await require_workspace_membership(session, user, document.workspace_id)
    document.title = payload.title
    await session.commit()
    await session.refresh(document)
    return document


@router.get("/documents/{document_id}/chunks/{position}")
async def read_chunk(
    document_id: UUID,
    position: int,
    user: Annotated[User, Depends(require_permission("knowledge.view"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict[str, str]:
    document = await session.get(KnowledgeDocument, document_id)
    if document is None:
        raise HTTPException(404, "Document not found")
    await require_workspace_membership(session, user, document.workspace_id)
    if position < 1 or position > document.chunk_count:
        raise HTTPException(404, "Chunk not found")
    text = await session.scalar(
        select(KnowledgeChunk.text)
        .where(KnowledgeChunk.document_id == document_id)
        .order_by(KnowledgeChunk.chunk_idx)
        .offset(position - 1).limit(1)
    )
    if text is None:
        raise HTTPException(404, "Chunk not found")
    return {"text": text}


# --------------------------------------------------------------- delete ----


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: UUID,
    user: Annotated[User, Depends(require_permission("knowledge.delete"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> None:
    # PER-106 #4: load first so we can verify workspace membership,
    # then delete. The previous DELETE-by-id sidestepped any per-row
    # authorisation.
    doc = (
        await session.execute(
            select(KnowledgeDocument).where(KnowledgeDocument.id == document_id)
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=404, detail="Документ не найден")
    await require_workspace_membership(session, user, doc.workspace_id)
    await session.delete(doc)
    await session.commit()


@router.post(
    "/documents/{document_id}/reembed",
    response_model=KnowledgeDocumentSummary,
)
async def reembed_document(
    document_id: UUID,
    user: Annotated[User, Depends(require_permission("knowledge.reembed"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> KnowledgeDocument:
    """Re-embed all chunks of a document with the current embedding model.

    Used to rescue documents stuck on `fake-hash-*` (uploaded while the
    real embedding server was down). Re-runs chunking + embedding on the
    original `content` and replaces the existing chunks atomically.
    """
    document = (
        await session.execute(
            select(KnowledgeDocument).where(KnowledgeDocument.id == document_id)
        )
    ).scalar_one_or_none()
    if document is None:
        raise HTTPException(status_code=404, detail="Документ не найден")
    # PER-106 #4: same workspace membership check as the read/delete
    # endpoints — re-embedding rewrites every chunk, mutating the doc.
    await require_workspace_membership(session, user, document.workspace_id)

    chunks = split_into_chunks(document.content)
    if not chunks:
        raise HTTPException(400, "Документ пуст после повторного разбиения на фрагменты")

    embedder = EmbeddingClient()
    try:
        embedding_result = await embedder.embed(chunks)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    # Replace chunks atomically: delete old, insert new, update parent metadata.
    await session.execute(
        delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
    )
    for idx, (text, vec) in enumerate(zip(chunks, embedding_result.vectors)):
        session.add(
            KnowledgeChunk(
                document_id=document.id,
                chunk_idx=idx,
                text=text,
                embedding=vec,
            )
        )
    document.embedding_model = embedding_result.model_name
    document.embedding_dim = embedding_result.dim
    document.chunk_count = len(chunks)
    await session.commit()
    await session.refresh(document)
    return document


# --------------------------------------------------------- LLM answer ----

_logger = logging.getLogger(__name__)


def _clean_model_output(text: str) -> str:
    """Strip thinking tags and chat template artifacts."""
    if not text:
        return text
    import re
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = re.sub(r"<\|im_end\|>|<\|im_start\|>|<turn\|>|</s>", "", text)
    return text.strip()


async def _generate_answer(
    question: str, matches: list[KnowledgeMatch],
) -> tuple[str | None, list[str]]:
    """Send retrieved chunks to the LLM and get a concise answer with citations.

    Returns (answer, citations). `citations` is a list of exact phrases from the
    source chunks that the answer is grounded in — the UI highlights these.
    Returns ([], []) if the model couldn't produce an answer.
    """
    if not matches:
        return None, []

    from app.config import settings

    context = "\n\n---\n\n".join(
        f"[{m.document_title}, фрагмент {m.chunk_idx}]\n{m.text}"
        for m in matches[:5]
    )

    prompt = (
        "Ты — ассистент, отвечающий на вопросы по документации. "
        "Используй ТОЛЬКО приведённый контекст.\n\n"
        "Верни ОДИН JSON-объект с двумя полями:\n"
        "  - \"answer\": краткий ответ 1-3 предложения на русском\n"
        "  - \"citations\": массив точных цитат из контекста (слово-в-слово, "
        "не перефразируй), на которых основан ответ. 1-3 цитаты по 5-20 слов.\n\n"
        "Если ответа нет в контексте: "
        "{\"answer\": \"В документации нет информации по этому вопросу\", \"citations\": []}\n\n"
        f"### Контекст:\n{context}\n\n"
        f"### Вопрос: {question}\n\n"
        "### JSON:"
    )

    # Prefer the dedicated RAG LLM (Qwen3-8B Instruct).
    llm_url = (settings.rag_llm_base_url or settings.llm_base_url).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{llm_url}/v1/chat/completions",
                json={
                    "model": "default",
                    "messages": [
                        {"role": "system", "content": "Ты отвечаешь только валидным JSON. Не думай вслух."},
                        {"role": "user", "content": prompt},
                    ],
                    "max_tokens": 1024,
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            msg = data["choices"][0]["message"]
            raw = _clean_model_output(msg.get("content") or "")

            if not raw and msg.get("reasoning_content"):
                return "Модель обрабатывает запрос, попробуйте ещё раз.", []

            # Parse JSON response
            import json, re
            answer: str | None = None
            citations: list[str] = []
            try:
                parsed = json.loads(raw)
                answer = (parsed.get("answer") or "").strip() or None
                cites = parsed.get("citations") or []
                if isinstance(cites, list):
                    citations = [str(c).strip() for c in cites if str(c).strip()]
            except (json.JSONDecodeError, TypeError):
                # JSON parse failed — try to extract answer string as fallback
                match = re.search(r'"answer"\s*:\s*"([^"]+)"', raw)
                if match:
                    answer = match.group(1).strip()
                else:
                    answer = raw if raw else None

            return answer, citations
    except Exception:
        _logger.exception("Failed to generate RAG answer via LLM")
        return None, []


# ---------------------------------------------------------------- query ----


@router.post("/query", response_model=KnowledgeQueryResponse)
async def query_knowledge_base(
    payload: KnowledgeQuery,
    user: Annotated[User, Depends(require_permission("knowledge.view"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> KnowledgeQueryResponse:
    """Top-K similar chunks across all documents.

    Uses pgvector's `<=>` cosine distance operator. The HNSW index
    created in the migration makes this an ANN lookup; without it, this
    would still work but degrade to a sequential scan.

    PER-106 #4: when ``workspace_id`` is set, scope the search to that
    workspace's corpus. Mirrors the runtime worker query: an admin
    testing RAG from inside a workspace context should see exactly
    what the worker would see for runs in that workspace.
    """
    # PER-106 #4: validate membership when a workspace filter is given
    # (admins pass the check trivially via the superuser short-circuit).
    await require_workspace_membership(session, user, payload.workspace_id)
    embedder = EmbeddingClient()
    try:
        result = await embedder.embed([payload.query])
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        )
    query_vec = result.vectors[0]

    # Stage 1: vector search. Over-fetch 3× the requested top_k so the reranker
    # has enough candidates to pick from. If reranking is disabled we just take
    # the first top_k in cosine order.
    from app.services.reranker import RerankerClient
    reranker = RerankerClient()
    retrieval_k = payload.top_k * 3 if reranker.enabled else payload.top_k

    distance = KnowledgeChunk.embedding.cosine_distance(query_vec).label("distance")
    stmt = (
        select(
            KnowledgeChunk.id,
            KnowledgeChunk.document_id,
            KnowledgeChunk.chunk_idx,
            KnowledgeChunk.text,
            KnowledgeDocument.title,
            distance,
        )
        .join(KnowledgeDocument, KnowledgeChunk.document_id == KnowledgeDocument.id)
    )
    # PER-35: scope the vector search to a doc allow-list when given.
    if payload.document_ids:
        stmt = stmt.where(KnowledgeChunk.document_id.in_(payload.document_ids))
    # PER-106 #4: additionally narrow by workspace when supplied. The
    # filters compose — passing both ``document_ids`` and ``workspace_id``
    # is allowed and acts as a safety net (only docs in the requested
    # workspace from the allow-list).
    if payload.workspace_id is not None:
        stmt = stmt.where(KnowledgeDocument.workspace_id == payload.workspace_id)
    else:
        from app.services.access_scope import visible_workspace_ids, workspace_filter
        allowed = await visible_workspace_ids(session, user)
        scope = workspace_filter(
            KnowledgeDocument.workspace_id,
            KnowledgeDocument.uploaded_by_user_id,
            user.id,
            allowed,
        )
        if scope is not None:
            stmt = stmt.where(scope)
    if payload.document_ids:
        visible_docs = await session.execute(
            select(KnowledgeDocument.id, KnowledgeDocument.workspace_id, KnowledgeDocument.uploaded_by_user_id).where(
                KnowledgeDocument.id.in_(payload.document_ids)
            )
        )
        from app.services.access_scope import row_visible, visible_workspace_ids
        allowed_docs = await visible_workspace_ids(session, user)
        rows = visible_docs.all()
        found = set()
        for doc_id, doc_ws, owner_id in rows:
            found.add(doc_id)
            if not row_visible(
                workspace_id=doc_ws,
                owner_id=owner_id,
                user_id=user.id,
                allowed=allowed_docs,
            ):
                raise HTTPException(status_code=403, detail="Нет доступа к документу базы знаний")
            if payload.workspace_id is not None and doc_ws != payload.workspace_id:
                raise HTTPException(status_code=403, detail="Нет доступа к документу базы знаний")
        if found != set(payload.document_ids):
            raise HTTPException(status_code=404, detail="Документ не найден")
    stmt = stmt.order_by(distance).limit(retrieval_k)
    rows = (await session.execute(stmt)).all()

    candidates = [
        KnowledgeMatch(
            chunk_id=row.id,
            document_id=row.document_id,
            chunk_idx=row.chunk_idx,
            text=row.text,
            document_title=row.title,
            distance=float(row.distance),
        )
        for row in rows
    ]

    # Stage 2: rerank the candidates. Returns None if reranker is down —
    # in that case we keep the vector-search order.
    rerank_results = await reranker.rerank(
        payload.query,
        [c.text for c in candidates],
        top_n=payload.top_k,
    )
    if rerank_results is not None:
        # Reorder by reranker score; preserve distance for UI display
        matches = [candidates[r.index] for r in rerank_results]
        print(f"[RAG] reranked {len(candidates)} → top {len(matches)}", flush=True)
    else:
        matches = candidates[: payload.top_k]

    # Generate LLM answer from retrieved context, with citations for highlighting
    print(f"[RAG] query='{payload.query}', matches={len(matches)}", flush=True)
    answer, citations = await _generate_answer(payload.query, matches)
    print(f"[RAG] answer={repr(answer)[:150]} citations={len(citations)}", flush=True)

    return KnowledgeQueryResponse(
        embedding_model=result.model_name,
        answer=answer,
        citations=citations,
        matches=matches,
    )

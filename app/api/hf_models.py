"""HuggingFace model browser — admin-only endpoints.

Three HTTP endpoints (search, list files, start download) plus the
WebSocket endpoint in ``app/api/download_ws.py``. All require the
admin role; testers and viewers never interact with this router.

The actual downloading happens in ``app/services/hf_downloader.py``;
this router is the thin HTTP layer over it.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from huggingface_hub import HfApi
from huggingface_hub.utils import HfHubHTTPError, RepositoryNotFoundError

from app.auth.users import require_permission
from app.models.user import User
from app.schemas.hf_models import (
    HfActiveDownload,
    HfDownloadRequest,
    HfDownloadStarted,
    HfFile,
    HfRepoSummary,
)
from app.services.hf_downloader import snapshot_active_downloads, spawn_download

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/models/hf", tags=["admin-hf"])


@router.get("/search", response_model=list[HfRepoSummary])
async def search_hf(
    _user: Annotated[User, Depends(require_permission("models.view"))],
    q: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(default=20, ge=1, le=100),
) -> list[HfRepoSummary]:
    """Full-text search over HF repo names, pre-filtered to GGUF repos.

    The ``filter="gguf"`` tag restricts results to repos that HF has
    indexed as containing GGUF files, which hides the original
    safetensors/pytorch checkpoints that llama.cpp can't load.
    """
    api = HfApi()
    try:
        models = list(api.list_models(
            search=q, filter="gguf", limit=limit, sort="downloads",
        ))
    except HfHubHTTPError as exc:
        logger.warning("HF search failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Не удалось выполнить поиск на HuggingFace",
        ) from exc

    out: list[HfRepoSummary] = []
    for m in models:
        out.append(
            HfRepoSummary(
                repo_id=m.modelId,
                downloads=getattr(m, "downloads", None),
                likes=getattr(m, "likes", None),
                last_modified=getattr(m, "last_modified", None),
                library_name=getattr(m, "library_name", None),
                tags=list(getattr(m, "tags", []) or []),
            )
        )
    return out


@router.get("/repo/{owner}/{name}/files", response_model=list[HfFile])
async def list_repo_files_endpoint(
    owner: str,
    name: str,
    _user: Annotated[User, Depends(require_permission("models.view"))],
) -> list[HfFile]:
    """Return all ``.gguf`` files in a repo with sizes.

    Uses ``repo_info(files_metadata=True)`` so we get sizes in one call.
    Non-GGUF entries (README.md, .gitattributes, etc.) are filtered
    out server-side to keep the UI focused.
    """
    repo_id = f"{owner}/{name}"
    api = HfApi()
    try:
        info = api.repo_info(repo_id, files_metadata=True)
    except RepositoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Репозиторий HuggingFace не найден: {repo_id}",
        ) from exc
    except HfHubHTTPError as exc:
        logger.warning("HF repo_info failed for %s: %s", repo_id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Ошибка обращения к API HuggingFace",
        ) from exc

    files: list[HfFile] = []
    for sibling in info.siblings or []:
        if sibling.rfilename.lower().endswith(".gguf"):
            files.append(
                HfFile(
                    filename=sibling.rfilename,
                    size_bytes=getattr(sibling, "size", None),
                )
            )
    # Smaller files first — the admin usually wants the common Q4_K_M
    # quant which is near the middle of the size distribution.
    files.sort(key=lambda f: (f.size_bytes or 0, f.filename))
    return files


@router.post(
    "/download",
    response_model=HfDownloadStarted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_download(
    payload: HfDownloadRequest,
    user: Annotated[User, Depends(require_permission("models.create"))],
) -> HfDownloadStarted:
    """Kick off a background download task and return its ID.

    The admin's browser then opens a WebSocket to
    ``/ws/admin/downloads/{download_id}`` to stream progress. Nothing
    is inserted into ``llm_models`` at this stage — that happens in
    ``hf_downloader.download_and_register`` once the bytes actually
    land on disk.
    """
    # PER-140: defence in depth — the BrowseHfModal table now hides
    # the «Use this» action for mmproj-* files, but the API has to
    # reject the same payload too. A scripted client or a stale
    # browser cache could still POST {filename: "mmproj-F16.gguf"};
    # we'd then create a broken llm_models row with name=mmproj and
    # gguf_path pointing at the projector — no usable chat model.
    # The mmproj filename is treated as a vision projector only when
    # supplied via mmproj_filename — never as the main file.
    if "mmproj" in payload.filename.lower():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Файлы mmproj-* являются проекторами зрения, а не самостоятельными "
                "моделями. Выберите основной файл .gguf и укажите mmproj отдельно."
            ),
        )
    download_id = spawn_download(payload, user)
    return HfDownloadStarted(download_id=str(download_id))


@router.get("/downloads/active", response_model=list[HfActiveDownload])
async def list_active_downloads(
    _user: Annotated[User, Depends(require_permission("models.view"))],
) -> list[HfActiveDownload]:
    """PER-141: list every download the backend is currently tracking
    plus recently completed ones (within the 10-minute grace window).

    Lets BrowseHfModal re-attach to a download whose modal was closed
    mid-flight. Without this the admin's only recovery option was a
    second download of the same 22-GB GGUF or asking a developer to
    grep ``.cache/huggingface/download``.

    Returns the snapshot in start-order (oldest first). The frontend
    sorts/filters as it likes — typically «running» first, then
    «done» / «error» tail.
    """
    out: list[HfActiveDownload] = []
    for state in snapshot_active_downloads():
        out.append(
            HfActiveDownload(
                download_id=str(state.download_id),
                repo_id=state.repo_id,
                filename=state.filename,
                mmproj_filename=state.mmproj_filename,
                started_at=state.started_at,
                current_file=state.current_file,
                downloaded=state.downloaded,
                total=state.total,
                status=state.status,
                error=state.error,
            )
        )
    out.sort(key=lambda d: d.started_at)
    return out

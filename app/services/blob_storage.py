"""Optional Vercel Blob REST upload & serverless upload metadata helpers."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path

import httpx

from app.config import settings
from app.redis_bus import get_redis

logger = logging.getLogger(__name__)

VERCEL_BLOB_API_BASE = "https://blob.vercel-storage.com"
UPLOAD_META_REDIS_TTL_SEC = 86400  # 24 hours


def is_blob_enabled() -> bool:
    return bool((settings.blob_read_write_token or "").strip())


async def upload_bytes_to_blob(
    pathname: str,
    data: bytes,
    content_type: str = "application/octet-stream",
) -> str | None:
    """Upload in-memory bytes (e.g. PNG screenshot) to Vercel Blob REST API.

    Returns the public/download URL string when ``BLOB_READ_WRITE_TOKEN`` is
    set and the upload succeeds, or ``None`` otherwise.
    """
    token = (settings.blob_read_write_token or "").strip()
    if not token or not data:
        return None
    clean_path = pathname.lstrip("/")
    url = f"{VERCEL_BLOB_API_BASE}/{clean_path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "x-api-version": "7",
        "x-content-type": content_type,
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.put(url, content=data, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
            blob_url = payload.get("url") or payload.get("downloadUrl")
            if isinstance(blob_url, str) and blob_url.startswith("http"):
                return blob_url
    except Exception as exc:
        logger.warning("Vercel Blob byte upload failed for %s: %s", clean_path, exc)
    return None


async def upload_file_to_blob(
    pathname: str,
    file_path: Path,
    content_type: str = "application/octet-stream",
) -> str | None:
    """Stream a file from disk (e.g. .zip/.ipa/.apk archive) to Vercel Blob."""
    token = (settings.blob_read_write_token or "").strip()
    if not token or not file_path.is_file():
        return None
    clean_path = pathname.lstrip("/")
    url = f"{VERCEL_BLOB_API_BASE}/{clean_path}"
    file_size = file_path.stat().st_size
    headers = {
        "Authorization": f"Bearer {token}",
        "x-api-version": "7",
        "x-content-type": content_type,
        "Content-Length": str(file_size),
    }

    async def _file_chunks() -> AsyncIterator[bytes]:
        chunk_size = 2 * 1024 * 1024
        with open(file_path, "rb") as fh:
            while True:
                chunk = await asyncio.to_thread(fh.read, chunk_size)
                if not chunk:
                    break
                yield chunk

    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            resp = await client.put(url, content=_file_chunks(), headers=headers)
            resp.raise_for_status()
            payload = resp.json()
            blob_url = payload.get("url") or payload.get("downloadUrl")
            if isinstance(blob_url, str) and blob_url.startswith("http"):
                return blob_url
    except Exception as exc:
        logger.warning("Vercel Blob file upload failed for %s: %s", clean_path, exc)
    return None


async def cache_upload_meta(upload_id: str, meta: dict) -> None:
    """Best-effort Redis cache of upload meta.json for multi-instance serverless."""
    try:
        redis = get_redis()
        await redis.setex(
            f"upload:meta:{upload_id}",
            UPLOAD_META_REDIS_TTL_SEC,
            json.dumps(meta),
        )
    except Exception:
        pass


async def load_upload_meta(upload_id: str) -> dict | None:
    """Load upload meta.json from local disk first, falling back to Redis."""
    meta_path = Path(settings.app_uploads_dir) / upload_id / "meta.json"
    if meta_path.is_file():
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    try:
        redis = get_redis()
        raw = await redis.get(f"upload:meta:{upload_id}")
        if raw:
            return json.loads(raw)
    except Exception:
        pass
    return None

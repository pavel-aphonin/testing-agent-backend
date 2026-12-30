"""Keep run screenshots inside the run directory or an approved blob host."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID

_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,180}$")
_BLOB_HOST_SUFFIX = ".blob.vercel-storage.com"


def safe_screenshot_filename(name: str) -> str | None:
    if not name or name != Path(name).name:
        return None
    if not _SAFE_NAME.fullmatch(name):
        return None
    if name in {".", ".."}:
        return None
    return name


def screenshot_relpath(run_id: UUID, filename: str) -> str | None:
    safe = safe_screenshot_filename(filename)
    if safe is None:
        return None
    return f"screenshots/{run_id}/{safe}"


def blob_url_allowed(url: str) -> bool:
    """Allow HTTPS redirects only to a Vercel Blob store subdomain.

    Public object URLs use a store host such as
    ``<store>.public.blob.vercel-storage.com`` or
    ``<store>.blob.vercel-storage.com``. The apex
    ``blob.vercel-storage.com`` is the upload API, not a screenshot URL,
    so it is not accepted.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return host.endswith(_BLOB_HOST_SUFFIX) and host != _BLOB_HOST_SUFFIX.lstrip(".")


def resolve_screenshot_file(uploads_dir: str, run_id: UUID, stored: str) -> Path | None:
    """Return a file path only when ``stored`` stays inside this run's folder."""
    if not stored or stored.startswith(("http://", "https://")):
        return None
    root = (Path(uploads_dir) / "screenshots" / str(run_id)).resolve()
    candidate = (Path(uploads_dir) / stored).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def accept_worker_screenshot_path(run_id: UUID, stored: str | None) -> str | None:
    """Accept a worker-supplied path only when it already belongs to this run."""
    if not stored:
        return None
    if stored.startswith(("http://", "https://")):
        return stored if blob_url_allowed(stored) else None
    prefix = f"screenshots/{run_id}/"
    if not stored.startswith(prefix):
        return None
    filename = stored[len(prefix) :]
    if safe_screenshot_filename(filename) != filename:
        return None
    return stored

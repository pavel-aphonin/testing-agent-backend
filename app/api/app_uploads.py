"""App file upload endpoint.

Accepts .app.zip (iOS simulator build), .ipa (iOS archive), or .apk
(Android) files. Extracts the bundle/package identifier from the
binary metadata and stores the extracted app in a shared volume that
the host worker can read directly.

The upload flow is separate from run creation: the user uploads first,
gets an ``upload_id`` + ``bundle_id`` back, then creates a run that
references the upload_id. This lets the frontend show immediate feedback
("valid iOS app, bundle com.example.Foo") before the user clicks Start.
"""

from __future__ import annotations

import asyncio
import json
import logging
import plistlib
import shutil
import zipfile
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status

from app.auth.users import current_active_user, require_permission
from app.config import settings
from app.models.user import User
from app.schemas.app_upload import AppUploadResponse
from app.services.blob_storage import (
    cache_upload_meta,
    is_blob_enabled,
    upload_file_to_blob,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

ALLOWED_EXTENSIONS = {".zip", ".ipa", ".apk"}


def _find_app_bundle(extract_dir: Path) -> Path | None:
    """Walk an extracted archive looking for a .app directory with Info.plist."""
    for p in extract_dir.rglob("*.app"):
        if p.is_dir() and (p / "Info.plist").exists():
            return p
    return None


def _read_ios_bundle_info(app_dir: Path) -> tuple[str, str]:
    """Extract (bundle_id, app_name) from a .app/Info.plist."""
    plist_path = app_dir / "Info.plist"
    with open(plist_path, "rb") as f:
        info = plistlib.load(f)
    bundle_id = info.get("CFBundleIdentifier", "")
    app_name = (
        info.get("CFBundleDisplayName")
        or info.get("CFBundleName")
        or app_dir.stem
    )
    if not bundle_id:
        raise ValueError("В Info.plist не найден идентификатор CFBundleIdentifier")
    return bundle_id, app_name


def _extract_zip(raw_path: Path, extract_dir: Path) -> None:
    """Pure-sync zip extraction — wrapped in asyncio.to_thread by the
    handler so it doesn't block the event loop on big builds (PER-47).

    Preserves Unix executable bits (0755 on Mach-O app/framework binaries)
    and symbolic links inside .framework bundles, while skipping __MACOSX
    resource-fork entries so codesign verification succeeds on iOS Simulator.
    """
    import os
    import stat

    if not zipfile.is_zipfile(raw_path):
        raise ValueError("Файл не является корректным ZIP-архивом")
    extract_root = extract_dir.resolve()
    extract_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(raw_path, "r") as zf:
        for zi in zf.infolist():
            name = zi.filename
            if name.startswith("__MACOSX/") or name == "__MACOSX":
                continue
            target = (extract_root / name).resolve()
            try:
                target.relative_to(extract_root)
            except ValueError:
                continue
            unix_mode = (zi.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(unix_mode):
                target.parent.mkdir(parents=True, exist_ok=True)
                link_dest = zf.read(zi).decode("utf-8")
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.symlink(link_dest, target)
            elif zi.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(zi, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                if unix_mode & 0o777:
                    os.chmod(target, unix_mode & 0o7777)


def _read_android_package(apk_path: Path) -> tuple[str, str]:
    """Extract (package, app_name) from an APK's AndroidManifest.xml.

    We try ``aapt2 dump badging`` first (fast, reliable). If aapt2 is
    not available (e.g. backend running in Docker), we fall back to
    reading the binary manifest via a simplified parser.

    Synchronous — the upload handler dispatches it via
    ``asyncio.to_thread`` (PER-47) so subprocess + zip parsing don't
    freeze the event loop.
    """
    import subprocess

    # Try aapt2 / aapt (may be available if Android SDK is mounted)
    for tool in ("aapt2", "aapt"):
        try:
            result = subprocess.run(
                [tool, "dump", "badging", str(apk_path)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                package = ""
                label = ""
                for line in result.stdout.splitlines():
                    if line.startswith("package:"):
                        for part in line.split():
                            if part.startswith("name='"):
                                package = part.split("'")[1]
                    if "application-label:" in line:
                        label = line.split("'")[1] if "'" in line else ""
                if package:
                    return package, label or package
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue

    # Fallback: read package from binary AndroidManifest.xml inside the APK
    # (supports both UTF-8 and UTF-16LE AXML string pools when aapt2 is absent).
    import re

    _NOISE_PKGS = {
        "android.intent.action",
        "android.intent.category",
        "android.permission",
        "androidx.core.app",
        "com.google.android",
    }
    with zipfile.ZipFile(apk_path, "r") as zf:
        if "AndroidManifest.xml" in zf.namelist():
            raw = zf.read("AndroidManifest.xml")
            candidates: list[str] = []
            for enc in ("utf-16le", "utf-8", "latin-1"):
                text = raw.decode(enc, errors="ignore")
                for m in re.findall(r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z][a-zA-Z0-9_]*){1,6}", text):
                    low = m.lower()
                    if (
                        len(m) > 5
                        and not low.startswith("android.")
                        and not low.startswith("androidx.")
                        and not low.endswith((".xml", ".png", ".jpg", ".webp", ".dex", ".so"))
                        and not any(low.startswith(np) for np in _NOISE_PKGS)
                        and any(c.islower() for c in m)
                    ):
                        candidates.append(m)
                if candidates:
                    return candidates[0], candidates[0].rsplit(".", 1)[-1].title()

    raise ValueError(
        "Не удалось извлечь имя пакета из APK. "
        "Убедитесь, что файл APK содержит корректный AndroidManifest.xml."
    )


@router.get(
    "/recent",
    response_model=list[AppUploadResponse],
    dependencies=[Depends(require_permission("runs.create"))],
)
async def list_recent_uploads(
    _user: Annotated[User, Depends(current_active_user)],
) -> list[AppUploadResponse]:
    """Return deduplicated recently uploaded builds (newest per bundle_id first)
    so operators can launch large SuperApp builds in 1 click without re-uploading."""
    uploads_root = Path(settings.app_uploads_dir).resolve()
    if not uploads_root.exists():
        return []

    def _scan() -> list[tuple[float, AppUploadResponse]]:
        found: list[tuple[float, AppUploadResponse]] = []
        for meta_file in uploads_root.glob("*/meta.json"):
            try:
                data = json.loads(meta_file.read_text())
                rel = data.get("app_relative_path") or ""
                has_local = bool(rel and (uploads_root / rel).exists())
                has_blob = bool(data.get("blob_url"))
                if not has_local and not has_blob:
                    continue
                mtime = meta_file.stat().st_mtime
                found.append((
                    mtime,
                    AppUploadResponse(
                        upload_id=str(data["upload_id"]),
                        bundle_id=str(data["bundle_id"]),
                        app_name=str(data.get("app_name") or data["bundle_id"]),
                        platform=str(data.get("platform") or "ios"),
                    ),
                ))
            except Exception:
                continue
        found.sort(key=lambda x: x[0], reverse=True)
        seen_bundles: set[tuple[str, str]] = set()
        unique: list[tuple[float, AppUploadResponse]] = []
        for mt, item in found:
            key = (item.platform, item.bundle_id)
            if key in seen_bundles:
                continue
            seen_bundles.add(key)
            unique.append((mt, item))
        return unique[:20]

    items = await asyncio.to_thread(_scan)
    return [it for _, it in items]


@router.post(
    "/app",
    response_model=AppUploadResponse,
    status_code=status.HTTP_201_CREATED,
    # PER-106 #10: uploading a build is the first step of starting a
    # run; require runs.create directly instead of the legacy tester
    # bundle. Anyone who can start a run can upload its build.
    dependencies=[Depends(require_permission("runs.create"))],
)
async def upload_app(
    file: UploadFile,
    _user: Annotated[User, Depends(current_active_user)],
) -> AppUploadResponse:
    """Upload an app build file (.app.zip, .ipa, .apk).

    Returns the extracted bundle/package identifier so the frontend can
    show it immediately. The upload_id is used later in RunCreateV2 to
    reference this file.
    """
    if not file.filename:
        raise HTTPException(400, "Имя файла не указано")

    # PER-106 #6: the client-supplied multipart filename was used
    # directly as ``upload_dir / file.filename``. A crafted name like
    # ``../../escape.apk`` writes outside the upload directory; later
    # ``app_relative_path`` carries the same string into the worker
    # which joins it with ``uploads_base`` and installs from it.
    # Mitigation:
    #   1. Reduce to a basename (drops any path separators).
    #   2. Reject control characters / non-ASCII path operators.
    #   3. Verify the resolved path still lives under upload_dir
    #      after pathlib resolves any remaining "." / ".." tokens.
    safe_name = Path(file.filename).name  # strips directory components
    if not safe_name or safe_name in (".", ".."):
        raise HTTPException(400, "Недопустимое имя файла")
    if any(ord(c) < 32 for c in safe_name) or "/" in safe_name or "\\" in safe_name:
        raise HTTPException(400, "Недопустимое имя файла: управляющие символы или разделители пути")

    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            400,
            f"Неподдерживаемый формат файла «{ext}». Допустимые форматы: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    upload_id = str(uuid4())
    uploads_root = Path(settings.app_uploads_dir).resolve()
    upload_dir = uploads_root / upload_id
    upload_dir.mkdir(parents=True, exist_ok=True)

    raw_path = (upload_dir / safe_name).resolve()
    try:
        raw_path.relative_to(uploads_root)
    except ValueError:
        raise HTTPException(400, "Недопустимое имя файла: выход за пределы каталога загрузок")

    # Stream multipart upload directly to disk in 4 MB chunks so 500 MB+
    # SuperApp archives don't spike container memory.
    total_bytes = 0
    chunk_size = 4 * 1024 * 1024
    try:
        with open(raw_path, "wb") as out_fh:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > settings.app_max_upload_bytes:
                    out_fh.close()
                    await asyncio.to_thread(shutil.rmtree, upload_dir, ignore_errors=True)
                    max_mb = settings.app_max_upload_bytes // (1024 * 1024)
                    raise HTTPException(
                        413,
                        f"Файл слишком большой ({total_bytes // (1024 * 1024)} МБ). Максимум: {max_mb} МБ.",
                    )
                await asyncio.to_thread(out_fh.write, chunk)
    except HTTPException:
        raise
    except Exception as exc:
        await asyncio.to_thread(shutil.rmtree, upload_dir, ignore_errors=True)
        raise HTTPException(400, f"Не удалось прочитать загружаемый файл: {exc}") from exc

    try:
        if ext == ".apk":
            # Android: no extraction needed
            # PER-47: _read_android_package shells out to aapt2 + reads
            # the apk's binary XML — both blocking, push to thread pool.
            bundle_id, app_name = await asyncio.to_thread(
                _read_android_package, raw_path
            )
            preserved_archive = upload_dir / f"raw_archive{ext}"
            if preserved_archive.resolve() != raw_path.resolve():
                import os as _os

                try:
                    _os.link(raw_path, preserved_archive)
                except OSError:
                    await asyncio.to_thread(shutil.copy2, raw_path, preserved_archive)
            archive_for_remote = raw_path
            app_relative_path = f"{upload_id}/{safe_name}"
            platform = "android"
        else:
            # iOS: .zip or .ipa — both are zip archives containing a .app
            extract_dir = upload_dir / "extracted"
            try:
                # PER-47: zipfile.extractall on an 8MB simulator build
                # spends ~100-300ms in CPU+disk. Off-loop.
                await asyncio.to_thread(_extract_zip, raw_path, extract_dir)
            except ValueError as ve:
                raise HTTPException(400, str(ve))

            app_bundle = _find_app_bundle(extract_dir)
            if app_bundle is None:
                raise HTTPException(
                    400,
                    "В архиве не найден пакет .app с Info.plist. "
                    "Для сборок iOS Simulator упакуйте каталог .app напрямую в ZIP.",
                )

            # plistlib.load is sync file I/O + parser — short but counts.
            bundle_id, app_name = await asyncio.to_thread(
                _read_ios_bundle_info, app_bundle
            )

            # Move the .app to the top level of the upload dir for easy access
            final_app_path = upload_dir / app_bundle.name
            if final_app_path.exists():
                await asyncio.to_thread(shutil.rmtree, final_app_path)
            # shutil.move on a directory tree blocks for the whole walk.
            await asyncio.to_thread(
                shutil.move, str(app_bundle), str(final_app_path)
            )
            await asyncio.to_thread(shutil.rmtree, extract_dir, ignore_errors=True)

            # Preserve the raw uploaded archive (<upload_dir>/raw_archive<ext>)
            # so remote macOS workers can download it via
            # GET /api/internal/runs/{run_id}/app-archive.
            preserved_archive = upload_dir / f"raw_archive{ext}"
            if raw_path.resolve() != preserved_archive.resolve():
                await asyncio.to_thread(
                    shutil.move, str(raw_path), str(preserved_archive)
                )
            archive_for_remote = preserved_archive

            app_relative_path = f"{upload_id}/{app_bundle.name}"
            platform = "ios"

        blob_url: str | None = None
        if is_blob_enabled():
            content_type = (
                "application/vnd.android.package-archive"
                if ext == ".apk"
                else "application/zip"
            )
            blob_url = await upload_file_to_blob(
                f"uploads/{upload_id}/{safe_name}",
                archive_for_remote,
                content_type=content_type,
            )

        # Write metadata for the run creation endpoint to read later
        meta = {
            "upload_id": upload_id,
            "bundle_id": bundle_id,
            "app_name": app_name,
            "platform": platform,
            "app_relative_path": app_relative_path,
            "original_filename": safe_name,
            "archive_filename": archive_for_remote.name,
            "blob_url": blob_url,
        }
        await asyncio.to_thread(
            (upload_dir / "meta.json").write_text, json.dumps(meta, indent=2)
        )
        await cache_upload_meta(upload_id, meta)

        logger.info(
            "App uploaded: %s → %s (%s, %s)",
            safe_name,
            bundle_id,
            platform,
            upload_id,
        )

        return AppUploadResponse(
            upload_id=upload_id,
            bundle_id=bundle_id,
            app_name=app_name,
            platform=platform,
        )

    except HTTPException:
        raise
    except Exception as exc:
        # Clean up on failure
        await asyncio.to_thread(shutil.rmtree, upload_dir, ignore_errors=True)
        logger.exception("App upload failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Не удалось обработать файл сборки: {exc}",
        ) from exc

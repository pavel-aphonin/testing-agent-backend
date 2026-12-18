"""Live simulator mirror — supports outbound JPEG push from remote Mac runners
plus local Docker SimMirror MJPEG passthrough fallback.

Remote macOS "Markov Agent" clients (behind NAT, connected to Vercel Cloud or
On-Prem) push compressed JPEG frames via:
    POST /api/internal/runs/{run_id}/mirror-frame

Browsers watch:
    GET  /api/runs/{run_id}/mirror
    GET  /api/runs/{run_id}/mirror/snapshot

When pushed frames exist (within the last 30s in Redis ``mirror:frame:{run_id}``
or the in-process ``_LATEST_FRAMES`` fallback), they are served directly.
Otherwise we fall back to the local Docker ``SimMirror`` sidecar on
``http://host.docker.internal:9999``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
from typing import Annotated
from uuid import UUID

import httpx
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.internal_runs import AuthenticatedWorker, require_worker_auth
from app.auth.users import current_active_user
from app.config import settings
from app.db import get_async_session
from app.models.run import Run
from app.models.user import User
from app.redis_bus import get_redis

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/runs", tags=["runs"])
internal_router = APIRouter(prefix="/api/internal/runs", tags=["internal"])

MIRROR_FRAME_TTL_SEC = 30
MAX_IN_PROCESS_FRAMES = 32

# In-process fallback cache: run_id_str -> (monotonic_ts, jpeg_bytes)
_LATEST_FRAMES: dict[str, tuple[float, bytes]] = {}
_FRAME_CONDITIONS: dict[str, asyncio.Event] = {}

# Binary Redis client (decode_responses=False) for storing raw JPEG bytes cleanly
_binary_redis: aioredis.Redis | None = None


def _get_binary_redis() -> aioredis.Redis:
    global _binary_redis
    if _binary_redis is None:
        _binary_redis = aioredis.from_url(
            settings.redis_url,
            decode_responses=False,
        )
    return _binary_redis


def _mirror_base_url() -> str:
    """Where SimMirror is running on the local Docker host."""
    return os.environ.get(
        "SIM_MIRROR_URL", "http://host.docker.internal:9999"
    ).rstrip("/")


def _store_in_process_frame(run_key: str, jpeg_bytes: bytes) -> None:
    _LATEST_FRAMES[run_key] = (time.monotonic(), jpeg_bytes)
    while len(_LATEST_FRAMES) > MAX_IN_PROCESS_FRAMES:
        oldest_key = min(_LATEST_FRAMES, key=lambda k: _LATEST_FRAMES[k][0])
        _LATEST_FRAMES.pop(oldest_key, None)
        _FRAME_CONDITIONS.pop(oldest_key, None)

    ev = _FRAME_CONDITIONS.get(run_key)
    if ev is not None:
        ev.set()


async def _get_pushed_frame(run_id: UUID) -> bytes | None:
    """Return raw JPEG bytes pushed within the last 30s from Redis or RAM."""
    run_key = str(run_id)
    try:
        bin_redis = _get_binary_redis()
        raw = await bin_redis.get(f"mirror:frame:{run_key}")
        if raw:
            return bytes(raw)
    except Exception:
        pass

    cached = _LATEST_FRAMES.get(run_key)
    if cached is not None:
        ts, data = cached
        if (time.monotonic() - ts) <= MIRROR_FRAME_TTL_SEC:
            return data
        _LATEST_FRAMES.pop(run_key, None)
    return None


def _format_mjpeg_frame(jpeg_bytes: bytes) -> bytes:
    return (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n"
        + f"Content-Length: {len(jpeg_bytes)}\r\n\r\n".encode("ascii")
        + jpeg_bytes
        + b"\r\n"
    )


@internal_router.post(
    "/{run_id}/mirror-frame",
    status_code=status.HTTP_202_ACCEPTED,
)
async def push_mirror_frame(
    run_id: UUID,
    request: Request,
    _auth: Annotated[AuthenticatedWorker, Depends(require_worker_auth)],
) -> dict[str, object]:
    """Receive an outbound simulator video frame (raw image/jpeg or JSON base64)."""
    body = await request.body()
    if not body:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty mirror frame payload",
        )

    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type or body.lstrip().startswith(b"{"):
        try:
            parsed = json.loads(body)
            b64 = (
                parsed.get("frame_b64")
                or parsed.get("jpeg_b64")
                or parsed.get("data")
                or ""
            )
            if "," in b64 and b64.startswith("data:"):
                b64 = b64.split(",", 1)[1]
            jpeg_bytes = base64.b64decode(b64)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid JSON mirror frame payload: {exc}",
            ) from exc
    else:
        jpeg_bytes = body

    if not jpeg_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Decoded mirror frame is empty",
        )

    run_key = str(run_id)
    _store_in_process_frame(run_key, jpeg_bytes)

    try:
        bin_redis = _get_binary_redis()
        await bin_redis.set(
            f"mirror:frame:{run_key}", jpeg_bytes, ex=MIRROR_FRAME_TTL_SEC
        )
        text_redis = get_redis()
        await text_redis.publish(f"mirror:notify:{run_key}", "frame")
    except Exception as exc:
        logger.debug("Redis mirror frame cache unavailable: %s", exc)

    return {"ok": True, "bytes": len(jpeg_bytes)}


async def _check_run_visible(
    run_id: UUID, user: User, session: AsyncSession
) -> Run:
    result = await session.execute(select(Run).where(Run.id == run_id))
    run = result.scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="Запуск не найден")
    from app.api.runs import _can_access_run

    if not await _can_access_run(user, run, session):
        raise HTTPException(status_code=403, detail="Нет доступа к этому запуску")
    return run


@router.get("/{run_id}/mirror", response_class=StreamingResponse)
async def stream_mirror(
    run_id: UUID,
    request: Request,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> StreamingResponse:
    """MJPEG live stream of the simulator window for a running run.

    Serves pushed frames from remote macOS Markov Agent workers when available,
    otherwise falls back to the local Docker SimMirror sidecar.
    """
    await _check_run_visible(run_id, user, session)

    initial_pushed = await _get_pushed_frame(run_id)
    if initial_pushed is not None:
        run_key = str(run_id)

        async def pushed_mjpeg_relay():
            pubsub = None
            channel = f"mirror:notify:{run_key}"
            try:
                text_redis = get_redis()
                ps = text_redis.pubsub()
                await ps.subscribe(channel)
                pubsub = ps
            except Exception:
                pubsub = None

            ev = _FRAME_CONDITIONS.setdefault(run_key, asyncio.Event())
            last_digest = hashlib.blake2b(initial_pushed, digest_size=16).digest()
            last_sent_at = time.monotonic()

            try:
                yield _format_mjpeg_frame(initial_pushed)
                while not await request.is_disconnected():
                    if pubsub is not None:
                        try:
                            await pubsub.get_message(
                                ignore_subscribe_messages=True, timeout=0.08
                            )
                        except Exception:
                            pubsub = None
                            await asyncio.sleep(0.08)
                    else:
                        ev.clear()
                        try:
                            await asyncio.wait_for(ev.wait(), timeout=0.08)
                        except TimeoutError:
                            pass

                    if await request.is_disconnected():
                        break

                    frame = await _get_pushed_frame(run_id)
                    now_mono = time.monotonic()
                    if frame is None:
                        if (now_mono - last_sent_at) > MIRROR_FRAME_TTL_SEC:
                            break
                        continue

                    digest = hashlib.blake2b(frame, digest_size=16).digest()
                    if digest != last_digest or (now_mono - last_sent_at) >= 1.0:
                        last_digest = digest
                        last_sent_at = now_mono
                        yield _format_mjpeg_frame(frame)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(channel)
                        await pubsub.close()
                    except Exception:
                        pass

        return StreamingResponse(
            pushed_mjpeg_relay(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    upstream = f"{_mirror_base_url()}/stream.mjpg"
    client = httpx.AsyncClient(timeout=None)
    try:
        upstream_resp = await client.stream("GET", upstream).__aenter__()
    except httpx.ConnectError as exc:
        await client.aclose()
        logger.info("SimMirror unreachable at %s: %s", upstream, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Трансляция экрана симулятора недоступна. Либо запуск сейчас "
                "не исполняется на хост-воркере, либо сервис SimMirror не запущен."
            ),
        )

    if upstream_resp.status_code != 200:
        await upstream_resp.aclose()
        await client.aclose()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Сервис трансляции SimMirror вернул код {upstream_resp.status_code}",
        )

    content_type = upstream_resp.headers.get(
        "content-type", "multipart/x-mixed-replace; boundary=frame"
    )

    async def relay():
        try:
            async for chunk in upstream_resp.aiter_raw():
                if await request.is_disconnected():
                    break
                yield chunk
        finally:
            await upstream_resp.aclose()
            await client.aclose()

    return StreamingResponse(
        relay(),
        media_type=content_type,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
        },
    )


@router.get("/{run_id}/mirror/snapshot")
async def mirror_snapshot(
    run_id: UUID,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    """Single most recent JPEG frame. Checks pushed remote frames first."""
    await _check_run_visible(run_id, user, session)

    pushed = await _get_pushed_frame(run_id)
    if pushed is not None:
        return Response(
            content=pushed,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    upstream = f"{_mirror_base_url()}/snapshot.jpg"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(upstream)
            resp.raise_for_status()
            return StreamingResponse(
                iter([resp.content]),
                media_type="image/jpeg",
                headers={"Cache-Control": "no-cache"},
            )
    except (httpx.HTTPError, httpx.ConnectError) as exc:
        logger.info("SimMirror snapshot unreachable at %s: %s", upstream, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Снимок экрана симулятора недоступен",
        )

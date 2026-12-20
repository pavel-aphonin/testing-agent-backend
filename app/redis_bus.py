"""Redis pub/sub helpers for live progress streams.

The original use case was run progress (worker → backend → Redis →
WebSocket → browser). Block 3 added a second one for HF model downloads
(background task → Redis → admin WebSocket → browser) with exactly the
same shape, so this module now exposes generic ``publish_event`` /
``subscribe_events`` helpers plus thin run-specific wrappers for the
original caller.

The flow for runs:
    1. Worker posts an event to /api/internal/runs/{id}/event
    2. The endpoint writes to Postgres (Run/Screen/Edge tables)
    3. The endpoint publishes the same event to channel "run:{id}:events"
    4. The /ws/runs/{id} WebSocket endpoint subscribes to that channel
       for the duration of a browser connection and forwards each
       message to the client as soon as it arrives.

The flow for downloads is symmetrical — see ``hf_downloader`` and
``download_ws``.

Channel naming is caller-controlled. Whoever publishes decides whether a
channel is per-run, per-download, per-user, etc. The subscribing
WebSocket is responsible for verifying that the connecting user has
permission to see the contents of that channel before subscribing.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import redis.asyncio as aioredis

from app.config import settings


def channel_for_run(run_id: str) -> str:
    return f"run:{run_id}:events"


def channel_for_download(download_id: str) -> str:
    return f"download:{download_id}:events"


class _InMemoryPubSub:
    """Lightweight in-process async Pub/Sub shim matching ``redis.asyncio``."""

    def __init__(
        self,
        hub: dict[str, set[asyncio.Queue[Any]]],
        *,
        decode_responses: bool,
    ) -> None:
        self._hub = hub
        self._decode = decode_responses
        self._queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue(maxsize=512)
        self._channels: set[str] = set()

    def _format_data(self, raw: bytes) -> str | bytes:
        return raw.decode("utf-8", errors="replace") if self._decode else raw

    async def subscribe(self, *channels: str) -> None:
        for ch in channels:
            self._channels.add(ch)
            self._hub.setdefault(ch, set()).add(self._queue)

    async def unsubscribe(self, *channels: str) -> None:
        targets = list(channels) if channels else list(self._channels)
        for ch in targets:
            self._channels.discard(ch)
            subs = self._hub.get(ch)
            if subs is not None:
                subs.discard(self._queue)
                if not subs:
                    self._hub.pop(ch, None)

    async def get_message(
        self,
        ignore_subscribe_messages: bool = True,  # noqa: ARG002
        timeout: float = 0.0,
    ) -> dict[str, Any] | None:
        try:
            if timeout and timeout > 0:
                ch, raw = await asyncio.wait_for(self._queue.get(), timeout=timeout)
            else:
                ch, raw = self._queue.get_nowait()
        except (asyncio.QueueEmpty, TimeoutError):
            return None
        return {
            "type": "message",
            "channel": ch,
            "data": self._format_data(raw),
        }

    async def listen(self) -> AsyncIterator[dict[str, Any]]:
        while self._channels:
            ch, raw = await self._queue.get()
            yield {
                "type": "message",
                "channel": ch,
                "data": self._format_data(raw),
            }

    async def close(self) -> None:
        await self.unsubscribe()


_SHARED_KV_STORE: dict[str, tuple[float | None, bytes]] = {}
_SHARED_PUBSUB_HUB: dict[str, set[asyncio.Queue[Any]]] = {}
_MAX_SHIM_KEYS = 2048


class InMemoryRedisShim:
    """Zero-latency in-process fallback used on Vercel Free Tier when no external
    Redis service is provisioned (avoiding DNS timeouts to ``redis://redis:6379``)."""

    def __init__(self, *, decode_responses: bool = True) -> None:
        self._decode = decode_responses

    def _encode(self, value: str | bytes) -> bytes:
        return value if isinstance(value, bytes) else str(value).encode("utf-8")

    def _decode_val(self, raw: bytes) -> str | bytes:
        return raw.decode("utf-8", errors="replace") if self._decode else raw

    async def get(self, key: str) -> str | bytes | None:
        entry = _SHARED_KV_STORE.get(key)
        if entry is None:
            return None
        expires_at, raw = entry
        if expires_at is not None and time.monotonic() > expires_at:
            _SHARED_KV_STORE.pop(key, None)
            return None
        return self._decode_val(raw)

    async def set(
        self,
        key: str,
        value: str | bytes,
        ex: int | float | None = None,
    ) -> bool:
        if len(_SHARED_KV_STORE) >= _MAX_SHIM_KEYS and key not in _SHARED_KV_STORE:
            # Evict expired keys first, then oldest inserted key
            now = time.monotonic()
            expired = [
                k
                for k, (exp, _) in _SHARED_KV_STORE.items()
                if exp is not None and now > exp
            ]
            for k in expired:
                _SHARED_KV_STORE.pop(k, None)
            if len(_SHARED_KV_STORE) >= _MAX_SHIM_KEYS:
                oldest = next(iter(_SHARED_KV_STORE), None)
                if oldest is not None:
                    _SHARED_KV_STORE.pop(oldest, None)
        expires_at = (time.monotonic() + float(ex)) if ex is not None else None
        _SHARED_KV_STORE[key] = (expires_at, self._encode(value))
        return True

    async def setex(self, key: str, time_sec: int | float, value: str | bytes) -> bool:
        return await self.set(key, value, ex=time_sec)

    async def delete(self, *keys: str) -> int:
        removed = 0
        for k in keys:
            if _SHARED_KV_STORE.pop(k, None) is not None:
                removed += 1
        return removed

    async def publish(self, channel: str, message: str | bytes) -> int:
        subs = list(_SHARED_PUBSUB_HUB.get(channel) or ())
        if not subs:
            return 0
        raw = self._encode(message)
        delivered = 0
        for q in subs:
            try:
                q.put_nowait((channel, raw))
                delivered += 1
            except asyncio.QueueFull:
                pass
        return delivered

    def pubsub(self) -> _InMemoryPubSub:
        return _InMemoryPubSub(_SHARED_PUBSUB_HUB, decode_responses=self._decode)


_redis: aioredis.Redis | InMemoryRedisShim | None = None
_binary_redis: aioredis.Redis | InMemoryRedisShim | None = None


def get_redis() -> aioredis.Redis | InMemoryRedisShim:
    """Module-level singleton. Falls back to in-memory shim on serverless without Redis."""
    global _redis
    if _redis is None:
        if settings.use_in_memory_redis:
            _redis = InMemoryRedisShim(decode_responses=True)
        else:
            _redis = aioredis.from_url(
                settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
            )
    return _redis


def get_binary_redis() -> aioredis.Redis | InMemoryRedisShim:
    """Binary-safe Redis client (``decode_responses=False``) for raw JPEG mirror frames."""
    global _binary_redis
    if _binary_redis is None:
        if settings.use_in_memory_redis:
            _binary_redis = InMemoryRedisShim(decode_responses=False)
        else:
            _binary_redis = aioredis.from_url(
                settings.redis_url,
                decode_responses=False,
            )
    return _binary_redis


# --- generic helpers ---------------------------------------------------------


async def publish_event(channel: str, event: dict[str, Any]) -> None:
    """JSON-encode an event and publish it to an arbitrary Redis channel.

    ``default=str`` lets us pass datetimes/UUIDs without per-caller
    serialization code — they render as ISO strings / hex strings.
    """
    payload = json.dumps(event, default=str)
    redis = get_redis()
    await redis.publish(channel, payload)


async def subscribe_events(channel: str) -> AsyncIterator[dict[str, Any]]:
    """Yield decoded events from a channel until the caller breaks out.

    The caller is responsible for breaking out of the iteration when the
    WebSocket disconnects. The Redis pubsub object is closed in a
    ``finally`` block to avoid leaking subscriptions. Malformed JSON is
    skipped rather than raising, so a single bad event can't break the
    stream for well-behaved clients.
    """
    redis = get_redis()
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)
    try:
        async for message in pubsub.listen():
            if message is None:
                continue
            if message.get("type") != "message":
                continue
            data = message.get("data")
            if not data:
                continue
            try:
                yield json.loads(data)
            except json.JSONDecodeError:
                # Malformed event — skip rather than break the stream.
                continue
    finally:
        await pubsub.unsubscribe(channel)
        await pubsub.close()


# --- run-specific convenience wrappers --------------------------------------
#
# Kept as thin wrappers so existing callers (internal_runs.py, run_ws.py)
# don't need to learn the channel naming convention.


async def publish_run_event(run_id: str, event: dict[str, Any]) -> None:
    await publish_event(channel_for_run(run_id), event)


async def subscribe_run_events(run_id: str) -> AsyncIterator[dict[str, Any]]:
    async for event in subscribe_events(channel_for_run(run_id)):
        yield event

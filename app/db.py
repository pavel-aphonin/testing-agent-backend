"""Async SQLAlchemy engine, session maker, and base metadata."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.config import settings

_CLOUD_SSL_HOST_SUFFIXES = (
    ".neon.tech",
    ".supabase.co",
    ".vercel-storage.com",
    ".prisma.io",
)
_STRIPPED_LIBPQ_QUERY_KEYS = frozenset(
    {"sslmode", "channel_binding", "pgbouncer"}
)


def normalize_asyncpg_url(raw_url: str) -> tuple[str, dict[str, Any]]:
    """Convert any standard Postgres URI (``postgres://`` / ``postgresql://`` with
    ``sslmode=require`` or Neon ``-pooler`` PgBouncer flags) into an
    ``asyncpg``-compatible SQLAlchemy URL + ``connect_args`` dict."""
    url = (raw_url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    connect_args: dict[str, Any] = {}

    kept_params: list[tuple[str, str]] = []
    ssl_mode_val = ""
    pgbouncer_flag = False
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        kl = k.lower()
        if kl == "sslmode":
            ssl_mode_val = v.strip().lower()
            continue
        if kl == "pgbouncer":
            pgbouncer_flag = v.strip().lower() in ("1", "true", "yes", "on")
            continue
        if kl in _STRIPPED_LIBPQ_QUERY_KEYS:
            continue
        kept_params.append((k, v))

    if ssl_mode_val in ("require", "verify-ca", "verify-full", "prefer") or any(
        host.endswith(sfx) for sfx in _CLOUD_SSL_HOST_SUFFIXES
    ):
        connect_args["ssl"] = "require"

    # Neon's `-pooler` endpoint runs PgBouncer in transaction mode; disabling
    # asyncpg's prepared-statement cache prevents DuplicatePreparedStatementError.
    if pgbouncer_flag or "-pooler" in host:
        connect_args["statement_cache_size"] = 0

    clean_query = urlencode(kept_params)
    clean_url = urlunsplit(
        (parts.scheme, parts.netloc, parts.path, clean_query, parts.fragment)
    )
    return clean_url, connect_args


def build_async_engine(raw_url: str | None = None) -> AsyncEngine:
    clean_url, connect_args = normalize_asyncpg_url(
        raw_url or settings.database_url
    )
    kwargs: dict[str, Any] = {
        "echo": False,
        "future": True,
        "connect_args": connect_args,
    }
    if settings.is_serverless:
        # NullPool avoids stale connections across Fluid Compute freeze/thaw
        # cycles AND closes idle sockets immediately so Neon can scale-to-zero.
        kwargs["poolclass"] = NullPool
    else:
        kwargs["pool_pre_ping"] = True
    return create_async_engine(clean_url, **kwargs)


engine = build_async_engine()
async_session_maker = async_sessionmaker(
    engine, expire_on_commit=False, class_=AsyncSession
)


class Base(DeclarativeBase):
    """Root declarative base for all ORM models."""


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_maker() as session:
        yield session

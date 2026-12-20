"""Application configuration loaded from environment variables."""

import os

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DOCKER_DATABASE_URL = (
    "postgresql+asyncpg://testing_agent:testing_agent@postgres:5432/testing_agent"
)
DEFAULT_DOCKER_REDIS_URL = "redis://redis:6379/0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # PER-136: explicit dev/prod switch. In ``dev`` the validators
    # below soften their checks (admin@example.com / weak passwords
    # are allowed with a warning) so first-time local setup just
    # works. In ``prod`` they enforce real-credential policy.
    # Default ``dev`` keeps the developer experience friendly; CI/
    # production deployments set DEPLOYMENT_MODE=prod in their env.
    deployment_mode: str = "dev"

    # Database
    database_url: str = DEFAULT_DOCKER_DATABASE_URL

    # Redis
    redis_url: str = DEFAULT_DOCKER_REDIS_URL

    # JWT — empty default + validator below, same policy as worker_token.
    # A previous placeholder "change_me" was a P1 security finding
    # (PER-106 #8) because environments that didn't override the env
    # var would have signed tokens with a publicly-known secret.
    jwt_secret: str = ""
    # PER-142: access-token lifetime. Default raised from 15 → 480
    # minutes (8 hours) because the original 15-min default + no
    # silent-refresh meant every user re-logged in every 15 minutes
    # for a full day of testing. The /auth/jwt/refresh endpoint now
    # extends the active session (frontend interceptor calls it
    # proactively before expiry), but operators should still pick a
    # value that matches their session length — 480 is fair for dev,
    # 60 is more conservative for production. The refresh endpoint
    # caps the chain at whatever this value is (no separate refresh
    # token), so a much shorter access-token lifetime in prod would
    # need the cookie-based refresh follow-up (deferred).
    jwt_access_token_expires_min: int = 480
    # Unused as of PER-142's MVP refresh: there is no separate refresh
    # token, so this setting has no code path. Left in place so future
    # work that adds a refresh-token table can wire it without a
    # config-shape change.
    jwt_refresh_token_expires_days: int = 7

    # Initial admin (created by seed on first startup if no users exist).
    # Both fields must be explicit — placeholders / common-defaults are
    # rejected by the validators below to force the operator to choose
    # a real address and password rather than ship the seed defaults.
    initial_admin_email: str = ""
    initial_admin_password: str = ""

    # PER-178: CORS — allowed origins for the SPA. Reads CSV from
    # env CORS_ALLOWED_ORIGINS=https://app.example.com,https://...
    # Default covers vite-dev (3000) and a plain http://localhost the
    # frontend image serves under for local docker compose.
    cors_allowed_origins_csv: str = "http://localhost:3000,http://localhost,http://127.0.0.1:3000,http://127.0.0.1"

    @property
    def cors_allowed_origins(self) -> list[str]:
        """Parse the CSV env into a list of origins.

        Trims whitespace + drops empties. Pydantic's BaseSettings
        doesn't natively parse lists from env vars without extra
        ceremony; CSV + property is the smallest abstraction that
        survives `.env` files, `docker compose` env: blocks, and
        the runtime `os.environ` injection used in tests.
        """
        return [
            o.strip()
            for o in (self.cors_allowed_origins_csv or "").split(",")
            if o.strip()
        ]

    # LLM (chat completions) — used by the agent during exploration.
    # Default points at Gemma (small, fast, multimodal with mmproj).
    llm_base_url: str = "http://llm:8080"
    # LLM for RAG answer generation — separate from the agent's chat LLM
    # because RAG benefits from larger/better models (Llama-3.3-70B / Gemma-4-26B).
    # Empty → falls back to llm_base_url.
    rag_llm_base_url: str = ""
    # Embeddings: by default we share the chat URL, or on macOS we can run
    # a dedicated embedding server on a second port.
    embedding_base_url: str = ""  # empty → falls back to llm_base_url
    # Reranker — optional second stage after vector search.
    # Empty → reranking is skipped and RAG uses vector-search order directly.
    reranker_base_url: str = ""
    llm_models_dir: str = "/var/lib/llm-models"
    # llama-swap reads this YAML and watches it for changes; backend regenerates
    # it after every CRUD on llm_models. Lives in the shared bind-mount so the
    # llm container can see it without any cross-container coordination.
    llm_swap_config_path: str = "/var/lib/llm-models/llama-swap.yaml"
    # The base port for per-model llama-server processes spawned by llama-swap.
    # The N-th model in the table gets port (llm_swap_base_port + N).
    llm_swap_base_port: int = 8180

    # Worker (explorer daemon running on the host)
    # Workers send WORKER_TOKEN as a Bearer token to /api/internal/* endpoints.
    # Generate with: openssl rand -hex 32
    #
    # NO public default. The previous placeholder was a P1 security
    # finding (PER-104) — any environment that didn't override the env
    # var would have left /api/internal/* protected by a known string.
    # Empty here makes "config missing" explicit; the validator below
    # refuses to load Settings without an env-supplied value.
    worker_token: str = ""

    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_required(cls, v: str) -> str:
        """Reject empty / placeholder JWT signing keys.

        Same policy as worker_token (PER-106 #8): an unset env should
        fail loudly at boot rather than ship with a known-publicly
        secret. Generate with ``openssl rand -hex 32``.
        """
        if not v or v.strip() == "":
            raise ValueError(
                "JWT_SECRET env var is required. Generate with "
                "`openssl rand -hex 32` and set it in the backend's "
                "environment. No default is supplied — this protects "
                "issued JWTs from being signed with a known key."
            )
        if v in ("change_me", "change_me_to_a_32_byte_hex_string"):
            raise ValueError(
                "JWT_SECRET is set to a historical placeholder value. "
                "Generate a real one with `openssl rand -hex 32`."
            )
        if len(v) < 32:
            raise ValueError(
                "JWT_SECRET must be at least 32 characters. Generate "
                "with `openssl rand -hex 32` (produces 64 hex chars)."
            )
        return v

    @field_validator("initial_admin_email")
    @classmethod
    def _admin_email_required(cls, v: str, info) -> str:
        # PER-136: empty / blank email is always rejected — the seed
        # has nothing to create without it. The ``admin@example.com``
        # placeholder is rejected only in ``prod`` mode; in ``dev``
        # we let it through with a logger warning so first-time setup
        # is friction-free. Operators flipping to prod will see the
        # error on their next deploy if they didn't change it.
        import logging
        if not v or v.strip() == "":
            raise ValueError(
                "INITIAL_ADMIN_EMAIL env var is required. The first-run "
                "seed creates a single admin account with this email."
            )
        mode = (info.data.get("deployment_mode") or "dev").lower()
        if v == "admin@example.com":
            if mode == "prod":
                raise ValueError(
                    "INITIAL_ADMIN_EMAIL is the placeholder "
                    "'admin@example.com'. Use a real address you control "
                    "(DEPLOYMENT_MODE=prod forbids placeholders)."
                )
            logging.getLogger(__name__).warning(
                "INITIAL_ADMIN_EMAIL is set to 'admin@example.com' — "
                "fine for dev, but flip DEPLOYMENT_MODE=prod and use a "
                "real address before any non-local deployment."
            )
        return v

    @field_validator("initial_admin_password")
    @classmethod
    def _admin_password_required(cls, v: str) -> str:
        if not v or v.strip() == "":
            raise ValueError(
                "INITIAL_ADMIN_PASSWORD env var is required. The "
                "first-run seed creates the admin with this password; "
                "the seed used to default to 'change_me' (PER-106 #8)."
            )
        if v in ("change_me", "admin", "password", "123456"):
            raise ValueError(
                "INITIAL_ADMIN_PASSWORD is a common placeholder. "
                "Pick something non-obvious — `openssl rand -base64 24` "
                "is a reasonable starting point."
            )
        return v

    @field_validator("worker_token")
    @classmethod
    def _worker_token_required(cls, v: str) -> str:
        """Refuse to start without an explicit, non-placeholder token.

        Rejects the historical placeholder value too, so a stale .env
        carrying the old default fails loudly instead of silently
        running with a publicly-known credential.
        """
        if not v or v.strip() == "":
            raise ValueError(
                "WORKER_TOKEN env var is required. Generate with "
                "`openssl rand -hex 32` and set it in the backend's "
                "environment. No default is supplied — this protects "
                "/api/internal/* from accidental exposure."
            )
        if v == "change_me_worker_token_long_random_string":
            raise ValueError(
                "WORKER_TOKEN is set to the historical placeholder value. "
                "Generate a real one with `openssl rand -hex 32` and "
                "update the backend env. This check exists because the "
                "placeholder leaked into infra/.env and worker CLI "
                "defaults — leaving it in production would allow anyone "
                "with the placeholder to call /api/internal/*."
            )
        return v

    # App uploads (shared volume with host worker; auto-falls back to /tmp/ta-app-uploads on serverless)
    app_uploads_dir: str = "/var/lib/app-uploads"
    app_max_upload_bytes: int = 2_000_000_000  # 2 GB (banking SuperApps are 500MB–1.5GB)

    # Optional Vercel Blob REST storage token (BLOB_READ_WRITE_TOKEN)
    blob_read_write_token: str = ""

    @field_validator("app_uploads_dir")
    @classmethod
    def _ensure_writable_uploads_dir(cls, v: str) -> str:
        """Fall back to /tmp/ta-app-uploads when /var/lib/app-uploads is read-only
        (e.g. Vercel serverless Linux functions)."""
        import logging
        import os
        from pathlib import Path

        target = Path(v or "/var/lib/app-uploads")
        try:
            target.mkdir(parents=True, exist_ok=True)
            if os.access(target, os.W_OK):
                return str(target)
        except OSError:
            pass

        fallback = Path("/tmp/ta-app-uploads")
        try:
            fallback.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        logging.getLogger(__name__).warning(
            "APP_UPLOADS_DIR '%s' is not writable; falling back to '%s'",
            v,
            fallback,
        )
        return str(fallback)

    # PER-183: Sentry / observability.
    # Lazy init — when ``sentry_dsn`` is empty (default) the SDK is
    # never started and the app behaves exactly as before. Dev / on-prem
    # installs without a Sentry org need no extra configuration.
    # ``sentry_environment`` segments the issue feed (dev / staging /
    # prod); ``sentry_release`` is the git SHA shipped from the build
    # so stack traces in Sentry can be linked back to a specific commit.
    sentry_dsn: str = ""
    sentry_environment: str = "dev"
    sentry_release: str = ""
    # Trace sample rate is 0 by default — we ship the error tracking now
    # and turn on performance monitoring as a follow-up. Anything > 0
    # opts in to APM traces (cost: per-transaction overhead + Sentry
    # quota), so it should be tuned per-environment, not left on dev
    # defaults.
    sentry_traces_sample_rate: float = 0.0

    # RAG / embeddings
    # Which model name (as registered with llama-swap) to ask for
    # text embeddings. EmbeddingClient retries the embedding endpoint
    # three times and then raises if it stays unreachable — the
    # previous hash-based fallback was removed because silently-fake
    # vectors corrupted similarity scores in pgvector.
    embedding_model_name: str = "embeddings"
    embedding_request_timeout_sec: float = 10.0

    @model_validator(mode="after")
    def _auto_discover_serverless_urls(self) -> "Settings":
        """On Vercel serverless, auto-discover Marketplace Postgres / Redis URLs
        (e.g. Neon `DATABASE_URL` / `POSTGRES_URL`) when the Docker default is still set."""
        if os.environ.get("VERCEL"):
            if (
                not self.database_url.strip()
                or self.database_url == DEFAULT_DOCKER_DATABASE_URL
            ):
                for key in (
                    "DATABASE_URL",
                    "DATABASE_URL_POOLED",
                    "POSTGRES_URL",
                    "NEON_DATABASE_URL",
                    "POSTGRES_PRISMA_URL",
                    "DATABASE_URL_UNPOOLED",
                    "POSTGRES_URL_NON_POOLING",
                ):
                    candidate = (os.environ.get(key) or "").strip()
                    if candidate and "@postgres:5432/" not in candidate:
                        self.database_url = candidate
                        break

            if (
                not self.redis_url.strip()
                or self.redis_url == DEFAULT_DOCKER_REDIS_URL
            ):
                for key in ("REDIS_URL", "UPSTASH_REDIS_URL", "KV_URL"):
                    candidate = (os.environ.get(key) or "").strip()
                    if candidate and candidate != DEFAULT_DOCKER_REDIS_URL:
                        self.redis_url = candidate
                        break
        return self

    @property
    def is_serverless(self) -> bool:
        return bool(os.environ.get("VERCEL"))

    @property
    def is_database_configured(self) -> bool:
        raw = (self.database_url or "").strip()
        if not raw:
            return False
        if self.is_serverless and "@postgres:5432/" in raw:
            return False
        return True

    @property
    def use_in_memory_redis(self) -> bool:
        raw = (self.redis_url or "").strip()
        if raw.startswith("memory://"):
            return True
        if self.is_serverless and (
            not raw or raw.startswith("redis://redis:6379")
        ):
            return True
        return False


settings = Settings()

"""Testing Agent backend — FastAPI entrypoint."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from time import perf_counter
from pathlib import Path as _Path
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.api import admin_users as admin_users_api
from app.api import assistant as assistant_api
from app.api import roles as roles_api
from app.api import defects as defects_api
from starlette.background import BackgroundTask, BackgroundTasks

from app.api import byok as byok_api
from app.api import product as product_api
from app.observability import product, diagnostics
from app.api import devices as devices_api
from app.api import agent_settings as agent_settings_api
from app.api import app_uploads as app_uploads_api
from app.api import download_ws as download_ws_api
from app.api import hf_models as hf_models_api
from app.api import internal_runs as internal_runs_api
from app.api import knowledge as knowledge_api
from app.api import llm_models as llm_models_api
from app.api import internal_module_assignments as internal_module_assignments_api
from app.api import module_assignments as module_assignments_api
from app.api import run_mirror as run_mirror_api
from app.api import profile as profile_api
from app.api import run_ws as run_ws_api
from app.api import runners as runners_api
from app.api import runs as runs_api
from app.api import scenario_shapes as scenario_shapes_api
from app.api import scenarios as scenarios_api
from app.api import system_prompts as system_prompts_api
from app.api import test_data as test_data_api
from app.api import worker_status as worker_status_api
from app.api import workspaces as workspaces_api
from app.api import notifications as notifications_api
from app.api import attributes as attributes_api
from app.api import custom_dictionaries as custom_dicts_api
from app.api import notification_types as notif_types_api
from app.api import reference as reference_api
from app.api import apps as apps_api
from app.api import branding as branding_api
from app.api import dashboards as dashboards_api
from app.api import help as help_api
from app.api import release_notes as release_notes_api
from app.auth.users import auth_backend, fastapi_users
from app.config import settings
from app.db import engine, normalize_asyncpg_url
from app.models import (  # noqa: F401  registers all tables on Base.metadata
    AgentSettings,
    AppInstallation,
    AppPackage,
    AppPackageVersion,
    AppReview,
    Attribute,
    AttributeValue,
    CustomDictionary,
    CustomDictionaryItem,
    CustomDictionaryPermission,
    DefectModel,
    DeviceConfig,
    Edge,
    KnowledgeChunk,
    KnowledgeDocument,
    LLMModel,
    ModuleAssignment,
    Role,
    Run,
    RunnerNode,
    Notification,
    NotificationType,
    Workspace,
    WorkspaceInvitation,
    WorkspaceMember,
    WorkspaceNotificationSetting,
    Scenario,
    Screen,
    TestData,
    User,
)
from app.schemas.user import UserRead, UserUpdate
from app.seed import (
    seed_demo_apps,
    seed_help_articles,
    seed_initial_admin,
    seed_initial_models,
    seed_release_notes,
)

# PER-118: install JSON / plain log formatter before anything else
# logs at module-import time. Idempotent — uvicorn-reload re-imports
# main but our setup clears handlers each call.
from app.logging_config import setup_logging  # noqa: E402

setup_logging()

from app.observability import init_sentry  # noqa: E402

logger = logging.getLogger(__name__)

_EXPECTED_ALEMBIC_HEAD = "20261230_diagnostics"
_db_init_lock = asyncio.Lock()
_db_status: dict[str, str] = {"state": "starting", "detail": ""}


def _resolve_app_version() -> str:
    try:
        import tomllib

        pyproj = _Path(__file__).resolve().parents[1] / "pyproject.toml"
        if pyproj.is_file():
            data = tomllib.loads(pyproj.read_text(encoding="utf-8"))
            v = str(data.get("project", {}).get("version") or "").strip()
            if v:
                return v
    except Exception:
        pass
    from app.releases import RELEASES

    return RELEASES[0]["version"]


APP_VERSION = _resolve_app_version()
init_sentry(
    settings.sentry_dsn,
    environment=settings.sentry_environment or os.getenv("VERCEL_ENV") or settings.deployment_mode,
    release=settings.sentry_release or f"markov-api@{APP_VERSION}",
    traces_sample_rate=settings.sentry_traces_sample_rate,
)
_PG_BOOTSTRAP_ADVISORY_LOCK_ID = 88472016


def _run_upgrade_with_connection(connection) -> None:
    """Run ``alembic upgrade head`` directly on an active sync-bridged Connection
    (no background thread or nested ``asyncio.run()`` needed)."""
    from alembic import command
    from alembic.config import Config

    backend_root = _Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_root / "alembic"))
    cfg.attributes["connection"] = connection
    command.upgrade(cfg, "head")


async def _check_db_fast_ready(conn) -> tuple[str | None, bool]:
    """Return ``(current_alembic_ver, fully_seeded_for_current_version)``."""
    current_ver = (
        await conn.execute(
            text("SELECT version_num FROM alembic_version LIMIT 1")
        )
    ).scalar_one_or_none()
    if current_ver != _EXPECTED_ALEMBIC_HEAD:
        return current_ver, False
    row = (
        await conn.execute(
            text(
                "SELECT "
                "  (SELECT count(*) FROM users) AS u_cnt, "
                "  (SELECT count(*) FROM workspaces WHERE is_group = false) AS ws_cnt, "
                "  (SELECT count(*) FROM help_articles) AS h_cnt, "
                "  EXISTS(SELECT 1 FROM release_notes WHERE version = :ver) AS has_rn"
            ),
            {"ver": APP_VERSION},
        )
    ).first()
    if row is None:
        return current_ver, False
    ready = (
        int(row.u_cnt or 0) > 0
        and int(row.ws_cnt or 0) > 0
        and int(row.h_cnt or 0) > 0
        and bool(row.has_rn)
    )
    return current_ver, ready


async def _initialize_database_if_needed() -> None:
    """Idempotent, serverless-safe database bootstrap serialized via Postgres advisory lock."""
    async with _db_init_lock:
        if _db_status.get("state") == "ok":
            return

        if not settings.is_database_configured:
            _db_status["state"] = "unconfigured"
            _db_status["detail"] = (
                "DATABASE_URL is not configured yet; attach Neon Postgres in Vercel Storage."
            )
            logger.warning("%s", _db_status["detail"])
            return

        # 1. Fast-path check (~15 ms single query on warm/cold serverless boots)
        current_ver: str | None = None
        fully_ready = False
        try:
            async with engine.connect() as conn:
                current_ver, fully_ready = await _check_db_fast_ready(conn)
        except Exception:
            current_ver = None
            fully_ready = False

        if fully_ready:
            _db_status["state"] = "ok"
            _db_status["detail"] = current_ver or _EXPECTED_ALEMBIC_HEAD
            logger.info(
                "Database ready at head (%s, v%s) — skipped cold-boot migrations.",
                current_ver,
                APP_VERSION,
            )
            return

        # 2. Serialize concurrent serverless cold-boots via Postgres advisory lock
        seeded = False
        raw_mig_url = (
            os.environ.get("DATABASE_URL_UNPOOLED")
            or os.environ.get("POSTGRES_URL_NON_POOLING")
            or settings.database_url
        )
        clean_mig_url, mig_connect_args = normalize_asyncpg_url(raw_mig_url)
        mig_engine = create_async_engine(
            clean_mig_url,
            poolclass=NullPool,
            connect_args=mig_connect_args,
        )
        try:
            async with mig_engine.connect() as lock_conn:
                await lock_conn.execute(
                    text("SELECT pg_advisory_lock(:lid)"),
                    {"lid": _PG_BOOTSTRAP_ADVISORY_LOCK_ID},
                )
                await lock_conn.commit()
                try:
                    # Re-check after acquiring lock in case a sibling worker just finished
                    recheck_ver: str | None = None
                    recheck_ready = False
                    try:
                        recheck_ver, recheck_ready = await _check_db_fast_ready(
                            lock_conn
                        )
                        await lock_conn.commit()
                    except Exception:
                        await lock_conn.rollback()
                        recheck_ver = None

                    if not recheck_ready:
                        if recheck_ver != _EXPECTED_ALEMBIC_HEAD:
                            logger.info("Running async alembic upgrade head…")
                            await lock_conn.execute(
                                text("CREATE EXTENSION IF NOT EXISTS vector")
                            )
                            await lock_conn.commit()
                            await lock_conn.run_sync(_run_upgrade_with_connection)
                            await lock_conn.commit()
                            logger.info("Migrations complete.")

                        await seed_initial_admin()
                        await seed_initial_models()
                        await seed_demo_apps()
                        await seed_help_articles()
                        await seed_release_notes()
                        seeded = True
                finally:
                    try:
                        await lock_conn.execute(
                            text("SELECT pg_advisory_unlock(:lid)"),
                            {"lid": _PG_BOOTSTRAP_ADVISORY_LOCK_ID},
                        )
                        await lock_conn.commit()
                    except Exception:
                        pass
        finally:
            await mig_engine.dispose()

        _db_status["state"] = "ok"
        _db_status["detail"] = _EXPECTED_ALEMBIC_HEAD
        # Only the worker that published the selected release runs the check.
        # No public debug route, user action or exception in a live request.
        if seeded and os.getenv("SENTRY_VERIFY_RELEASE") == APP_VERSION and settings.sentry_dsn:
            from app.observability.sentry import verify_release
            await asyncio.to_thread(verify_release)


@asynccontextmanager
async def lifespan(app: FastAPI):
    started = perf_counter()
    try:
        await _initialize_database_if_needed()
    except Exception as exc:
        _db_status["state"] = "error"
        _db_status["detail"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Database startup initialization failed: %s", exc)
    logger.info("Database startup check state=%s duration_ms=%.1f",
                _db_status["state"], (perf_counter() - started) * 1000)
    yield
    await engine.dispose()


app = FastAPI(
    title="Марков — Testing Agent API",
    version=APP_VERSION,
    docs_url=None,
    description=(
        "HTTP API платформы «Марков». Все эндпоинты (кроме `/auth/jwt/login`) "
        "требуют JWT в заголовке `Authorization: Bearer <token>`.\n\n"
        "**Расширения / приложения** используют этот же API — установка в "
        "рабочее пространство через `/api/workspaces/{id}/apps`, загрузка "
        "собственного приложения через `/api/apps/upload`.\n\n"
        "UI документации: [/docs](/docs) (Swagger), [/redoc](/redoc) (ReDoc)."
    ),
    lifespan=lifespan,
    openapi_tags=[
        {"name": "auth", "description": "Аутентификация (JWT)."},
        {"name": "runs", "description": "Запуски исследования приложений."},
        {"name": "runners", "description": "Удалённые macOS-агенты (Markov Agent) рабочего пространства."},
        {"name": "scenarios", "description": "Сценарии тестирования."},
        {"name": "scenario-shapes", "description": "Палитра фигур визуального редактора сценариев."},
        {"name": "test-data", "description": "Тестовые данные для подстановки в сценарии."},
        {"name": "defects", "description": "Найденные агентом дефекты."},
        {"name": "workspaces", "description": "Рабочие пространства (команды / проекты)."},
        {"name": "workspace-apps", "description": "Установленные в пространстве приложения."},
        {"name": "apps", "description": "Магазин расширений + загрузка / модерация."},
        {"name": "notifications", "description": "Уведомления (колокольчик)."},
        {"name": "invitations", "description": "Приглашения в рабочие пространства."},
        {"name": "dictionaries-roles", "description": "Справочник ролей + permissions."},
        {"name": "custom-dictionaries", "description": "Пользовательские справочники per-workspace."},
        {"name": "notification-types", "description": "Справочник типов уведомлений."},
        {"name": "attributes", "description": "Атрибуты (метаданные объектов)."},
        {"name": "attribute-values", "description": "Значения атрибутов."},
        {"name": "reference", "description": "Системные справочники: платформы, ОС, устройства, действия."},
        {"name": "table-prefs", "description": "Настройки колонок таблиц (per-user)."},
        {"name": "admin-users", "description": "Управление пользователями."},
        {"name": "admin-workspaces", "description": "Администрирование пространств."},
        {"name": "knowledge", "description": "База знаний для RAG."},
        {"name": "llm-models", "description": "Управление моделями LLM."},
        {"name": "admin-module-assignments", "description": "Назначение моделей на роли агентного пайплайна (PER-175)."},
        {"name": "websocket", "description": "Live-стримы прогресса и событий."},
    ],
)

# PER-180: install the typed-error/i18n exception handlers. Has to be
# done after FastAPI() construction (it takes ``app`` as argument)
# but before any router is included so middlewares + routers don't
# race the handler registration.
from app.errors import register_error_handlers  # noqa: E402
register_error_handlers(app)
app.add_middleware(diagnostics.Instrument)

# PER-178: CORS allow_origins from env CSV (CORS_ALLOWED_ORIGINS).
# Default keeps dev workflow (vite on :3000) unchanged. Prod deploys
# set the var to whatever real domains will serve the frontend; the
# previous hardcoded localhost-only list silently broke remote hosts
# until someone edited this file.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# PER-177: per-IP login rate limit. Only inspects /auth/jwt/login; every
# other request bypasses with a single string compare. Custom impl
# instead of slowapi because we have one path to gate and don't want
# the extra dep.
from app.middleware import LoginRateLimitMiddleware  # noqa: E402
app.add_middleware(LoginRateLimitMiddleware)


@app.middleware("http")
async def _lazy_db_init_middleware(request: Request, call_next):
    """Retry DB initialization lazily if the cold boot raced Neon wake-up."""
    started = perf_counter()
    first_request = not getattr(app.state, "received_request", False)
    app.state.received_request = True
    if (
        _db_status.get("state") in ("starting", "error")
        and settings.is_database_configured
        and request.method != "OPTIONS"
        and request.url.path != "/health"
    ):
        try:
            await _initialize_database_if_needed()
        except Exception as exc:
            _db_status["state"] = "error"
            _db_status["detail"] = f"{type(exc).__name__}: {exc}"
            logger.warning("Lazy DB init retry failed: %s", exc)
    before_handler = perf_counter()
    profile = None
    if settings.product_analytics_enabled and request.method != "OPTIONS" and not request.url.path.startswith(("/health","/api/telemetry/")):
        profile = diagnostics.Profile.from_request(request,first_request)
        profile.init = (before_handler-started)*1000
    try:
        response = await call_next(request)
    except Exception:
        await product.request_metrics(request, 500, (perf_counter() - started) * 1000)
        raise
    elapsed = (perf_counter() - started) * 1000
    init_ms = (before_handler - started) * 1000
    # Up to the response headers only. Use the route template, never IDs or query strings.
    response.headers.append("Server-Timing", f"app;dur={elapsed:.1f}, dbinit;dur={init_ms:.1f}")
    if profile:
        response.headers["X-Trace-Id"] = profile.trace_id.hex
        task = BackgroundTask(product.request_metrics, request, response.status_code, elapsed)
        response.background = BackgroundTasks([response.background, task] if response.background else [task])
    if first_request or elapsed >= 500:
        logger.info(
            "API request first=%s method=%s route=%s status=%d app_ms=%.1f db_init_ms=%.1f",
            first_request, request.method, getattr(request.scope.get("route"), "path", "-"),
            response.status_code, elapsed, init_ms,
        )
    return response


_SWAGGER_DARK_INJECTION = """
<style id="ta-swagger-dark-css">
  html[data-ta-theme="dark"],
  html[data-ta-theme="dark"] body,
  html[data-ta-theme="dark"] .swagger-ui,
  html[data-ta-theme="dark"] .swagger-ui .wrapper {
    background: #141414 !important;
    color: #f0f0f0 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .topbar {
    background: #1d1d1d !important;
    border-bottom: 1px solid #303030 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .scheme-container {
    background: #1d1d1d !important;
    box-shadow: none !important;
    border-bottom: 1px solid #303030 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .info .title,
  html[data-ta-theme="dark"] .swagger-ui .info .title small,
  html[data-ta-theme="dark"] .swagger-ui .info .title small pre,
  html[data-ta-theme="dark"] .swagger-ui .info h1,
  html[data-ta-theme="dark"] .swagger-ui .info h2,
  html[data-ta-theme="dark"] .swagger-ui .info h3,
  html[data-ta-theme="dark"] .swagger-ui .info h4,
  html[data-ta-theme="dark"] .swagger-ui .info h5,
  html[data-ta-theme="dark"] .swagger-ui .info p,
  html[data-ta-theme="dark"] .swagger-ui .info li,
  html[data-ta-theme="dark"] .swagger-ui .info table,
  html[data-ta-theme="dark"] .swagger-ui .info .base-url,
  html[data-ta-theme="dark"] .swagger-ui .opblock-tag,
  html[data-ta-theme="dark"] .swagger-ui .opblock-tag small,
  html[data-ta-theme="dark"] .swagger-ui .opblock-tag p,
  html[data-ta-theme="dark"] .swagger-ui .opblock-tag a,
  html[data-ta-theme="dark"] .swagger-ui .opblock .opblock-summary-path,
  html[data-ta-theme="dark"] .swagger-ui .opblock .opblock-summary-path span,
  html[data-ta-theme="dark"] .swagger-ui .opblock .opblock-summary-path a,
  html[data-ta-theme="dark"] .swagger-ui .opblock .opblock-summary-path__deprecated,
  html[data-ta-theme="dark"] .swagger-ui .opblock .opblock-summary-operation-id,
  html[data-ta-theme="dark"] .swagger-ui .opblock .opblock-summary-description,
  html[data-ta-theme="dark"] .swagger-ui .opblock-description-wrapper,
  html[data-ta-theme="dark"] .swagger-ui .opblock-description-wrapper p,
  html[data-ta-theme="dark"] .swagger-ui .opblock-external-docs-wrapper p,
  html[data-ta-theme="dark"] .swagger-ui .opblock-title_normal p,
  html[data-ta-theme="dark"] .swagger-ui .opblock-section-header,
  html[data-ta-theme="dark"] .swagger-ui .opblock-section-header h4,
  html[data-ta-theme="dark"] .swagger-ui .opblock-section-header label,
  html[data-ta-theme="dark"] .swagger-ui .tab li,
  html[data-ta-theme="dark"] .swagger-ui .tab li button.tablinks,
  html[data-ta-theme="dark"] .swagger-ui .parameter__name,
  html[data-ta-theme="dark"] .swagger-ui .parameter__type,
  html[data-ta-theme="dark"] .swagger-ui .parameter__deprecated,
  html[data-ta-theme="dark"] .swagger-ui .parameter__in,
  html[data-ta-theme="dark"] .swagger-ui .response-col_status,
  html[data-ta-theme="dark"] .swagger-ui .response-col_description,
  html[data-ta-theme="dark"] .swagger-ui .response-col_links,
  html[data-ta-theme="dark"] .swagger-ui .responses-inner h4,
  html[data-ta-theme="dark"] .swagger-ui .responses-inner h5,
  html[data-ta-theme="dark"] .swagger-ui table thead tr th,
  html[data-ta-theme="dark"] .swagger-ui table thead tr td,
  html[data-ta-theme="dark"] .swagger-ui table tbody tr td,
  html[data-ta-theme="dark"] .swagger-ui section.models,
  html[data-ta-theme="dark"] .swagger-ui section.models h4,
  html[data-ta-theme="dark"] .swagger-ui section.models h4 span,
  html[data-ta-theme="dark"] .swagger-ui section.models h5,
  html[data-ta-theme="dark"] .swagger-ui .model-title,
  html[data-ta-theme="dark"] .swagger-ui .model-title__text,
  html[data-ta-theme="dark"] .swagger-ui .model,
  html[data-ta-theme="dark"] .swagger-ui .model span,
  html[data-ta-theme="dark"] .swagger-ui .prop-type,
  html[data-ta-theme="dark"] .swagger-ui .prop-format,
  html[data-ta-theme="dark"] .swagger-ui .renderedMarkdown p,
  html[data-ta-theme="dark"] .swagger-ui .renderedMarkdown li,
  html[data-ta-theme="dark"] .swagger-ui label,
  html[data-ta-theme="dark"] .swagger-ui .servers-title,
  html[data-ta-theme="dark"] .swagger-ui .btn,
  html[data-ta-theme="dark"] .swagger-ui .dialog-ux .modal-ux,
  html[data-ta-theme="dark"] .swagger-ui .dialog-ux .modal-ux-header h3,
  html[data-ta-theme="dark"] .swagger-ui .dialog-ux .modal-ux-content p,
  html[data-ta-theme="dark"] .swagger-ui .dialog-ux .modal-ux-content h4,
  html[data-ta-theme="dark"] .swagger-ui .scopes h2 {
    color: #f5f5f5 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .info a,
  html[data-ta-theme="dark"] .swagger-ui .renderedMarkdown a {
    color: #69b1ff !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .prop-type {
    color: #91caff !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .opblock-tag,
  html[data-ta-theme="dark"] .swagger-ui table thead tr th,
  html[data-ta-theme="dark"] .swagger-ui table thead tr td,
  html[data-ta-theme="dark"] .swagger-ui table tbody tr td,
  html[data-ta-theme="dark"] .swagger-ui .dialog-ux .modal-ux-header {
    border-color: #303030 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .opblock .opblock-section-header,
  html[data-ta-theme="dark"] .swagger-ui section.models,
  html[data-ta-theme="dark"] .swagger-ui section.models.is-open h4,
  html[data-ta-theme="dark"] .swagger-ui section.models .model-container,
  html[data-ta-theme="dark"] .swagger-ui .model-box,
  html[data-ta-theme="dark"] .swagger-ui .dialog-ux .modal-ux,
  html[data-ta-theme="dark"] .swagger-ui .microlight,
  html[data-ta-theme="dark"] .swagger-ui .opblock-body pre.microlight,
  html[data-ta-theme="dark"] .swagger-ui .highlight-code > .microlight,
  html[data-ta-theme="dark"] .swagger-ui pre {
    background: #1d1d1d !important;
    color: #f0f0f0 !important;
    border-color: #383838 !important;
    box-shadow: none !important;
  }
  html[data-ta-theme="dark"] .swagger-ui select,
  html[data-ta-theme="dark"] .swagger-ui input[type="text"],
  html[data-ta-theme="dark"] .swagger-ui input[type="password"],
  html[data-ta-theme="dark"] .swagger-ui input[type="search"],
  html[data-ta-theme="dark"] .swagger-ui input[type="email"],
  html[data-ta-theme="dark"] .swagger-ui input[type="file"],
  html[data-ta-theme="dark"] .swagger-ui textarea {
    background: #262626 !important;
    color: #f5f5f5 !important;
    border-color: #434343 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .opblock.opblock-get {
    background: rgba(97, 175, 254, 0.12) !important;
    border-color: rgba(97, 175, 254, 0.45) !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .opblock.opblock-post {
    background: rgba(73, 204, 144, 0.12) !important;
    border-color: rgba(73, 204, 144, 0.45) !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .opblock.opblock-put {
    background: rgba(252, 161, 48, 0.12) !important;
    border-color: rgba(252, 161, 48, 0.45) !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .opblock.opblock-delete {
    background: rgba(249, 62, 62, 0.12) !important;
    border-color: rgba(249, 62, 62, 0.45) !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .opblock.opblock-patch {
    background: rgba(80, 227, 194, 0.12) !important;
    border-color: rgba(80, 227, 194, 0.45) !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .btn {
    background: #262626 !important;
    border-color: #434343 !important;
    box-shadow: none !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .btn.authorize {
    background: rgba(73, 204, 144, 0.12) !important;
    color: #73d13d !important;
    border-color: #49aa19 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .btn.authorize svg {
    fill: #73d13d !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .btn.execute {
    background: #1677ff !important;
    border-color: #1677ff !important;
    color: #ffffff !important;
  }
  html[data-ta-theme="dark"] .swagger-ui code,
  html[data-ta-theme="dark"] .swagger-ui .renderedMarkdown code {
    background: #262626 !important;
    color: #ffd666 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui svg,
  html[data-ta-theme="dark"] .swagger-ui .opblock-control-arrow svg,
  html[data-ta-theme="dark"] .swagger-ui .expand-operation svg,
  html[data-ta-theme="dark"] .swagger-ui .models-control svg {
    fill: #e8e8e8 !important;
  }
  html[data-ta-theme="dark"] .swagger-ui .model-toggle::after {
    filter: invert(0.9) !important;
  }
</style>
<script>
(function() {
  function applyTaTheme(mode) {
    document.documentElement.setAttribute("data-ta-theme", mode === "dark" ? "dark" : "light");
  }
  var q = new URLSearchParams(window.location.search).get("theme");
  if (q === "dark" || q === "light") {
    applyTaTheme(q);
  }
  window.addEventListener("message", function(e) {
    if (e.data && e.data.type === "ta-swagger-theme") {
      applyTaTheme(e.data.theme);
    }
  });
})();
</script>
"""


@app.get("/docs", include_in_schema=False, response_class=HTMLResponse)
async def custom_swagger_ui_html(theme: str = Query("light")) -> HTMLResponse:
    resp = get_swagger_ui_html(
        openapi_url=app.openapi_url or "/openapi.json",
        title=f"{app.title} - Swagger UI",
    )
    initial_theme = "dark" if theme == "dark" else "light"
    html_body = resp.body.decode("utf-8")
    html_body = html_body.replace("<html", f'<html data-ta-theme="{initial_theme}"', 1)
    if "</body>" in html_body:
        html_body = html_body.replace("</body>", f"{_SWAGGER_DARK_INJECTION}</body>", 1)
    else:
        html_body += _SWAGGER_DARK_INJECTION
    return HTMLResponse(content=html_body)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    if _db_status.get("state") in ("starting", "error") and settings.is_database_configured:
        try:
            await _initialize_database_if_needed()
        except Exception as exc:
            _db_status["state"] = "error"
            _db_status["detail"] = f"{type(exc).__name__}: {exc}"
    resp: dict[str, str] = {
        "status": "ok",
        "version": APP_VERSION,
        "database": _db_status.get("state", "unknown"),
    }
    if _db_status.get("state") != "ok" and _db_status.get("detail"):
        resp["detail"] = _db_status["detail"]
    return resp


# --- Auth routes -------------------------------------------------------------
# POST /auth/jwt/login   — email + password → JWT
# POST /auth/jwt/logout  — invalidate (client-side discard)
# POST /auth/jwt/refresh — PER-142: silent refresh of a still-valid access
#                          token (own router; fastapi-users 14.x doesn't
#                          provide one). Mounted at the same /auth/jwt
#                          prefix to keep all auth verbs co-located.
app.include_router(
    fastapi_users.get_auth_router(auth_backend),
    prefix="/auth/jwt",
    tags=["auth"],
)
from app.auth.users import refresh_router  # noqa: E402 — local import
app.include_router(refresh_router)

# NO register router — admins create users, not self-registration.

# GET    /users/me
# PATCH  /users/me
# GET    /users/{id}         (superuser)
# PATCH  /users/{id}         (superuser)
# DELETE /users/{id}         (superuser)
app.include_router(
    fastapi_users.get_users_router(UserRead, UserUpdate),
    prefix="/users",
    tags=["users"],
)

# --- Application API ---------------------------------------------------------
app.include_router(runs_api.router)
app.include_router(app_uploads_api.router)
app.include_router(devices_api.public_router)
app.include_router(devices_api.admin_router)
app.include_router(admin_users_api.router)
app.include_router(llm_models_api.admin_router)
app.include_router(llm_models_api.public_router)
app.include_router(module_assignments_api.router)
app.include_router(internal_module_assignments_api.router)
app.include_router(agent_settings_api.router)
app.include_router(byok_api.router)
app.include_router(product_api.router)
app.include_router(profile_api.router)
app.include_router(internal_runs_api.router)
# PER-163: host-services launcher config endpoint
from app.api import internal_chat_model as internal_chat_model_api  # noqa: E402
app.include_router(internal_chat_model_api.router)
# PER-164: dedicated UI-grounder — separate llama-server on :8081
from app.api import internal_grounder as internal_grounder_api  # noqa: E402
app.include_router(internal_grounder_api.router)
app.include_router(hf_models_api.router)
app.include_router(knowledge_api.router)
app.include_router(run_mirror_api.router)
app.include_router(run_mirror_api.internal_router)
app.include_router(runners_api.router)
app.include_router(scenarios_api.router)
app.include_router(scenario_shapes_api.router)
app.include_router(system_prompts_api.admin_router)
app.include_router(system_prompts_api.internal_router)
app.include_router(test_data_api.router)
app.include_router(defects_api.public_router)
app.include_router(defects_api.internal_router)
app.include_router(worker_status_api.public_router)
app.include_router(worker_status_api.internal_router)
app.include_router(assistant_api.router)
app.include_router(roles_api.router)
app.include_router(roles_api.alias_router)
app.include_router(workspaces_api.router)
app.include_router(workspaces_api.admin_router)
app.include_router(notifications_api.router)
app.include_router(notifications_api.inv_router)
app.include_router(attributes_api.attr_router)
app.include_router(attributes_api.val_router)
app.include_router(custom_dicts_api.router)
app.include_router(notif_types_api.types_router)
app.include_router(notif_types_api.ws_router)
app.include_router(reference_api.router)
app.include_router(reference_api.prefs_router)
app.include_router(apps_api.router)
app.include_router(apps_api.ws_apps_router)
app.include_router(help_api.router)
app.include_router(branding_api.router)
app.include_router(release_notes_api.router)
app.include_router(release_notes_api.admin_router)
app.include_router(dashboards_api.router)

# Static file serving for app bundles. Bundle content is public by
# design — it's HTML/JS/CSS designed to run in a sandboxed iframe, no
# different from a Chrome extension's packaged code. The installation
# token (issued to authenticated users only) is what gates API calls,
# not the bundle asset URL itself.
_bundles_root = _Path(settings.app_uploads_dir) / "app-bundles"
_bundles_root.mkdir(parents=True, exist_ok=True)
app.mount(
    "/app-bundles",
    StaticFiles(directory=str(_bundles_root), html=True),
    name="app-bundles",
)

# Branding assets (product logo uploads). Public like /app-bundles —
# images aren't secrets, and the login page needs them before auth.
_branding_root = _Path(settings.app_uploads_dir) / "branding"
_branding_root.mkdir(parents=True, exist_ok=True)
app.mount(
    "/branding-assets",
    StaticFiles(directory=str(_branding_root)),
    name="branding-assets",
)

# User avatars. Also public — same rationale (images, not data) and
# every member in the workspace sees each other's avatars anyway.
_avatars_root = _Path(settings.app_uploads_dir) / "avatars"
_avatars_root.mkdir(parents=True, exist_ok=True)
app.mount(
    "/avatar-assets",
    StaticFiles(directory=str(_avatars_root)),
    name="avatar-assets",
)
app.include_router(run_ws_api.router)
app.include_router(download_ws_api.router)

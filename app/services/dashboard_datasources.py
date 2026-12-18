"""Curated server-side data sources for dashboard widgets.

Every data source has a short code (``runs.by_status``) and a handler
that returns a normalized payload:

    {
      "categories": [...],   # x-axis labels, or pie/donut slice labels
      "series": [            # one or more series — Apex accepts an
        {"name": "Runs",     # array with the "numeric values" shape
         "data": [10, 3, 1]} # for pie/donut (flat numbers) too.
      ],
      "is_tabular": bool,    # if true, frontend renders a Table
      "columns": [...],      # for tabular sources
      "rows": [[...], ...]
    }

Keeping this as a static registry (dict of ``code → async fn``) rather
than a plug-in system is deliberate: data source authors write SQL
that runs inside the application DB, so they can't be sandboxed from
a browser. Widget *presentation* is pluggable via ``widget_type`` and
``chart_options``; *queries* are curated.

Entity prefixes (``runs.*``, ``defects.*``, ``screens.*`` …) double
as group labels in the frontend's datasource dropdown — see
``list_datasource_metadata`` for the grouping rules.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.i18n_content import (
    ROLES_EN,
    localize_datasource_groups_list,
    localize_datasource_metadata_list,
    localize_ref_label,
)
from app.models.run import Run

DatasourcePayload = dict[str, Any]
DatasourceHandler = Callable[
    [AsyncSession, UUID, dict[str, Any]], Awaitable[DatasourcePayload]
]


# ── Registry metadata ────────────────────────────────────────────────────────
# Each entry: code / name / description / kind ("categorical" | "timeseries"
# | "tabular") / group key ("runs" | "defects" | …) / optional params.

_METADATA: list[dict[str, Any]] = [
    # ── Runs ─────────────────────────────────────────────────────────
    {"code": "runs.by_status",           "group": "runs",
     "name": "Запуски по статусам",
     "description": "Количество запусков, сгруппированных по текущему статусу.",
     "kind": "categorical"},
    {"code": "runs.by_mode",             "group": "runs",
     "name": "Запуски по режиму агента",
     "description": "AI / MC / Hybrid — сколько в каждом режиме.",
     "kind": "categorical"},
    {"code": "runs.by_platform",         "group": "runs",
     "name": "Запуски по платформе",
     "description": "iOS vs Android.",
     "kind": "categorical"},
    {"code": "runs.by_device",           "group": "runs",
     "name": "Запуски по устройствам",
     "description": "Топ-N устройств, на которых чаще всего запускали.",
     "kind": "categorical",
     "params": [{"code": "limit", "type": "number", "default": 10}]},
    {"code": "runs.by_bundle",           "group": "runs",
     "name": "Запуски по приложениям",
     "description": "Топ-N bundle_id — какие приложения тестируют больше всего.",
     "kind": "categorical",
     "params": [{"code": "limit", "type": "number", "default": 10}]},
    {"code": "runs.by_day",              "group": "runs",
     "name": "Запуски за последние N дней",
     "description": "Временной ряд: количество запусков в день.",
     "kind": "timeseries",
     "params": [{"code": "days", "type": "number", "default": 14}]},
    {"code": "runs.by_hour_of_day",      "group": "runs",
     "name": "Запуски по часам суток",
     "description": "В какие часы обычно запускают тесты.",
     "kind": "categorical"},
    {"code": "runs.duration_by_day",     "group": "runs",
     "name": "Средняя длительность запусков по дням",
     "description": "Временной ряд: средняя продолжительность (сек) завершённых запусков.",
     "kind": "timeseries",
     "params": [{"code": "days", "type": "number", "default": 14}]},
    {"code": "runs.duration_distribution", "group": "runs",
     "name": "Распределение длительности",
     "description": "Минимум/квартили/максимум длительности завершённых запусков — для графика «ящик с усами».",
     "kind": "categorical"},
    {"code": "runs.success_rate_by_day", "group": "runs",
     "name": "Доля успешных запусков по дням",
     "description": "Процент completed от общего числа, день за днём.",
     "kind": "timeseries",
     "params": [{"code": "days", "type": "number", "default": 14}]},
    {"code": "runs.avg_steps_by_day",    "group": "runs",
     "name": "Среднее количество шагов по дням",
     "description": "Сколько шагов в среднем делает агент в день.",
     "kind": "timeseries",
     "params": [{"code": "days", "type": "number", "default": 14}]},
    {"code": "runs.recent",              "group": "runs",
     "name": "Последние запуски (таблица)",
     "description": "Плоский список последних запусков с коротким набором полей.",
     "kind": "tabular",
     "params": [{"code": "limit", "type": "number", "default": 10}]},
    {"code": "runs.by_day_by_status",    "group": "runs",
     "name": "Запуски по дням × статусам (мультисерия)",
     "description": "Мультисерия: каждый статус — отдельный ряд. Отлично ложится на bar с stacked=true или на mixed.",
     "kind": "timeseries",
     "params": [{"code": "days", "type": "number", "default": 14}]},
    {"code": "runs.by_day_by_mode",      "group": "runs",
     "name": "Запуски по дням × режимам (мультисерия)",
     "description": "Мультисерия по режимам из справочника режимов исследования по дням.",
     "kind": "timeseries",
     "params": [{"code": "days", "type": "number", "default": 14}]},
    {"code": "runs.total_last_n_days",   "group": "runs",
     "name": "Запусков за N дней (KPI)",
     "description": "Скаляр: COUNT за последние N дней + baseline за предыдущие N. "
                    "Оптимизирован для виджетов stat / progress (две точки, не 14).",
     "kind": "categorical",
     "params": [{"code": "days", "type": "number", "default": 7}]},
    {"code": "runs.success_rate_current","group": "runs",
     "name": "Доля успешных запусков (KPI)",
     "description": "Скаляр: % completed от всех за последние N дней + baseline за "
                    "предыдущие N. Подходит для progress-виджета с target=100.",
     "kind": "categorical",
     "params": [{"code": "days", "type": "number", "default": 7}]},

    # ── Defects ─────────────────────────────────────────────────────
    {"code": "defects.by_priority",      "group": "defects",
     "name": "Дефекты по приоритету",
     "description": "Сколько найдено дефектов в разбивке по P0/P1/P2/…",
     "kind": "categorical"},
    {"code": "defects.by_kind",          "group": "defects",
     "name": "Дефекты по типу",
     "description": "Сколько дефектов по типу (crash / validation / …).",
     "kind": "categorical"},
    {"code": "defects.by_day",           "group": "defects",
     "name": "Дефекты по дням",
     "description": "Временной ряд: сколько найдено дефектов в день.",
     "kind": "timeseries",
     "params": [{"code": "days", "type": "number", "default": 14}]},
    {"code": "defects.by_day_by_priority", "group": "defects",
     "name": "Дефекты по дням × приоритетам (мультисерия)",
     "description": "Мультисерия: P0/P1/P2/P3 — отдельные ряды. Подходит для stacked bar.",
     "kind": "timeseries",
     "params": [{"code": "days", "type": "number", "default": 14}]},
    {"code": "defects.active_count",     "group": "defects",
     "name": "Активные дефекты (KPI)",
     "description": "Скаляр: число открытых дефектов за последние N дней + baseline за предыдущие "
                    "(исключая исправленные, отклонённые и ложные срабатывания).",
     "kind": "categorical",
     "params": [{"code": "days", "type": "number", "default": 7}]},
    {"code": "defects.top_screens",      "group": "defects",
     "name": "Экраны с наибольшим числом дефектов",
     "description": "Топ-N экранов, где находят больше всего проблем.",
     "kind": "categorical",
     "params": [{"code": "limit", "type": "number", "default": 10}]},
    {"code": "defects.recent",           "group": "defects",
     "name": "Последние дефекты (таблица)",
     "description": "Плоский список свежих дефектов для быстрого просмотра.",
     "kind": "tabular",
     "params": [{"code": "limit", "type": "number", "default": 10}]},

    # ── Screens ─────────────────────────────────────────────────────
    {"code": "screens.top_by_run",       "group": "screens",
     "name": "Запуски с максимальным числом экранов",
     "description": "Топ-N запусков по количеству уникальных экранов.",
     "kind": "categorical",
     "params": [{"code": "limit", "type": "number", "default": 10}]},
    {"code": "screens.top_by_visits",    "group": "screens",
     "name": "Самые посещаемые экраны",
     "description": "Топ-N экранов по суммарному числу визитов.",
     "kind": "categorical",
     "params": [{"code": "limit", "type": "number", "default": 10}]},

    # ── Edges (transitions) ─────────────────────────────────────────
    {"code": "edges.by_action_type",     "group": "edges",
     "name": "Переходы по типу действия",
     "description": "Сколько кликов, ввода текста, свайпов агент сделал.",
     "kind": "categorical"},
    {"code": "edges.success_ratio",      "group": "edges",
     "name": "Успешность переходов",
     "description": "Сколько переходов success=true против false.",
     "kind": "categorical"},

    # ── Scenarios ───────────────────────────────────────────────────
    {"code": "scenarios.by_active",      "group": "scenarios",
     "name": "Сценарии: активные и отключённые",
     "description": "Сколько активных / отключённых сценариев в пространстве.",
     "kind": "categorical"},
    {"code": "scenarios.recent",         "group": "scenarios",
     "name": "Последние сценарии (таблица)",
     "description": "Список сценариев с датой обновления.",
     "kind": "tabular",
     "params": [{"code": "limit", "type": "number", "default": 10}]},

    # ── Test data ───────────────────────────────────────────────────
    {"code": "test_data.by_category",    "group": "test_data",
     "name": "Тестовые данные по категориям",
     "description": "Сколько записей тестовых данных в каждой категории.",
     "kind": "categorical"},

    # ── Apps (store) ────────────────────────────────────────────────
    {"code": "apps.by_category",         "group": "apps",
     "name": "Приложения магазина по категориям",
     "description": "Распределение приложений каталога по категориям.",
     "kind": "categorical"},
    {"code": "apps.installs_top",        "group": "apps",
     "name": "Самые устанавливаемые приложения",
     "description": "Топ-N приложений по количеству установок в этом пространстве.",
     "kind": "categorical",
     "params": [{"code": "limit", "type": "number", "default": 10}]},
    {"code": "apps.installs_total",      "group": "apps",
     "name": "Установок всего (KPI)",
     "description": "Скаляр: общее число установок приложений в пространстве. "
                    "Без baseline — одна точка для stat-виджета.",
     "kind": "categorical"},

    # ── Users ───────────────────────────────────────────────────────
    {"code": "users.by_role",            "group": "users",
     "name": "Пользователи по ролям",
     "description": "Сколько администраторов / тестировщиков / наблюдателей.",
     "kind": "categorical"},
    {"code": "users.active_count",       "group": "users",
     "name": "Активные пользователи (KPI)",
     "description": "Скаляр: COUNT активных пользователей в пространстве. "
                    "Одна точка — для stat-виджета без baseline.",
     "kind": "categorical"},

    # ── Feedback ────────────────────────────────────────────────────
    {"code": "feedback.by_status",       "group": "feedback",
     "name": "Обращения по статусам",
     "description": "Новые / в работе / закрытые.",
     "kind": "categorical"},
    {"code": "feedback.by_kind",         "group": "feedback",
     "name": "Обращения по типу",
     "description": "Баги / вопросы / предложения / прочее.",
     "kind": "categorical"},
]

# Human labels for each group — shown as the optgroup heading in the
# frontend dropdown. Order here = display order.
GROUPS = [
    ("runs",      "Запуски"),
    ("defects",   "Дефекты"),
    ("screens",   "Экраны"),
    ("edges",     "Переходы"),
    ("scenarios", "Сценарии"),
    ("test_data", "Тестовые данные"),
    ("apps",      "Приложения"),
    ("users",     "Пользователи"),
    ("feedback",  "Обращения"),
]


def list_datasource_metadata(lang: str = "ru") -> list[dict[str, Any]]:
    return localize_datasource_metadata_list([dict(m) for m in _METADATA], lang)


def list_datasource_groups(lang: str = "ru") -> list[dict[str, str]]:
    base = [{"code": code, "name": name} for code, name in GROUPS]
    return localize_datasource_groups_list(base, lang)


def _lang_of(params: dict[str, Any]) -> str:
    return "en" if params.get("_lang") == "en" else "ru"


def _tr(params: dict[str, Any], ru: str, en: str) -> str:
    return en if _lang_of(params) == "en" else ru


# ── Handlers ─────────────────────────────────────────────────────────────────


def _densify(rows, days: int) -> tuple[list[str], dict[str, float]]:
    """Turn ``[(date, value), …]`` into a dict + ensure every day in the
    window is present (zero-filled). Returns (ordered_keys, by_day)."""
    buckets = {r[0].date().isoformat(): float(r[1] or 0) for r in rows}
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out_cats: list[str] = []
    day = cutoff.date()
    today = datetime.now(timezone.utc).date()
    while day <= today:
        out_cats.append(day.isoformat())
        day += timedelta(days=1)
    return out_cats, buckets


# ── Russian fallbacks for raw codes (when reference row is missing) ──────────

_MODE_FALLBACK_RU: dict[str, str] = {
    "ai": "Только AI (LLM на каждом шаге)",
    "hybrid": "Гибрид (PUCT + LLM-приоритеты)",
    "mc": "Монте-Карло (без LLM)",
}

_RUN_STATUS_FALLBACK_RU: dict[str, str] = {
    "completed": "Завершён",
    "failed": "Ошибка",
    "running": "Выполняется",
    "queued": "В очереди",
    "pending": "В очереди",
    "cancelled": "Отменён",
}

_DEFECT_KIND_FALLBACK_RU: dict[str, str] = {
    "crash": "Аварийное завершение",
    "spec_mismatch": "Расхождение со спецификацией",
    "ui": "Дефект интерфейса",
    "layout": "Ошибка вёрстки",
    "validation": "Ошибка валидации",
    "navigation": "Ошибка навигации",
    "network": "Сетевая ошибка",
    "performance": "Производительность",
    "functional": "Функциональная ошибка",
    "other": "Прочее",
}

_ACTION_TYPE_FALLBACK_RU: dict[str, str] = {
    "tap": "Нажатие",
    "click": "Нажатие",
    "input": "Ввод текста",
    "type": "Ввод текста",
    "swipe": "Свайп",
    "scroll": "Прокрутка",
    "long_press": "Долгое нажатие",
    "back": "Назад",
    "wait": "Ожидание",
    "navigate": "Переход",
}

_TEST_DATA_CATEGORY_FALLBACK_RU: dict[str, str] = {
    "auth": "Авторизация",
    "payment": "Платежи",
    "personal": "Персональные данные",
    "general": "Общие",
}

_APP_CATEGORY_FALLBACK_RU: dict[str, str] = {
    "integration": "Интеграции",
    "automation": "Автоматизация",
    "visualization": "Визуализация",
    "utility": "Утилиты",
}

_USER_ROLE_FALLBACK_RU: dict[str, str] = {
    "admin": "Администратор",
    "tester": "Тестировщик",
    "viewer": "Наблюдатель",
}


async def _by_status(session, ws_id, params):
    lang = _lang_of(params)
    sql = text(
        """
        SELECT r.status, rs.name, COUNT(r.id) AS c
        FROM runs r
        LEFT JOIN ref_run_statuses rs ON rs.code = r.status
        WHERE r.workspace_id = :ws
        GROUP BY r.status, rs.name
        ORDER BY r.status
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    return {
        "categories": [
            localize_ref_label(
                "run-statuses",
                code,
                name or _RUN_STATUS_FALLBACK_RU.get(code or "", code or "—"),
                lang,
            )
            for code, name, _ in rows
        ],
        "series": [{"name": _tr(params, "Запуски", "Runs"), "data": [int(c) for _, _, c in rows]}],
    }


async def _by_mode(session, ws_id, params):
    lang = _lang_of(params)
    sql = text(
        """
        SELECT r.mode, rm.name, COUNT(r.id) AS c
        FROM runs r
        LEFT JOIN ref_exploration_modes rm ON rm.code = r.mode
        WHERE r.workspace_id = :ws
        GROUP BY r.mode, rm.name
        ORDER BY c DESC
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    return {
        "categories": [
            localize_ref_label(
                "exploration-modes",
                code,
                name or _MODE_FALLBACK_RU.get(code or "", code or "—"),
                lang,
            )
            for code, name, _ in rows
        ],
        "series": [{"name": _tr(params, "Запуски", "Runs"), "data": [int(c) for _, _, c in rows]}],
    }


async def _by_platform(session, ws_id, params):
    r = await session.execute(
        select(Run.platform, func.count(Run.id))
        .where(Run.workspace_id == ws_id)
        .group_by(Run.platform)
    )
    rows = r.all()
    platform_ru = {"ios": "iOS", "android": "Android", "desktop": "Desktop", "web": "Web"}
    return {
        "categories": [platform_ru.get(p or "", p or "—") for p, _ in rows],
        "series": [{"name": _tr(params, "Запуски", "Runs"), "data": [int(c) for _, c in rows]}],
    }


async def _by_device(session, ws_id, params):
    limit = max(1, min(int(params.get("limit", 10)), 50))
    r = await session.execute(
        select(Run.device_id, func.count(Run.id))
        .where(Run.workspace_id == ws_id)
        .group_by(Run.device_id)
        .order_by(func.count(Run.id).desc())
        .limit(limit)
    )
    rows = r.all()
    return {
        "categories": [str(d or "—") for d, _ in rows],
        "series": [{"name": _tr(params, "Запуски", "Runs"), "data": [int(c) for _, c in rows]}],
    }


async def _by_bundle(session, ws_id, params):
    limit = max(1, min(int(params.get("limit", 10)), 50))
    r = await session.execute(
        select(Run.bundle_id, func.count(Run.id))
        .where(Run.workspace_id == ws_id)
        .group_by(Run.bundle_id)
        .order_by(func.count(Run.id).desc())
        .limit(limit)
    )
    rows = r.all()
    return {
        "categories": [str(b or "—") for b, _ in rows],
        "series": [{"name": _tr(params, "Запуски", "Runs"), "data": [int(c) for _, c in rows]}],
    }


async def _by_day(session, ws_id, params):
    days = int(params.get("days", 14))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sql = text(
        """
        SELECT DATE_TRUNC('day', started_at AT TIME ZONE 'UTC') AS d,
               COUNT(*) AS c
        FROM runs
        WHERE workspace_id = :ws AND started_at >= :cutoff
        GROUP BY d ORDER BY d
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "cutoff": cutoff})).all()
    cats, by = _densify(rows, days)
    return {
        "categories": cats,
        "series": [{"name": _tr(params, "Запуски", "Runs"), "data": [int(by.get(k, 0)) for k in cats]}],
    }


def _densify_multi(
    rows, days: int, series_order: list[str], labels: dict[str, str] | None = None
) -> dict[str, Any]:
    """Zero-fill daily bins for a 2-D ``(date, group, count)`` pivot.

    Returns the standard dashboard payload: ``{categories, series}`` with
    one series per ``group`` in the order given by ``series_order``.
    Unknown groups (not in ``series_order``) are dropped — the caller is
    expected to supply the full allowlist.
    """
    # Bucket → {day_iso → {group → value}}
    buckets: dict[str, dict[str, float]] = {}
    for r in rows:
        day = r[0].date().isoformat()
        group = r[1] or "—"
        buckets.setdefault(day, {})[group] = float(r[2] or 0)

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out_cats: list[str] = []
    day_cur = cutoff.date()
    today = datetime.now(timezone.utc).date()
    while day_cur <= today:
        out_cats.append(day_cur.isoformat())
        day_cur += timedelta(days=1)

    series: list[dict[str, Any]] = []
    for g in series_order:
        data = [int(buckets.get(d, {}).get(g, 0)) for d in out_cats]
        name = (labels or {}).get(g, g)
        series.append({"name": name, "data": data})
    return {"categories": out_cats, "series": series}


def _kpi_two_point(
    name: str, baseline: float | int, current: float | int, lang: str = "ru",
) -> dict[str, Any]:
    """Pack a (baseline, current) pair into the standard
    {categories, series} payload that StatWidget knows how to read."""
    cats = (
        ["Previous period", "Current period"]
        if lang == "en"
        else ["Прошлый период", "Текущий период"]
    )
    return {
        "categories": cats,
        "series": [{"name": name, "data": [int(baseline), int(current)]}],
    }


async def _runs_total_last_n_days(session, ws_id, params):
    days = max(1, min(int(params.get("days", 7)), 90))
    now = datetime.now(timezone.utc)
    cur_from = now - timedelta(days=days)
    prev_from = now - timedelta(days=days * 2)
    sql = text(
        """
        SELECT
          COUNT(*) FILTER (WHERE started_at >= :cur_from) AS cur,
          COUNT(*) FILTER (WHERE started_at >= :prev_from
                           AND started_at <  :cur_from)   AS prev
        FROM runs
        WHERE workspace_id = :ws AND started_at IS NOT NULL
        """
    )
    row = (await session.execute(sql, {
        "ws": str(ws_id), "cur_from": cur_from, "prev_from": prev_from,
    })).first()
    return _kpi_two_point(
        _tr(params, "Запуски", "Runs"), row[1] or 0, row[0] or 0, _lang_of(params)
    )


async def _runs_success_rate_current(session, ws_id, params):
    days = max(1, min(int(params.get("days", 7)), 90))
    now = datetime.now(timezone.utc)
    cur_from = now - timedelta(days=days)
    prev_from = now - timedelta(days=days * 2)
    sql = text(
        """
        WITH cur AS (
          SELECT COUNT(*)::float AS total,
                 COUNT(*) FILTER (WHERE status = 'completed')::float AS ok
          FROM runs
          WHERE workspace_id = :ws AND started_at >= :cur_from
        ),
        prev AS (
          SELECT COUNT(*)::float AS total,
                 COUNT(*) FILTER (WHERE status = 'completed')::float AS ok
          FROM runs
          WHERE workspace_id = :ws
            AND started_at >= :prev_from AND started_at < :cur_from
        )
        SELECT
          CASE WHEN cur.total > 0 THEN ROUND(cur.ok / cur.total * 100) ELSE 0 END AS cur_pct,
          CASE WHEN prev.total > 0 THEN ROUND(prev.ok / prev.total * 100) ELSE 0 END AS prev_pct
        FROM cur, prev
        """
    )
    row = (await session.execute(sql, {
        "ws": str(ws_id), "cur_from": cur_from, "prev_from": prev_from,
    })).first()
    return _kpi_two_point(
        _tr(params, "Успешных, %", "Success rate, %"),
        row[1] or 0,
        row[0] or 0,
        _lang_of(params),
    )


async def _defects_active_count(session, ws_id, params):
    """Count of active (non-closed, non-false-positive) defects created over
    the last N days, with the prior N-day window as baseline."""
    days = max(1, min(int(params.get("days", 7)), 90))
    now = datetime.now(timezone.utc)
    cur_from = now - timedelta(days=days)
    prev_from = now - timedelta(days=days * 2)
    sql = text(
        """
        SELECT
          COUNT(*) FILTER (WHERE d.created_at >= :cur_from) AS cur,
          COUNT(*) FILTER (WHERE d.created_at >= :prev_from
                           AND d.created_at <  :cur_from)   AS prev
        FROM defects d JOIN runs r ON r.id = d.run_id
        WHERE r.workspace_id = :ws
          AND COALESCE(d.status, 'open') NOT IN ('false_positive', 'resolved', 'wont_fix')
        """
    )
    row = (await session.execute(sql, {
        "ws": str(ws_id), "cur_from": cur_from, "prev_from": prev_from,
    })).first()
    return _kpi_two_point(
        _tr(params, "Дефекты", "Defects"), row[1] or 0, row[0] or 0, _lang_of(params)
    )


async def _apps_installs_total(session, ws_id, params):
    """Single-point KPI: total app installations in the workspace."""
    sql = text(
        "SELECT COUNT(*) FROM app_installations WHERE workspace_id = :ws"
    )
    n = (await session.execute(sql, {"ws": str(ws_id)})).scalar() or 0
    return {
        "categories": [_tr(params, "Всего", "Total")],
        "series": [{"name": _tr(params, "Установки", "Installs"), "data": [int(n)]}],
    }


async def _users_active_count(session, ws_id, params):
    """Single-point KPI: active users in the workspace."""
    sql = text(
        """
        SELECT COUNT(DISTINCT u.id)
        FROM users u
        JOIN workspace_members wm ON wm.user_id = u.id
        WHERE wm.workspace_id = :ws AND u.is_active IS TRUE
        """
    )
    n = (await session.execute(sql, {"ws": str(ws_id)})).scalar() or 0
    return {
        "categories": [_tr(params, "Активные", "Active")],
        "series": [{"name": _tr(params, "Пользователи", "Users"), "data": [int(n)]}],
    }


async def _by_day_by_status(session, ws_id, params):
    lang = _lang_of(params)
    days = int(params.get("days", 14))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sql = text(
        """
        SELECT DATE_TRUNC('day', started_at AT TIME ZONE 'UTC') AS d,
               status AS g,
               COUNT(*) AS c
        FROM runs
        WHERE workspace_id = :ws AND started_at >= :cutoff
        GROUP BY d, status ORDER BY d
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "cutoff": cutoff})).all()
    ref_rows = (
        await session.execute(text("SELECT code, name FROM ref_run_statuses"))
    ).all()
    ref_map = {code: name for code, name in ref_rows}
    status_order = ["running", "completed", "failed", "cancelled", "queued", "pending"]
    present_codes = {r[1] for r in rows if r[1]}
    status_order = [
        c for c in status_order
        if c in present_codes or c in ("running", "completed", "failed", "cancelled", "pending")
    ]
    if "queued" in present_codes and "pending" not in present_codes:
        status_order = [c for c in status_order if c != "pending"]
    elif "queued" not in present_codes:
        status_order = [c for c in status_order if c != "queued"]
    status_labels = {
        code: localize_ref_label(
            "run-statuses",
            code,
            ref_map.get(code) or _RUN_STATUS_FALLBACK_RU.get(code, code),
            lang,
        )
        for code in status_order
    }
    return _densify_multi(rows, days, status_order, status_labels)


async def _by_day_by_mode(session, ws_id, params):
    lang = _lang_of(params)
    days = int(params.get("days", 14))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sql = text(
        """
        SELECT DATE_TRUNC('day', started_at AT TIME ZONE 'UTC') AS d,
               COALESCE(mode, '—') AS g,
               COUNT(*) AS c
        FROM runs
        WHERE workspace_id = :ws AND started_at >= :cutoff
        GROUP BY d, mode ORDER BY d
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "cutoff": cutoff})).all()
    ref_rows = (
        await session.execute(text("SELECT code, name FROM ref_exploration_modes"))
    ).all()
    ref_map = {code: name for code, name in ref_rows}
    mode_order = ["ai", "mc", "hybrid", "—"]
    mode_labels = {
        "ai": localize_ref_label("exploration-modes", "ai", ref_map.get("ai") or _MODE_FALLBACK_RU["ai"], lang),
        "mc": localize_ref_label("exploration-modes", "mc", ref_map.get("mc") or _MODE_FALLBACK_RU["mc"], lang),
        "hybrid": localize_ref_label("exploration-modes", "hybrid", ref_map.get("hybrid") or _MODE_FALLBACK_RU["hybrid"], lang),
        "—": _tr(params, "Без режима", "No mode"),
    }
    return _densify_multi(rows, days, mode_order, mode_labels)


async def _by_hour_of_day(session, ws_id, params):
    sql = text(
        """
        SELECT EXTRACT(HOUR FROM started_at AT TIME ZONE 'UTC')::int AS h,
               COUNT(*) AS c
        FROM runs
        WHERE workspace_id = :ws AND started_at IS NOT NULL
        GROUP BY h ORDER BY h
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    by = {int(h): int(c) for h, c in rows}
    return {
        "categories": [f"{h:02d}:00" for h in range(24)],
        "series": [{"name": _tr(params, "Запуски", "Runs"), "data": [by.get(h, 0) for h in range(24)]}],
    }


async def _duration_by_day(session, ws_id, params):
    days = int(params.get("days", 14))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sql = text(
        """
        SELECT DATE_TRUNC('day', started_at AT TIME ZONE 'UTC') AS d,
               AVG(EXTRACT(EPOCH FROM (finished_at - started_at))) AS sec
        FROM runs
        WHERE workspace_id = :ws AND started_at >= :cutoff
          AND finished_at IS NOT NULL
        GROUP BY d ORDER BY d
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "cutoff": cutoff})).all()
    cats, by = _densify(rows, days)
    return {
        "categories": cats,
        "series": [{
            "name": _tr(params, "Секунды", "Seconds"),
            "data": [round(by.get(k, 0), 1) for k in cats],
        }],
    }


async def _duration_distribution(session, ws_id, params):
    """Returns a single boxplot point: [min, q1, median, q3, max]."""
    sql = text(
        """
        SELECT
          MIN(d) AS minv,
          PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY d) AS q1,
          PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY d) AS med,
          PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY d) AS q3,
          MAX(d) AS maxv
        FROM (
          SELECT EXTRACT(EPOCH FROM (finished_at - started_at)) AS d
          FROM runs
          WHERE workspace_id = :ws AND finished_at IS NOT NULL
        ) t
        """
    )
    row = (await session.execute(sql, {"ws": str(ws_id)})).first()
    cat_lbl = _tr(params, "Все запуски", "All runs")
    ser_lbl = _tr(params, "Длительность (сек)", "Duration (s)")
    if not row or row[0] is None:
        return {"categories": [cat_lbl], "series": [{"name": ser_lbl, "data": []}]}
    stats = [round(float(v), 1) for v in row]
    return {
        "categories": [cat_lbl],
        "series": [
            {
                "name": ser_lbl,
                "data": [{"x": cat_lbl, "y": stats}],
            }
        ],
    }


async def _success_rate_by_day(session, ws_id, params):
    days = int(params.get("days", 14))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sql = text(
        """
        SELECT DATE_TRUNC('day', started_at AT TIME ZONE 'UTC') AS d,
               100.0 * COUNT(*) FILTER (WHERE status='completed') / NULLIF(COUNT(*), 0) AS pct
        FROM runs
        WHERE workspace_id = :ws AND started_at >= :cutoff
        GROUP BY d ORDER BY d
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "cutoff": cutoff})).all()
    cats, by = _densify(rows, days)
    return {
        "categories": cats,
        "series": [{"name": _tr(params, "% успешных", "Success rate, %"), "data": [round(by.get(k, 0), 1) for k in cats]}],
    }


async def _avg_steps_by_day(session, ws_id, params):
    days = int(params.get("days", 14))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sql = text(
        """
        SELECT DATE_TRUNC('day', r.started_at AT TIME ZONE 'UTC') AS d,
               AVG(step_counts.c) AS avg_steps
        FROM runs r
        LEFT JOIN LATERAL (
          SELECT COUNT(*) AS c FROM edges e WHERE e.run_id = r.id
        ) step_counts ON TRUE
        WHERE r.workspace_id = :ws AND r.started_at >= :cutoff
        GROUP BY d ORDER BY d
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "cutoff": cutoff})).all()
    cats, by = _densify(rows, days)
    return {
        "categories": cats,
        "series": [{"name": _tr(params, "Среднее шагов", "Avg steps"), "data": [round(by.get(k, 0), 1) for k in cats]}],
    }


async def _runs_recent(session, ws_id, params):
    lang = _lang_of(params)
    limit = max(1, min(int(params.get("limit", 10)), 200))
    sql = text(
        """
        SELECT r.started_at,
               r.status,
               rs.name AS status_name,
               r.mode,
               rm.name AS mode_name,
               r.bundle_id,
               r.finished_at
        FROM runs r
        LEFT JOIN ref_run_statuses rs ON rs.code = r.status
        LEFT JOIN ref_exploration_modes rm ON rm.code = r.mode
        WHERE r.workspace_id = :ws
        ORDER BY r.started_at DESC NULLS LAST
        LIMIT :lim
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "lim": limit})).all()
    return {
        "is_tabular": True,
        "columns": [
            {"code": "started_at", "name": _tr(params, "Начало", "Started")},
            {"code": "status",     "name": _tr(params, "Статус", "Status")},
            {"code": "mode",       "name": _tr(params, "Режим", "Mode")},
            {"code": "bundle_id",  "name": _tr(params, "Приложение", "Application")},
            {"code": "duration",   "name": _tr(params, "Длительность", "Duration (s)")},
        ],
        "rows": [
            [
                row.started_at.isoformat() if row.started_at else None,
                localize_ref_label(
                    "run-statuses",
                    row.status,
                    row.status_name or _RUN_STATUS_FALLBACK_RU.get(row.status or "", row.status or "—"),
                    lang,
                ),
                localize_ref_label(
                    "exploration-modes",
                    row.mode,
                    row.mode_name or _MODE_FALLBACK_RU.get(row.mode or "", row.mode or "—"),
                    lang,
                ),
                row.bundle_id,
                (round((row.finished_at - row.started_at).total_seconds(), 1)
                 if (row.started_at and row.finished_at) else None),
            ]
            for row in rows
        ],
    }


async def _defects_by_priority(session, ws_id, params):
    lang = _lang_of(params)
    sql = text(
        """
        SELECT p.code AS prio_code, p.name AS prio_name, p.sort_order AS prio_order, COUNT(*) AS c
        FROM defects d
        JOIN runs r ON r.id = d.run_id
        JOIN ref_defect_priorities p ON p.id = d.priority_id
        WHERE r.workspace_id = :ws
          AND COALESCE(d.status, 'open') != 'false_positive'
        GROUP BY p.code, p.name, p.sort_order
        ORDER BY p.sort_order
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    return {
        "categories": [
            localize_ref_label("defect-priorities", pcode, str(name or "—"), lang)
            for pcode, name, _so, _c in rows
        ],
        "series": [{"name": _tr(params, "Дефекты", "Defects"), "data": [int(c) for _pc, _n, _so, c in rows]}],
    }


async def _defects_by_kind(session, ws_id, params):
    lang = _lang_of(params)
    sql = text(
        """
        SELECT d.kind, rdk.name AS kind_name, COUNT(*) AS c
        FROM defects d
        JOIN runs r ON r.id = d.run_id
        LEFT JOIN ref_defect_kinds rdk ON rdk.code = d.kind
        WHERE r.workspace_id = :ws
          AND COALESCE(d.status, 'open') != 'false_positive'
        GROUP BY d.kind, rdk.name
        ORDER BY c DESC
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    return {
        "categories": [
            localize_ref_label(
                "defect-kinds",
                k,
                kname or _DEFECT_KIND_FALLBACK_RU.get(k or "", k or "—"),
                lang,
            )
            for k, kname, _ in rows
        ],
        "series": [{"name": _tr(params, "Дефекты", "Defects"), "data": [int(c) for _, _, c in rows]}],
    }


async def _defects_by_day(session, ws_id, params):
    days = int(params.get("days", 14))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sql = text(
        """
        SELECT DATE_TRUNC('day', d.created_at AT TIME ZONE 'UTC') AS day, COUNT(*)
        FROM defects d JOIN runs r ON r.id = d.run_id
        WHERE r.workspace_id = :ws AND d.created_at >= :cutoff
          AND COALESCE(d.status, 'open') != 'false_positive'
        GROUP BY day ORDER BY day
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "cutoff": cutoff})).all()
    cats, by = _densify(rows, days)
    return {
        "categories": cats,
        "series": [{"name": _tr(params, "Дефекты", "Defects"), "data": [int(by.get(k, 0)) for k in cats]}],
    }


async def _defects_by_day_by_priority(session, ws_id, params):
    lang = _lang_of(params)
    days = int(params.get("days", 14))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sql = text(
        """
        SELECT DATE_TRUNC('day', d.created_at AT TIME ZONE 'UTC') AS day,
               p.code AS g,
               COUNT(*) AS c
        FROM defects d
        JOIN runs r ON r.id = d.run_id
        JOIN ref_defect_priorities p ON p.id = d.priority_id
        WHERE r.workspace_id = :ws AND d.created_at >= :cutoff
          AND COALESCE(d.status, 'open') != 'false_positive'
        GROUP BY day, p.code, p.sort_order
        ORDER BY day, p.sort_order
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "cutoff": cutoff})).all()
    ref_rows = (
        await session.execute(
            text(
                "SELECT code, name FROM ref_defect_priorities "
                "WHERE is_active ORDER BY sort_order"
            )
        )
    ).all()
    prio_order = [code for code, _name in ref_rows]
    labels = {
        code: localize_ref_label("defect-priorities", code, name, lang)
        for code, name in ref_rows
    }
    return _densify_multi(rows, days, prio_order, labels)


async def _defects_top_screens(session, ws_id, params):
    limit = max(1, min(int(params.get("limit", 10)), 50))
    sql = text(
        """
        SELECT COALESCE(d.screen_name, '—') AS screen, COUNT(*) AS c
        FROM defects d JOIN runs r ON r.id = d.run_id
        WHERE r.workspace_id = :ws
          AND COALESCE(d.status, 'open') != 'false_positive'
        GROUP BY screen ORDER BY c DESC LIMIT :lim
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "lim": limit})).all()
    return {
        "categories": [str(n) for n, _ in rows],
        "series": [{"name": _tr(params, "Дефекты", "Defects"), "data": [int(c) for _, c in rows]}],
    }


async def _defects_recent(session, ws_id, params):
    lang = _lang_of(params)
    limit = max(1, min(int(params.get("limit", 10)), 200))
    sql = text(
        """
        SELECT d.created_at, p.code, p.name, d.kind, rdk.name AS kind_name, d.title, d.screen_name
        FROM defects d
        JOIN runs r ON r.id = d.run_id
        JOIN ref_defect_priorities p ON p.id = d.priority_id
        LEFT JOIN ref_defect_kinds rdk ON rdk.code = d.kind
        WHERE r.workspace_id = :ws
        ORDER BY d.created_at DESC LIMIT :lim
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "lim": limit})).all()
    return {
        "is_tabular": True,
        "columns": [
            {"code": "created_at", "name": _tr(params, "Когда", "Detected at")},
            {"code": "priority",   "name": _tr(params, "Приоритет", "Priority")},
            {"code": "kind",       "name": _tr(params, "Тип", "Kind")},
            {"code": "title",      "name": _tr(params, "Заголовок", "Title")},
            {"code": "screen",     "name": _tr(params, "Экран", "Screen")},
        ],
        "rows": [
            [
                row[0].isoformat() if row[0] else None,
                localize_ref_label("defect-priorities", row[1], row[2], lang),
                localize_ref_label(
                    "defect-kinds",
                    row[3],
                    row[4] or _DEFECT_KIND_FALLBACK_RU.get(row[3] or "", row[3] or "—"),
                    lang,
                ),
                row[5],
                row[6],
            ]
            for row in rows
        ],
    }


async def _screens_top_by_run(session, ws_id, params):
    limit = max(1, min(int(params.get("limit", 10)), 50))
    run_prefix = _tr(params, "Запуск", "Run")
    ser_name = _tr(params, "Экранов", "Screens")
    if "title" in Run.__table__.columns:
        sql = text(
            """
            SELECT r.id, r.title, COUNT(s.id) AS c
            FROM runs r LEFT JOIN screens s ON s.run_id = r.id
            WHERE r.workspace_id = :ws
            GROUP BY r.id, r.title ORDER BY c DESC LIMIT :lim
            """
        )
        rows = (await session.execute(sql, {"ws": str(ws_id), "lim": limit})).all()
        return {
            "categories": [
                (str(rtitle).strip() if (rtitle and str(rtitle).strip()) else f"{run_prefix} {str(rid)[:8]}")
                for rid, rtitle, _ in rows
            ],
            "series": [{"name": ser_name, "data": [int(c) for _, _, c in rows]}],
        }
    sql = text(
        """
        SELECT r.id, COUNT(s.id) AS c
        FROM runs r LEFT JOIN screens s ON s.run_id = r.id
        WHERE r.workspace_id = :ws
        GROUP BY r.id ORDER BY c DESC LIMIT :lim
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "lim": limit})).all()
    return {
        "categories": [f"{run_prefix} {str(rid)[:8]}" for rid, _ in rows],
        "series": [{"name": ser_name, "data": [int(c) for _, c in rows]}],
    }


async def _screens_top_by_visits(session, ws_id, params):
    limit = max(1, min(int(params.get("limit", 10)), 50))
    sql = text(
        """
        SELECT COALESCE(s.name, '—') AS name, SUM(s.visit_count) AS v
        FROM screens s JOIN runs r ON r.id = s.run_id
        WHERE r.workspace_id = :ws
        GROUP BY name ORDER BY v DESC NULLS LAST LIMIT :lim
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "lim": limit})).all()
    return {
        "categories": [str(n) for n, _ in rows],
        "series": [{"name": _tr(params, "Визитов", "Visits"), "data": [int(v or 0) for _, v in rows]}],
    }


async def _edges_by_action_type(session, ws_id, params):
    lang = _lang_of(params)
    sql = text(
        """
        SELECT e.action_type, rat.name AS action_name, COUNT(*) AS c
        FROM edges e
        JOIN runs r ON r.id = e.run_id
        LEFT JOIN ref_action_types rat ON rat.code = e.action_type
        WHERE r.workspace_id = :ws
        GROUP BY e.action_type, rat.name
        ORDER BY c DESC
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    return {
        "categories": [
            localize_ref_label(
                "action-types",
                a,
                aname or _ACTION_TYPE_FALLBACK_RU.get(a or "", a or "—"),
                lang,
            )
            for a, aname, _ in rows
        ],
        "series": [{"name": _tr(params, "Переходы", "Transitions"), "data": [int(c) for _, _, c in rows]}],
    }


async def _edges_success_ratio(session, ws_id, params):
    sql = text(
        """
        SELECT COALESCE(e.success, false) AS ok, COUNT(*) AS c
        FROM edges e JOIN runs r ON r.id = e.run_id
        WHERE r.workspace_id = :ws
        GROUP BY ok
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    by = {bool(k): int(v) for k, v in rows}
    return {
        "categories": [_tr(params, "Успешные", "Succeeded"), _tr(params, "Неудачные", "Failed")],
        "series": [{"name": _tr(params, "Переходы", "Transitions"), "data": [by.get(True, 0), by.get(False, 0)]}],
    }


async def _scenarios_by_active(session, ws_id, params):
    sql = text(
        """
        SELECT COALESCE(is_active, false) AS active, COUNT(*) AS c
        FROM scenarios WHERE workspace_id = :ws GROUP BY active
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    by = {bool(k): int(v) for k, v in rows}
    return {
        "categories": [_tr(params, "Активные", "Active"), _tr(params, "Отключённые", "Disabled")],
        "series": [{"name": _tr(params, "Сценарии", "Scenarios"), "data": [by.get(True, 0), by.get(False, 0)]}],
    }


async def _scenarios_recent(session, ws_id, params):
    limit = max(1, min(int(params.get("limit", 10)), 200))
    sql = text(
        """
        SELECT title, is_active, COALESCE(updated_at, created_at) AS touched
        FROM scenarios WHERE workspace_id = :ws
        ORDER BY touched DESC NULLS LAST LIMIT :lim
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "lim": limit})).all()
    yes_lbl = _tr(params, "да", "yes")
    no_lbl = _tr(params, "нет", "no")
    return {
        "is_tabular": True,
        "columns": [
            {"code": "title",   "name": _tr(params, "Название", "Title")},
            {"code": "active",  "name": _tr(params, "Активен", "Active")},
            {"code": "touched", "name": _tr(params, "Изменён", "Updated")},
        ],
        "rows": [
            [row[0], yes_lbl if row[1] else no_lbl, row[2].isoformat() if row[2] else None]
            for row in rows
        ],
    }


async def _test_data_by_category(session, ws_id, params):
    lang = _lang_of(params)
    sql = text(
        """
        SELECT td.category, rtd.name AS cat_name, COUNT(*) AS c
        FROM test_data td
        LEFT JOIN ref_test_data_types rtd ON rtd.code = td.category
        WHERE td.workspace_id = :ws
        GROUP BY td.category, rtd.name
        ORDER BY c DESC
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id)})).all()
    return {
        "categories": [
            localize_ref_label(
                "test-data-types",
                cat,
                cname or _TEST_DATA_CATEGORY_FALLBACK_RU.get(cat or "", cat or "—"),
                lang,
            )
            for cat, cname, _ in rows
        ],
        "series": [{"name": _tr(params, "Записи", "Entries"), "data": [int(c) for _, _, c in rows]}],
    }


async def _apps_by_category(session, ws_id, params):
    lang = _lang_of(params)
    sql = text(
        """
        SELECT ap.category, rac.name AS cat_name, COUNT(*) AS c
        FROM app_packages ap
        LEFT JOIN ref_app_categories rac ON rac.code = ap.category
        WHERE ap.approval_status = 'approved'
        GROUP BY ap.category, rac.name
        ORDER BY c DESC
        """
    )
    rows = (await session.execute(sql)).all()
    return {
        "categories": [
            localize_ref_label(
                "app-categories",
                cat,
                cname or _APP_CATEGORY_FALLBACK_RU.get(cat or "", cat or "—"),
                lang,
            )
            for cat, cname, _ in rows
        ],
        "series": [{"name": _tr(params, "Приложений", "Apps"), "data": [int(c) for _, _, c in rows]}],
    }


async def _apps_installs_top(session, ws_id, params):
    limit = max(1, min(int(params.get("limit", 10)), 50))
    sql = text(
        """
        SELECT p.name, COUNT(i.id) AS installs
        FROM app_packages p
        LEFT JOIN app_installations i ON i.app_package_id = p.id
          AND i.workspace_id = :ws
        GROUP BY p.name ORDER BY installs DESC LIMIT :lim
        """
    )
    rows = (await session.execute(sql, {"ws": str(ws_id), "lim": limit})).all()
    return {
        "categories": [str(n) for n, _ in rows],
        "series": [{"name": _tr(params, "Установок", "Installs"), "data": [int(c) for _, c in rows]}],
    }


async def _users_by_role(session, ws_id, params):
    lang = _lang_of(params)
    sql = text(
        """
        SELECT r.code AS role_code, r.name AS role_name, u.role AS legacy_role, COUNT(u.id) AS c
        FROM users u LEFT JOIN roles r ON r.id = u.role_id
        GROUP BY r.code, r.name, u.role ORDER BY c DESC
        """
    )
    rows = (await session.execute(sql)).all()
    merged: dict[str, int] = {}
    for rcode, rname, lrole, cnt in rows:
        eff_code = (rcode or lrole or "").strip().lower()
        if lang == "en" and eff_code in ROLES_EN:
            label = ROLES_EN[eff_code][0]
        else:
            label = rname or _USER_ROLE_FALLBACK_RU.get(lrole or "", lrole or "—")
        merged[label] = merged.get(label, 0) + int(cnt)
    sorted_items = sorted(merged.items(), key=lambda kv: kv[1], reverse=True)
    return {
        "categories": [k for k, _ in sorted_items],
        "series": [{"name": _tr(params, "Пользователи", "Users"), "data": [v for _, v in sorted_items]}],
    }


async def _feedback_by_status(session, ws_id, params):
    lang = _lang_of(params)
    sql = text("SELECT status, COUNT(*) FROM feedback_tickets GROUP BY status")
    rows = (await session.execute(sql)).all()
    status_map = (
        {"new": "New", "in_progress": "In progress", "closed": "Closed"}
        if lang == "en"
        else {"new": "Новые", "in_progress": "В работе", "closed": "Закрытые"}
    )
    return {
        "categories": [status_map.get(s or "", s or "—") for s, _ in rows],
        "series": [{"name": _tr(params, "Обращения", "Tickets"), "data": [int(c) for _, c in rows]}],
    }


async def _feedback_by_kind(session, ws_id, params):
    lang = _lang_of(params)
    sql = text("SELECT kind, COUNT(*) FROM feedback_tickets GROUP BY kind")
    rows = (await session.execute(sql)).all()
    kind_map = (
        {"bug": "Bug", "question": "Question", "proposal": "Proposal", "other": "Other"}
        if lang == "en"
        else {"bug": "Баг", "question": "Вопрос", "proposal": "Предложение", "other": "Другое"}
    )
    return {
        "categories": [kind_map.get(s or "", s or "—") for s, _ in rows],
        "series": [{"name": _tr(params, "Обращения", "Tickets"), "data": [int(c) for _, c in rows]}],
    }


HANDLERS: dict[str, DatasourceHandler] = {
    "runs.by_status":             _by_status,
    "runs.by_mode":               _by_mode,
    "runs.by_platform":           _by_platform,
    "runs.by_device":             _by_device,
    "runs.by_bundle":             _by_bundle,
    "runs.by_day":                _by_day,
    "runs.by_day_by_status":      _by_day_by_status,
    "runs.by_day_by_mode":        _by_day_by_mode,
    "runs.total_last_n_days":     _runs_total_last_n_days,
    "runs.success_rate_current":  _runs_success_rate_current,
    "runs.by_hour_of_day":        _by_hour_of_day,
    "runs.duration_by_day":       _duration_by_day,
    "runs.duration_distribution": _duration_distribution,
    "runs.success_rate_by_day":   _success_rate_by_day,
    "runs.avg_steps_by_day":      _avg_steps_by_day,
    "runs.recent":                _runs_recent,
    "defects.by_priority":        _defects_by_priority,
    "defects.by_kind":            _defects_by_kind,
    "defects.by_day":             _defects_by_day,
    "defects.by_day_by_priority": _defects_by_day_by_priority,
    "defects.active_count":       _defects_active_count,
    "defects.top_screens":        _defects_top_screens,
    "defects.recent":             _defects_recent,
    "screens.top_by_run":         _screens_top_by_run,
    "screens.top_by_visits":      _screens_top_by_visits,
    "edges.by_action_type":       _edges_by_action_type,
    "edges.success_ratio":        _edges_success_ratio,
    "scenarios.by_active":        _scenarios_by_active,
    "scenarios.recent":           _scenarios_recent,
    "test_data.by_category":      _test_data_by_category,
    "apps.by_category":           _apps_by_category,
    "apps.installs_top":          _apps_installs_top,
    "apps.installs_total":        _apps_installs_total,
    "users.by_role":              _users_by_role,
    "users.active_count":         _users_active_count,
    "feedback.by_status":         _feedback_by_status,
    "feedback.by_kind":           _feedback_by_kind,
}


async def resolve(
    code: str,
    workspace_id: UUID,
    params: dict[str, Any] | None,
    session: AsyncSession,
    *,
    lang: str = "ru",
) -> DatasourcePayload:
    handler = HANDLERS.get(code)
    if handler is None:
        return {"categories": [], "series": [{"name": "—", "data": []}]}
    eff_params = dict(params or {})
    eff_params["_lang"] = lang
    try:
        return await handler(session, workspace_id, eff_params)
    except Exception as e:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception(
            "datasource %s failed for ws=%s: %s", code, workspace_id, e
        )
        return {
            "categories": [],
            "series": [{"name": "error" if lang == "en" else "ошибка", "data": []}],
            "error": str(e),
        }

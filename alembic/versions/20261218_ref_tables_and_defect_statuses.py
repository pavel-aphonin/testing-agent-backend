"""Ensure styled reference tables, seed ref_defect_statuses, add is_system & defects.status.

Revision ID: 20261218_ref_defect_statuses
Revises: 20261216_baseline_snapshots
Create Date: 2026-12-18
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20261218_ref_defect_statuses"
down_revision = "20261216_baseline_snapshots"
branch_labels = None
depends_on = None


_STYLED_TABLES_SEEDS: dict[str, list[dict[str, object]]] = {
    "ref_defect_kinds": [
        {
            "code": "functional",
            "name": "Функциональный",
            "color": "#1677ff",
            "description": "Функция работает неверно или не выполняет действие",
            "sort_order": 0,
        },
        {
            "code": "ui",
            "name": "Интерфейс / Вёрстка",
            "color": "#722ed1",
            "description": "Наложение элементов, обрезка текста, сломанный макет",
            "sort_order": 1,
        },
        {
            "code": "validation",
            "name": "Валидация ввода",
            "color": "#fa8c16",
            "description": "Форма принимает некорректные данные или отклоняет валидные",
            "sort_order": 2,
        },
        {
            "code": "navigation",
            "name": "Навигация",
            "color": "#13c2c2",
            "description": "Тупиковый экран, неработающий возврат или неверный переход",
            "sort_order": 3,
        },
        {
            "code": "performance",
            "name": "Производительность",
            "color": "#faad14",
            "description": "Зависание, долгий отклик или бесконечный индикатор загрузки",
            "sort_order": 4,
        },
        {
            "code": "crash",
            "name": "Аварийное завершение",
            "color": "#ff4d4f",
            "description": "Падение приложения или белый экран",
            "sort_order": 5,
        },
        {
            "code": "spec_mismatch",
            "name": "Расхождение со спецификацией",
            "color": "#eb2f96",
            "description": "Поведение противоречит документации из базы знаний",
            "sort_order": 6,
        },
        {
            "code": "infra_noise",
            "name": "Инфраструктурный шум",
            "color": "#8c8c8c",
            "description": "Сетевой сбой стенда или недоступность тестового окружения",
            "sort_order": 7,
        },
    ],
    "ref_exploration_modes": [
        {
            "code": "ai",
            "name": "Только AI (LLM на каждом шаге)",
            "color": "#eb2f96",
            "description": "ИИ-планировщик выбирает и обосновывает каждое действие при поддержке всех 13 ролей",
            "sort_order": 0,
        },
        {
            "code": "hybrid",
            "name": "Гибрид (PUCT + LLM-приоритеты)",
            "color": "#1677ff",
            "description": "ИИ оценивает приоритеты новых экранов, обход ведут PUCT и Go-Explore",
            "sort_order": 1,
        },
        {
            "code": "mc",
            "name": "Монте-Карло (без LLM)",
            "color": "#13c2c2",
            "description": "Быстрый структурный обход графа без вызовов языковых моделей",
            "sort_order": 2,
        },
    ],
    "ref_run_statuses": [
        {
            "code": "pending",
            "name": "В очереди",
            "color": "#8c8c8c",
            "description": "Ожидает свободного воркера",
            "sort_order": 0,
        },
        {
            "code": "running",
            "name": "Выполняется",
            "color": "#1677ff",
            "description": "Агент активно исследует приложение",
            "sort_order": 1,
        },
        {
            "code": "completed",
            "name": "Завершён",
            "color": "#52c41a",
            "description": "Исследование успешно завершено",
            "sort_order": 2,
        },
        {
            "code": "failed",
            "name": "Ошибка",
            "color": "#ff4d4f",
            "description": "Запуск прерван из-за ошибки устройства или стенда",
            "sort_order": 3,
        },
        {
            "code": "cancelled",
            "name": "Отменён",
            "color": "#faad14",
            "description": "Остановлен пользователем",
            "sort_order": 4,
        },
    ],
    "ref_app_statuses": [
        {
            "code": "draft",
            "name": "Черновик",
            "color": "#8c8c8c",
            "description": "Черновик пакета до отправки на модерацию",
            "sort_order": 0,
        },
        {
            "code": "pending",
            "name": "На модерации",
            "color": "#1677ff",
            "description": "Ожидает проверки администратором",
            "sort_order": 1,
        },
        {
            "code": "approved",
            "name": "Опубликовано",
            "color": "#52c41a",
            "description": "Доступно в магазине приложений",
            "sort_order": 2,
        },
        {
            "code": "rejected",
            "name": "Отклонено",
            "color": "#ff4d4f",
            "description": "Возвращено на доработку",
            "sort_order": 3,
        },
    ],
    "ref_llm_providers": [
        {
            "code": "llama_cpp",
            "name": "Локальный llama.cpp (GGUF)",
            "color": "#1677ff",
            "description": "Локальный инференс GGUF-моделей на Metal / CUDA",
            "sort_order": 0,
        },
        {
            "code": "openai_compat",
            "name": "OpenAI-совместимый API",
            "color": "#52c41a",
            "description": "Внешний или корпоративный сервер vLLM / Ollama / LM Studio",
            "sort_order": 1,
        },
        {
            "code": "perception_http",
            "name": "Сервис визуального восприятия",
            "color": "#722ed1",
            "description": "Специализированный HTTP-сервис компьютерного зрения и классификации",
            "sort_order": 2,
        },
    ],
    "ref_defect_statuses": [
        {
            "code": "open",
            "name": "Новый",
            "color": "#1677ff",
            "description": "Дефект обнаружен агентом и ожидает триажа",
            "sort_order": 1,
        },
        {
            "code": "confirmed",
            "name": "Подтверждён",
            "color": "#d42416",
            "description": "Дефект воспроизведён и подтверждён инженером QA",
            "sort_order": 2,
        },
        {
            "code": "in_progress",
            "name": "В работе",
            "color": "#d48806",
            "description": "Передан в разработку на исправление",
            "sort_order": 3,
        },
        {
            "code": "resolved",
            "name": "Исправлен",
            "color": "#237804",
            "description": "Исправление проверено и закрыто",
            "sort_order": 4,
        },
        {
            "code": "false_positive",
            "name": "Ложное срабатывание",
            "color": "#8c8c8c",
            "description": "Не является дефектом приложения",
            "sort_order": 5,
        },
        {
            "code": "wont_fix",
            "name": "Не будет исправлен",
            "color": "#595959",
            "description": "Принято решение не исправлять",
            "sort_order": 6,
        },
    ],
}

_BUILTIN_IS_SYSTEM_CODES: dict[str, tuple[str, ...]] = {
    "ref_defect_priorities": ("urgent", "high", "medium", "low"),
    "ref_defect_severities": ("blocker", "critical", "major", "minor", "trivial"),
    "ref_platforms": ("ios", "android", "desktop", "web"),
    "ref_os_versions": ("ios-18.2", "ios-26.2", "ios-26.4", "android-36", "android-36.1"),
    "ref_device_types": (
        "iphone-17-pro-max",
        "iphone-17-pro",
        "iphone-17",
        "ipad-pro-13",
        "pixel-9-pro-xl",
        "pixel-9",
    ),
}


def _ensure_styled_table_and_seed(bind: sa.Connection, table_name: str, rows: list[dict[str, object]]) -> None:
    bind.execute(
        sa.text(
            f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                code VARCHAR(50) NOT NULL UNIQUE,
                name VARCHAR(120) NOT NULL,
                color VARCHAR(32) NOT NULL DEFAULT '#8c8c8c',
                description TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                is_system BOOLEAN NOT NULL DEFAULT FALSE
            )
            """
        )
    )
    for row in rows:
        bind.execute(
            sa.text(
                f"""
                INSERT INTO {table_name}
                    (id, code, name, color, description, sort_order, is_active, is_system)
                VALUES
                    (gen_random_uuid(), :code, :name, :color, :description, :sort_order, TRUE, TRUE)
                ON CONFLICT (code) DO UPDATE SET is_system = TRUE
                """
            ),
            row,
        )


def upgrade() -> None:
    bind = op.get_bind()

    # a) + b) Ensure all 5 styled reference tables + new ref_defect_statuses exist and are seeded
    for table_name, seed_rows in _STYLED_TABLES_SEEDS.items():
        _ensure_styled_table_and_seed(bind, table_name, seed_rows)

    # c) Add is_system column on remaining ref tables and mark built-in codes
    for table_name, codes in _BUILTIN_IS_SYSTEM_CODES.items():
        bind.execute(
            sa.text(
                f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS is_system BOOLEAN NOT NULL DEFAULT FALSE"
            )
        )
        bind.execute(
            sa.text(f"UPDATE {table_name} SET is_system = TRUE WHERE code = ANY(:codes)"),
            {"codes": list(codes)},
        )

    # d) Add triage status column + index on defects
    bind.execute(
        sa.text(
            "ALTER TABLE defects ADD COLUMN IF NOT EXISTS status VARCHAR(50) NOT NULL DEFAULT 'open'"
        )
    )
    bind.execute(
        sa.text("CREATE INDEX IF NOT EXISTS ix_defects_status ON defects (status)")
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("DROP INDEX IF EXISTS ix_defects_status"))
    bind.execute(sa.text("ALTER TABLE defects DROP COLUMN IF EXISTS status"))
    for table_name in _BUILTIN_IS_SYSTEM_CODES:
        bind.execute(sa.text(f"ALTER TABLE {table_name} DROP COLUMN IF EXISTS is_system"))
    bind.execute(sa.text("DROP TABLE IF EXISTS ref_defect_statuses"))

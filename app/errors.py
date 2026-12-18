"""PER-180: typed error codes + i18n exception handler.

Why this exists
---------------
The codebase grew ~200 ad-hoc ``HTTPException(detail="...")`` calls
mixing ru/en wording and occasionally interpolating model IDs or table
names into the user-visible string. Two problems:

1. Sensitive data (UUIDs from dependency checks, "FK from
   table_x" snippets) leaks into the SPA's toast banner.
2. The UI is bilingual — but the detail strings aren't, so half the
   error toasts are in the wrong language for the operator.

How this fixes it
-----------------
A small catalog of ``ErrorCode`` values, each backed by a ru/en
message template. Endpoints raise ``HTTPException`` with the **code**
as detail, optionally attaching template variables via the
``X-Error-Params`` header. The handler:

    * Reads ``Accept-Language`` (or the override header).
    * Substitutes template variables.
    * Returns ``{"detail": "<localized text>", "code": "...",
      "params": {...}}``.

Backward compat: any HTTPException whose detail is **not** a known
ErrorCode passes through unchanged. So this module ships as
infrastructure + a handful of pilot endpoint migrations; the rest
move over as we touch them.

500 handler
-----------
The same module registers a global handler that maps any uncaught
exception to ``{"detail": "<localized 'something went wrong' text>",
"code": "INTERNAL"}`` so future code paths can't accidentally leak a
stack trace or ORM detail into the response body. The full exception
still hits the logs and (when enabled) Sentry via PER-183's
``LoggingIntegration``.
"""

from __future__ import annotations

import logging
import re
from enum import Enum
from typing import Any, Callable, Mapping

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.i18n_content import pick_request_lang

logger = logging.getLogger(__name__)


class ErrorCode(str, Enum):
    """Stable, machine-readable error identifiers.

    Values are uppercase snake-case strings so they're equally
    comfortable as detail strings, log keys, and frontend i18n keys
    once we get there. New codes are append-only — renaming a code
    breaks any frontend that switched on it.
    """

    # 4xx — workspace lifecycle (pilot, paired with PER-186)
    WORKSPACE_HAS_ACTIVE_RUNS = "WORKSPACE_HAS_ACTIVE_RUNS"

    # 4xx — auth / authorization (pilot)
    NOT_AUTHENTICATED = "NOT_AUTHENTICATED"
    PERMISSION_DENIED = "PERMISSION_DENIED"

    # 4xx — validation
    INVALID_INPUT = "INVALID_INPUT"

    # 5xx — generic fallback (never shown verbatim, used by the
    # unhandled-exception handler to map any Python error to a stable
    # code).
    INTERNAL = "INTERNAL"


# Message templates. Variables in ``{braces}`` are interpolated from
# the ``params`` dict supplied via the ``X-Error-Params`` header (JSON
# encoded) or directly when the endpoint constructs the response.
#
# Default to the Russian copy because the product UI defaults to ru;
# English is the explicit fallback when the operator sets
# ``Accept-Language: en``.
_MESSAGES: dict[ErrorCode, dict[str, str]] = {
    ErrorCode.WORKSPACE_HAS_ACTIVE_RUNS: {
        "ru": (
            "В этом рабочем пространстве ещё выполняются активные запуски ({count}). "
            "Дождитесь их завершения или подтвердите массовую отмену запусков."
        ),
        "en": (
            "This workspace still has {count} active run(s). "
            "Wait for them to finish or retry with "
            "?cancel_runs=true to cancel them all."
        ),
    },
    ErrorCode.NOT_AUTHENTICATED: {
        "ru": "Необходима авторизация.",
        "en": "Authentication required.",
    },
    ErrorCode.PERMISSION_DENIED: {
        "ru": "Недостаточно прав для выполнения операции.",
        "en": "You don't have permission to perform this action.",
    },
    ErrorCode.INVALID_INPUT: {
        "ru": "Введены некорректные данные.",
        "en": "Invalid input.",
    },
    ErrorCode.INTERNAL: {
        "ru": "Внутренняя ошибка. Мы уже знаем о ней.",
        "en": "Internal server error. We've been notified.",
    },
}


# Bidirectional phrase map so framework-default English messages are
# localized to Russian when ``X-Lang`` is ``ru`` (or omitted), and
# Russian endpoint messages are localized to English when ``X-Lang: en``
# is explicitly requested.
_FRAMEWORK_EN_TO_RU: dict[str, str] = {
    "Not authenticated": "Необходима авторизация",
    "Unauthorized": "Необходима авторизация",
    "Forbidden": "Недостаточно прав доступа",
    "Not Found": "Ресурс не найден",
    "Method Not Allowed": "Метод не поддерживается",
}

_RU_TO_EN: dict[str, str] = {
    "Рабочее пространство не найдено": "Workspace not found",
    "Рабочее пространство находится в архиве": "Workspace is archived",
    "Вы не состоите в этом рабочем пространстве": "Not a member of this workspace",
    "Требуется роль владельца или модератора рабочего пространства": "Requires moderator or owner role in workspace",
    "Требуется роль модератора рабочего пространства": "Requires moderator role in workspace",
    "Требуется роль владельца рабочего пространства": "Requires owner role in workspace",
    "Требуется роль участника рабочего пространства": "Requires member role in workspace",
    "Рабочее пространство с таким кодом уже существует": "Workspace code already exists",
    "Родительское рабочее пространство не найдено": "Parent workspace not found",
    "Рабочее пространство не может быть родителем для самого себя": "Workspace cannot be its own parent",
    "Запись не может быть родителем для самой себя": "Cannot be own parent",
    "Роль не может быть родителем для самой себя": "Role cannot be its own parent",
    "Обнаружен цикл в иерархии": "Cycle detected",
    "Обнаружен цикл в иерархии ролей": "Cycle detected in role hierarchy",
    "Пользователь не найден": "User not found",
    "Пользователь уже является участником пространства": "User is already a member",
    "Участник не найден": "Member not found",
    "Нельзя удалить единственного владельца. Сначала передайте права владельца другому участнику.": "Cannot remove the last owner. Transfer ownership first.",
    "Роль не найдена": "Role not found",
    "Пользователь с таким адресом эл. почты уже существует": "A user with this email already exists",
    "Нельзя деактивировать собственную учётную запись": "Cannot deactivate yourself",
    "Нельзя удалить собственную учётную запись": "Cannot delete yourself",
    "Текущий пароль введён неверно": "Current password is incorrect",
    "Этот адрес эл. почты уже используется другой учётной записью": "This email is already taken by another account",
    "Запись не найдена": "Not found",
    "Запись с таким кодом уже существует": "Record with this code already exists",
    "Системные записи нельзя удалить": "System records cannot be deleted",
    "Код системной записи нельзя изменить": "System record code cannot be modified",
    "Признак системной записи нельзя изменить": "System record flag cannot be modified",
    "Запуск не найден": "Run not found",
    "Исходный запуск не найден": "Source run not found",
    "Базовый запуск для сравнения не найден": "Baseline run not found",
    "Нет доступа к этому запуску": "Not your run",
    "Нет доступа к базовому запуску": "Not your baseline run",
    "Переход не найден": "Edge not found",
    "Экран не найден": "Screen not found",
    "Скриншот не найден": "Screenshot not found",
    "Скриншот не был сохранён": "Screenshot not captured",
    "Файл скриншота отсутствует": "Screenshot file missing",
    "Сборка приложения не найдена. Сначала загрузите файл сборки.": "App upload not found. Upload the app first.",
    "Конфигурация устройства не найдена": "Device configuration not found",
    "Выбранная конфигурация устройства отключена": "This device configuration is disabled",
    "Выбранная модель LLM не найдена": "Selected LLM model not found",
    "Выбранная модель LLM отключена": "Selected LLM model is not active",
    "Выбранная модель LLM отключена. Выберите другую модель.": "Selected LLM model is disabled. Pick another.",
    "Модель не найдена": "Model not found",
    "Модель LLM не найдена": "LLM model not found",
    "Модель с таким названием уже существует": "A model with this name already exists",
    "Сценарий не найден": "Scenario not found",
    "Фигура сценария не найдена": "Shape not found",
    "Системный промпт не найден": "System prompt not found",
    "Запись тестовых данных не найдена": "Test data entry not found",
    "Документ не найден": "Document not found",
    "Приложение не найдено": "Package not found",
    "Установка приложения не найдена": "Installation not found",
    "Версия приложения не найдена": "Version not found",
    "Файл не найден": "File not found",
    "Атрибут не найден": "Attribute not found",
    "Атрибут с таким кодом уже существует": "Attribute with this code already exists",
    "Системные атрибуты нельзя удалить": "System attributes cannot be deleted",
    "Значение атрибута не найдено": "Value not found",
    "Справочник не найден": "Dictionary not found",
    "Элемент справочника не найден": "Item not found",
    "Тип уведомления не найден": "Notification type not found",
    "Системные типы уведомлений нельзя удалить": "System notification types cannot be deleted",
    "Уведомление не найдено": "Notification not found",
    "Приглашение не найдено": "Invitation not found",
    "Приглашаемый пользователь не найден": "Invitee not found",
    "Это приглашение предназначено другому пользователю": "Not your invitation",
    "Активное приглашение уже отправлено этому пользователю": "Pending invitation already exists",
    "Слепок сессии не найден": "Session snapshot not found",
    "Недостаточно прав": "Permission denied",
    "Граф сценария невалиден": "Scenario graph is invalid",
    "Дефект не найден": "Defect not found",
    "Имя файла не указано": "Filename is required",
    "Недопустимое имя файла": "Invalid filename",
    "Недопустимое имя файла: управляющие символы или разделители пути": "Invalid filename: control characters or path separators are not allowed",
    "Недопустимое имя файла: выход за пределы каталога загрузок": "Invalid filename: path traversal is not allowed",
    "В архиве не найден пакет .app с Info.plist. Для сборок iOS Simulator упакуйте каталог .app напрямую в ZIP.": "No .app bundle with Info.plist found inside the archive. For iOS Simulator builds, zip the .app directory directly.",
    "Ожидается ZIP-архив": "A ZIP archive is required",
    "Укажите рабочее пространство-владельца": "Owner workspace is required",
    "Приложение с таким кодом уже существует и принадлежит другому пользователю": "An app with this code already exists and belongs to another user",
    "Только владелец приложения может отправить его на модерацию": "Only the app owner can submit it for moderation",
    "Нет прав на удаление": "You do not have permission to delete this resource",
    "Пакет приложения недоступен": "App bundle is unavailable",
    "Недопустимый путь внутри пакета приложения": "Invalid path inside app bundle",
    "Только владелец или модератор могут менять состав приложений": "Only workspace owners or moderators can manage installed apps",
    "Установка не найдена в этом пространстве": "App installation not found in this workspace",
    "Приложение недоступно для установки": "App is not available for installation",
    "Это приватное приложение недоступно в данном пространстве": "This private app is not available in this workspace",
    "Приложение уже установлено": "App is already installed",
    "У приложения нет подходящих версий": "No compatible versions available for this app",
    "Приложение отключено": "App installation is disabled",
    "Версия установленного приложения отсутствует в БД": "Installed app version is missing from the database",
    "Несоответствие идентификатора установки приложения": "App installation ID mismatch",
    "Не заполнены jira_url / api_email / api_token": "Missing required Jira settings (jira_url / api_email / api_token)",
    "Не все настройки Jira заполнены": "Jira integration settings are incomplete",
    "Не заполнены api_url / api_token": "Missing required API settings (api_url / api_token)",
    "Модель вернула пустой ответ": "The language model returned an empty response",
    "Родительский атрибут не найден": "Parent attribute not found",
    "Для перечисляемого атрибута укажите список значений или справочник": "Provide an option list or dictionary for an enum attribute",
    "Доступ к этому справочнику ограничен": "Access to this dictionary is restricted",
    "Нет прав на редактирование этого справочника": "You do not have permission to edit this dictionary",
    "Справочник с таким кодом уже существует в этом пространстве": "A dictionary with this code already exists in this workspace",
    "Родительская группа не найдена в этом пространстве": "Parent group not found in this workspace",
    "Родительская группа не найдена": "Parent group not found",
    "Родительская группа ролей не найдена": "Parent role group not found",
    "Линейный справочник не поддерживает группы и вложенность": "Flat dictionaries do not support groups or nesting",
    "Линейный справочник не поддерживает вложенность": "Flat dictionaries do not support nesting",
    "Родительский элемент не найден в этом справочнике": "Parent item not found in this dictionary",
    "Дашборд не найден": "Dashboard not found",
    "Нет доступа к этому дашборду": "You do not have access to this dashboard",
    "Нет прав на редактирование этого дашборда": "You do not have permission to edit this dashboard",
    "Название системного дашборда наследуется от названия пространства": "System dashboard name is inherited from the workspace name",
    "Системный дашборд нельзя удалить": "System dashboards cannot be deleted",
    "Удалить дашборд может только его автор": "Only the author can delete this dashboard",
    "Виджет не найден": "Widget not found",
    "Нет прав на редактирование": "You do not have permission to edit",
    "Нет доступа": "Access denied",
    "Шаблон не найден": "Widget template not found",
    "Удалить шаблон может только автор": "Only the author can delete this template",
    "Шаблон принадлежит другому рабочему пространству": "Template belongs to another workspace",
    "Доступ к системному дашборду регулируется ролями": "System dashboard access is governed by workspace roles",
    "Только автор может выдавать доступ": "Only the author can grant access",
    "Пользователь не состоит в рабочем пространстве этого дашборда": "User is not a member of this dashboard's workspace",
    "Только автор может отзывать доступ": "Only the author can revoke access",
    "Только модератор пространства может публиковать пакеты": "Only workspace moderators can publish widget packages",
    "Код пакета уже занят в этом пространстве": "Package code is already in use in this workspace",
    "Пакет не найден": "Package not found",
    "Менять пакет может только автор или модератор": "Only the author or a workspace moderator can modify this package",
    "Удалить пакет может только автор или модератор": "Only the author or a workspace moderator can delete this package",
    "Публиковать пакет может только автор или модератор": "Only the author or a workspace moderator can publish this package",
    "Менять порядок пакетов может только модератор": "Only workspace moderators can reorder packages",
    "Ни один воркер ещё не передал список доступных симуляторов. Убедитесь, что хост-воркер запущен.": "No worker has reported available simulators yet. Make sure the host worker is running.",
    "Статья не найдена": "Help article not found",
    "Обращение не найдено": "Feedback ticket not found",
    "Не удалось выполнить поиск на HuggingFace": "Failed to search Hugging Face",
    "Ошибка обращения к API HuggingFace": "Error communicating with Hugging Face API",
    "Файлы mmproj-* являются проекторами зрения, а не самостоятельными моделями. Выберите основной файл .gguf и укажите mmproj отдельно.": "mmproj-* files are vision projectors rather than standalone models. Select the main .gguf weight file and configure mmproj separately.",
    "Содержимое документа пусто после разбиения на фрагменты": "Document content is empty after chunking",
    "Файл не содержит текста": "Uploaded file contains no extractable text",
    "Не удалось разбить текст на фрагменты": "Failed to split document text into chunks",
    "Сервис эмбеддингов вернул некорректное количество векторов": "Embedding service returned an unexpected vector count",
    "Документ пуст после повторного разбиения на фрагменты": "Document is empty after re-chunking",
    "Нельзя назначить отключённую модель — сначала включите её.": "Cannot assign a disabled model — enable it first.",
    "Тип уведомления с таким кодом уже существует": "A notification type with this code already exists",
    "Поддерживаются PNG, JPG, WebP, GIF": "Supported formats: PNG, JPG, WebP, GIF",
    "Поддерживаются только PNG/JPG/GIF/WebP/SVG": "Supported formats: PNG, JPG, GIF, WebP, SVG",
    "Логотип не задан": "Logo is not configured",
    "Файл логотипа отсутствует": "Logo file is missing",
    "В списке сортировки указаны несуществующие записи": "Reorder list contains non-existent record IDs",
    "Не указан идентификатор типа действия": "Action type ID is required",
    "Некорректный идентификатор типа действия": "Invalid action type ID",
    "Заметка не найдена": "Release note not found",
    "Роль с таким названием или кодом уже существует": "A role with this name or code already exists",
    "Системные роли нельзя удалить. Вместо этого можно изменить список их прав.": "System roles cannot be deleted. Adjust their permissions instead.",
    "Нельзя удалить роль, пока она назначена пользователям. Сначала переназначьте им другую роль.": "Cannot delete a role while it is assigned to users. Reassign affected users first.",
    "Трансляция экрана симулятора недоступна. Либо запуск сейчас не исполняется на хост-воркере, либо сервис SimMirror не запущен.": "Live simulator mirror is unavailable. Either the run is not currently executing on a host worker, or SimMirror is not running.",
    "Снимок экрана симулятора недоступен": "Simulator screenshot is unavailable",
    "Указанные переходы должны принадлежать этому запуску и образовывать связную цепочку": "Specified transitions must belong to this run and form a connected path",
    "У исходного запуска отсутствует сборка приложения — укажите новую сборку": "Source run has no application build — upload or select a build",
    "Не удалось определить конфигурацию устройства — выберите устройство явно.": "Could not determine device configuration — select a device explicitly.",
    "Целевой экран недостижим из начального состояния в графе этого запуска.": "Target screen is unreachable from the initial state in this run's graph.",
    "Встроенные фигуры нельзя удалить (доступно только редактирование).": "Built-in shapes cannot be deleted (only editing is permitted).",
    "Сначала отключите сценарий — активный сценарий удалить нельзя, чтобы не оборвать запуски.": "Disable the scenario first — active scenarios cannot be deleted.",
    "В тексте должны присутствовать все обязательные плейсхолдеры — без них воркер не сможет подставить значения на исполнении.": "Prompt content must include all required placeholders so the worker can substitute values at runtime.",
    "Недействительный токен установки приложения": "Invalid app installation token",
    "Требуется токен установки приложения": "App installation token required",
}

_FIELD_RU_TO_EN = {
    "код": "code",
    "категория": "category",
    "геометрия": "geometry",
}

_WS_ROLE_WORD_RU_TO_EN = {
    "владельца": "owner",
    "модератора": "moderator",
    "участника": "member",
}

_INVITE_STATE_RU_TO_EN = {
    "принято": "accepted",
    "отклонено": "declined",
    "отозвано": "revoked",
}

_RU_PATTERNS_TO_EN: list[tuple[re.Pattern[str], Callable[[re.Match[str]], str]]] = [
    (
        re.compile(r"^Недостаточно прав доступа \((.+)\)$"),
        lambda m: f"Insufficient permissions ({m.group(1)})",
    ),
    (
        re.compile(r"^Недостаточно прав для отмены запуска \((.+)\)$"),
        lambda m: f"Insufficient permissions to cancel run ({m.group(1)})",
    ),
    (
        re.compile(r"^Недостаточно прав для удаления запуска \((.+)\)$"),
        lambda m: f"Insufficient permissions to delete run ({m.group(1)})",
    ),
    (
        re.compile(r"^У вас нет прав на загрузку приложений в магазин \(требуется (.+)\)$"),
        lambda m: f"Insufficient permissions to upload apps (requires {m.group(1)})",
    ),
    (
        re.compile(r"^Неподдерживаемый формат файла «(.+)»\. Допустимые форматы: (.+)$"),
        lambda m: f"Unsupported file format '{m.group(1)}'. Allowed formats: {m.group(2)}",
    ),
    (
        re.compile(r"^Файл слишком большой \((.+)\)$"),
        lambda m: f"File is too large ({m.group(1).replace('МБ', 'MB').replace('макс.', 'max')})",
    ),
    (
        re.compile(r"^Файл больше (.+)$"),
        lambda m: f"File exceeds maximum size of {m.group(1).replace('МБ', 'MB')}",
    ),
    (
        re.compile(r"^HTML слишком большой \((\d+) байт\); максимум (\d+)$"),
        lambda m: f"HTML source is too large ({m.group(1)} bytes); maximum is {m.group(2)} bytes",
    ),
    (
        re.compile(r"^Не удалось прочитать загружаемый файл: (.+)$"),
        lambda m: f"Failed to read uploaded file: {m.group(1)}",
    ),
    (
        re.compile(r"^Не удалось обработать файл сборки: (.+)$"),
        lambda m: f"Failed to process build archive: {m.group(1)}",
    ),
    (
        re.compile(r"^Версия (.+) уже загружена для этого приложения$"),
        lambda m: f"Version {m.group(1)} has already been uploaded for this app",
    ),
    (
        re.compile(r"^Нельзя отправить на модерацию в статусе (.+)$"),
        lambda m: f"Cannot submit for moderation while in status '{m.group(1)}'",
    ),
    (
        re.compile(r"^Не хватает прав для установки: (.+)$"),
        lambda m: f"Missing permissions required for installation: {m.group(1)}",
    ),
    (
        re.compile(r"^Требуется роль в пространстве: (.+)$"),
        lambda m: f"Required workspace role: {m.group(1)}",
    ),
    (
        re.compile(r"^Требуется роль (\S+) рабочего пространства$"),
        lambda m: f"Requires {_WS_ROLE_WORD_RU_TO_EN.get(m.group(1), m.group(1))} role in workspace",
    ),
    (
        re.compile(r"^(Jira|AlfaGen|SSE|LLM) недоступ(?:ен|на): (.+)$"),
        lambda m: f"{m.group(1)} service unavailable: {m.group(2)}",
    ),
    (
        re.compile(r"^Атрибут «(.+)» обязателен для заполнения$"),
        lambda m: f"Attribute '{m.group(1)}' is required",
    ),
    (
        re.compile(r"^Несоответствие типа: ожидается (.+)$"),
        lambda m: f"Type mismatch: expected {m.group(1)}",
    ),
    (
        re.compile(r"^Запись не найдена или принадлежит другому пространству: (.+)$"),
        lambda m: f"Record not found or belongs to another workspace: {m.group(1)}",
    ),
    (
        re.compile(r"^Репозиторий HuggingFace не найден: (.+)$"),
        lambda m: f"Hugging Face repository not found: {m.group(1)}",
    ),
    (
        re.compile(r"^Сервис эмбеддингов вернул (\d+) векторов вместо (\d+)$"),
        lambda m: f"Embedding service returned {m.group(1)} vectors instead of {m.group(2)}",
    ),
    (
        re.compile(r"^Роль модуля (.+) не инициализирована в базе данных\..*$"),
        lambda m: f"Module role {m.group(1)} is not initialized in the database. Run database migrations.",
    ),
    (
        re.compile(r"^Модель «(.+)» не поддерживает роль (.+)\. Поддерживаемые роли: (.+)$"),
        lambda m: f"Model '{m.group(1)}' does not support role {m.group(2)}. Supported roles: {m.group(3)}",
    ),
    (
        re.compile(r"^Приглашение уже (.+)$"),
        lambda m: f"Invitation is already {_INVITE_STATE_RU_TO_EN.get(m.group(1), m.group(1))}",
    ),
    (
        re.compile(r"^Нельзя удалить категорию — её используют приложения: (.+?)\. Сначала .+$"),
        lambda m: f"Cannot delete category because it is used by apps: {m.group(1)}. Reassign or remove those apps first.",
    ),
    (
        re.compile(r"^Заметка о версии (.+) уже существует$"),
        lambda m: f"Release note for version {m.group(1)} already exists",
    ),
    (
        re.compile(r"^Неизвестные коды прав доступа: (.+)$"),
        lambda m: f"Unknown permission codes: {m.group(1)}",
    ),
    (
        re.compile(r"^Неизвестный статус дефекта: (.+)$"),
        lambda m: f"Unknown defect status: {m.group(1)}",
    ),
    (
        re.compile(r"^Сервис трансляции SimMirror вернул код (\d+)$"),
        lambda m: f"SimMirror streaming service returned HTTP {m.group(1)}",
    ),
    (
        re.compile(r"^Фигура с кодом «(.+)» уже существует$"),
        lambda m: f"Shape with code '{m.group(1)}' already exists",
    ),
    (
        re.compile(r"^Поле «(.+)» заблокировано для встроенных фигур\..*$"),
        lambda m: f"Field '{_FIELD_RU_TO_EN.get(m.group(1), m.group(1))}' is locked on built-in shapes. Create a custom shape with a new code instead.",
    ),
    (
        re.compile(r"^В сценарии используются ключи тестовых данных, которых нет в этом пространстве: (.+)$"),
        lambda m: f"Scenario references test data keys missing in this workspace: {m.group(1)}",
    ),
    (
        re.compile(r"^Сценарий используется в активных прогонах: (.+)$"),
        lambda m: f"Scenario is currently used by active runs: {m.group(1)}",
    ),
    (
        re.compile(r"^Достигнут лимит участников пространства: (\d+)$"),
        lambda m: f"Workspace member limit reached: {m.group(1)}",
    ),
]


def _translate_ru_to_en(text: str) -> str:
    direct = _RU_TO_EN.get(text)
    if direct is not None:
        return direct
    for pattern, repl in _RU_PATTERNS_TO_EN:
        m = pattern.match(text)
        if m is not None:
            return repl(m)
    return text


def _localize_detail(detail: Any, lang: str) -> Any:
    """Localize string or ``{"code": ..., "message": ...}`` detail payloads."""
    if isinstance(detail, str):
        if lang == "ru":
            return _FRAMEWORK_EN_TO_RU.get(detail, detail)
        if lang == "en":
            return _translate_ru_to_en(detail)
        return detail
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        msg = detail["message"]
        translated = (
            _FRAMEWORK_EN_TO_RU.get(msg, msg)
            if lang == "ru"
            else _translate_ru_to_en(msg)
        )
        if translated != msg:
            return {**detail, "message": translated}
    return detail


def _pick_language(request: Request) -> str:
    """Pick language from ``X-Lang`` or ``Accept-Language`` header, defaulting to ``"ru"``."""
    return pick_request_lang(request)


def _render(code: ErrorCode, lang: str, params: Mapping[str, Any] | None) -> str:
    template = _MESSAGES.get(code, _MESSAGES[ErrorCode.INTERNAL]).get(lang)
    if template is None:
        template = _MESSAGES[ErrorCode.INTERNAL]["ru"]
    if not params:
        return template
    try:
        return template.format(**params)
    except (KeyError, IndexError, ValueError) as exc:
        # A missing param shouldn't break the response — log so the
        # dev notices, but still ship the raw template so the UI
        # gets *something*.
        logger.warning(
            "errors._render: missing params for %s (lang=%s): %s",
            code,
            lang,
            exc,
        )
        return template


def _is_known_code(detail: Any) -> ErrorCode | None:
    """Recognise either an ``ErrorCode`` member or its string value."""
    if isinstance(detail, ErrorCode):
        return detail
    if isinstance(detail, str):
        try:
            return ErrorCode(detail)
        except ValueError:
            return None
    return None


async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Wrap FastAPI's default HTTPException handler with code translation.

    The handler is registered for ``HTTPException`` (covers both
    Starlette's and FastAPI's variants since FastAPI's inherits).
    """
    lang = _pick_language(request)
    code = _is_known_code(exc.detail)
    if code is None:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": _localize_detail(exc.detail, lang)},
            headers=getattr(exc, "headers", None) or {},
        )
    params: dict[str, Any] = {}
    # Endpoints attach template params via the ``X-Error-Params``
    # header so the handler can interpolate without parsing the
    # response body. Bad JSON in the header is ignored — the
    # template's default rendering still happens.
    raw_params = None
    if exc.headers:
        for hk, hv in exc.headers.items():
            if hk.lower() == "x-error-params":
                raw_params = hv
                break
    if raw_params:
        import json
        try:
            parsed = json.loads(raw_params)
            if isinstance(parsed, dict):
                params = parsed
        except (json.JSONDecodeError, TypeError):
            pass

    text = _render(code, lang, params)
    # Strip our own header from what we send back — the client doesn't
    # need to see the raw params again.
    response_headers = dict(exc.headers or {})
    response_headers.pop("x-error-params", None)
    response_headers.pop("X-Error-Params", None)

    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": text,
            "code": code.value,
            "params": params or None,
        },
        headers=response_headers,
    )


async def _validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Map Pydantic validation errors to ``INVALID_INPUT`` so the
    client surfaces a localized banner instead of raw Pydantic JSON.

    The raw ``errors()`` list is still attached under ``params`` so the
    UI can highlight per-field issues when it knows how. Migrated
    forms read the field path from there; unmigrated forms show just
    the localized headline and remain functional.
    """
    lang = _pick_language(request)
    text = _render(ErrorCode.INVALID_INPUT, lang, None)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "detail": text,
            "code": ErrorCode.INVALID_INPUT.value,
            "params": {"errors": exc.errors()},
        },
    )


async def _unhandled_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Catch-all for anything that isn't an HTTPException.

    The full traceback hits the logger (and Sentry, via PER-183's
    LoggingIntegration). The client only sees a stable, localized
    ``INTERNAL`` code — never the exception type, never the
    message, never a stack trace.
    """
    logger.exception(
        "Unhandled exception at %s %s: %s",
        request.method,
        request.url.path,
        exc,
    )
    lang = _pick_language(request)
    text = _render(ErrorCode.INTERNAL, lang, None)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "detail": text,
            "code": ErrorCode.INTERNAL.value,
            "params": None,
        },
    )


def register_error_handlers(app: FastAPI) -> None:
    """Wire the three handlers into the FastAPI app.

    Idempotent in practice — FastAPI's ``add_exception_handler`` is
    last-write-wins, so re-calling on hot reload replaces with the
    same function. Tests can opt out by simply not calling this.
    """
    app.add_exception_handler(HTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)


def with_params(**params: Any) -> dict[str, str]:
    """Build the ``headers=`` dict for an HTTPException so the handler
    can interpolate template variables.

    Example:
        raise HTTPException(
            status_code=409,
            detail=ErrorCode.WORKSPACE_HAS_ACTIVE_RUNS,
            headers=with_params(count=active),
        )

    Returns a single-entry dict ``{"X-Error-Params": "<json>"}``;
    callers can ``| with_params(...)`` it into an existing headers
    dict if they're already setting headers (uncommon).
    """
    import json
    return {"X-Error-Params": json.dumps(params, default=str)}

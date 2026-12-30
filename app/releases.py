"""Bilingual releases since 0.17.5. Keep newest first, one record per version."""

import re
from datetime import UTC, datetime

RELEASES = [
    {
        "version": "0.17.6",
        "released_at": datetime(2026, 12, 30, 16, 11, tzinfo=UTC),
        "ru": {
            "title": "Быстрее открываются вход и список запусков",
            "excerpt": "Браузер раньше начинает загружать интерфейс и скачивает меньше файлов.",
            "body_md": (
                "- На странице входа и в дашборде больше не требуется загружать библиотеку графов.\n"
                "- Справочники для нового запуска загружаются при открытии формы.\n"
                "- Сервер загружает инструменты миграции только при необходимости. "
                "Для медленных запросов теперь видно время обработки до отправки заголовков."
            ),
        },
        "en": {
            "title": "Faster sign-in and run history",
            "excerpt": "The browser starts loading the interface earlier and downloads fewer files.",
            "body_md": (
                "- Sign-in and the dashboard no longer load the graph library.\n"
                "- The new run form fetches its additional reference data when you open it.\n"
                "- The server loads migration tools only when needed. "
                "Slow request logs now show how long it took to prepare response headers."
            ),
        },
    },
    {
        "version": "0.17.5",
        "released_at": datetime(2026, 12, 30, 16, 0, tzinfo=UTC),
        "ru": {
            "title": "Быстрее открывается дашборд",
            "excerpt": "Для открытия обзора команды требуется меньше запросов к серверу.",
            "body_md": (
                "- Обзор команды загружается параллельно с настройками дашборда.\n"
                "- Боковое меню получает номер версии вместе со счётчиком обновлений. "
                "Полная история загружается при открытии раздела «Что нового?».\n"
                "- Счётчик уведомлений обновляется как прежде. Список и категории "
                "загружаются при нажатии на колокольчик."
            ),
        },
        "en": {
            "title": "Faster dashboard loading",
            "excerpt": "Opening the team overview now takes fewer server requests.",
            "body_md": (
                "- The team overview loads alongside dashboard settings.\n"
                "- The sidebar fetches the version number along with the unread release count. "
                "The full history loads when you open What’s New.\n"
                "- The notification count stays up to date. The list and categories "
                "load when you select the bell."
            ),
        },
    },
]


def version_key(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", value):
        raise ValueError(f"Invalid release version {value!r}")
    return tuple(map(int, value.split(".")))


def validate_copy(lang: str, fields: dict) -> None:
    for key, minimum in (("title", 3), ("excerpt", 3), ("body_md", 10)):
        value = (fields.get(key) or "").strip()
        russian = re.search("[А-Яа-яЁё]", value)
        if (
            len(value) < minimum
            or (key == "title" and len(value) > 200)
            or (lang == "ru" and not russian)
            or (lang == "en" and (russian or not re.search("[A-Za-z]", value)))
            or value.lower() in {"todo", "tbd", "placeholder", "заглушка"}
        ):
            raise ValueError(f"Missing or invalid {lang}.{key}")


def validate_history(version: str, history: list[dict]) -> None:
    if not history or history[0]["version"] != version:
        raise ValueError("The latest bilingual release must match pyproject.toml")
    previous = None
    for entry in history:
        key = version_key(entry["version"])
        if previous and (
            key >= version_key(previous["version"])
            or entry["released_at"] >= previous["released_at"]
        ):
            raise ValueError("Release versions and dates must be strictly descending")
        for lang in ("ru", "en"):
            validate_copy(lang, entry.get(lang, {}))
            if any(entry[lang] == older[lang] for older in history if older is not entry):
                raise ValueError(f"Duplicate {lang} release notes")
        previous = entry

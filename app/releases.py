"""Bilingual releases since 0.17.5. Keep newest first, one record per version."""

import re
from datetime import UTC, datetime

RELEASES = [
    {
        "version": "0.17.16",
        "released_at": datetime(2026, 12, 30, 21, 9, tzinfo=UTC),
        "ru": {
            "title": "Повторное открытие без лишнего ожидания",
            "excerpt": "Страница входа и дашборд быстрее открываются повторно на медленном соединении.",
            "body_md": (
                '- Браузер может повторно использовать общую оболочку страницы в течение минуты. Данные аккаунта в неё не входят.\n'
                '- Российский сервер проверяет обновление страницы в фоне.'
            ),
        },
        "en": {
            "title": "Less waiting when reopening pages",
            "excerpt": "The sign-in page and dashboard reopen faster on slow connections.",
            "body_md": (
                '- The browser can reuse the shared page shell for one minute. It contains no account data.\n'
                '- The Russian server checks for page updates in the background.'
            ),
        },
    },
    {
        "version": "0.17.15",
        "released_at": datetime(2026, 12, 30, 20, 40, tzinfo=UTC),
        "ru": {
            "title": "Закрытие окон клавишей Escape",
            "excerpt": "Первое нажатие Escape закрывает открытое окно, даже если подсказка ещё исчезает.",
            "body_md": (
                '- Исправили закрытие панели ИИ-помощника во время загрузки.\n'
                '- Исправили отмену выхода из аккаунта сразу после открытия окна.'
            ),
        },
        "en": {
            "title": "Closing dialogs with Escape",
            "excerpt": "Escape now closes the open dialog on the first press, even while a tooltip is fading out.",
            "body_md": (
                '- Fixed closing the AI assistant while it loads.\n'
                '- Fixed cancelling sign-out immediately after opening the confirmation dialog.'
            ),
        },
    },
    {
        "version": "0.17.14",
        "released_at": datetime(2026, 12, 30, 20, 34, tzinfo=UTC),
        "ru": {
            "title": "Плавнее меню и поиск",
            "excerpt": "Боковое меню плавнее сворачивается и раскрывается в Safari.",
            "body_md": (
                '- Сохранили всплывающие подсказки и упростили отрисовку их теней.\n'
                '- Выбранный раздел сразу подсвечивается, пока загружается страница. В поиске стало меньше лишних перерисовок.'
            ),
        },
        "en": {
            "title": "Smoother navigation and search",
            "excerpt": "The sidebar expands and collapses more smoothly in Safari.",
            "body_md": (
                '- Kept tooltips and simplified how their shadows are drawn.\n'
                '- The selected section is highlighted while its page loads. Search now avoids unnecessary redraws.'
            ),
        },
    },
    {
        "version": "0.17.13",
        "released_at": datetime(2026, 12, 30, 20, 10, tzinfo=UTC),
        "ru": {
            "title": "Стабильнее вход во встроенных браузерах",
            "excerpt": "Устранена лишняя перезагрузка страницы при переходах в WebKit.",
            "body_md": (
                '- Прерывание загрузки диагностики больше не отменяет переход.\n'
                '- При сбое загрузки меню темы можно сменить тему без потери введённых данных.'
            ),
        },
        "en": {
            "title": "More reliable sign-in in embedded browsers",
            "excerpt": "Fixed an unwanted page reload during WebKit navigation.",
            "body_md": (
                '- Cancelling a diagnostics download no longer interrupts navigation.\n'
                '- If the theme menu cannot load, you can still switch themes without losing form input.'
            ),
        },
    },
    {
        "version": "0.17.12",
        "released_at": datetime(2026, 12, 30, 20, 1, tzinfo=UTC),
        "ru": {
            "title": "Быстрее открывается форма входа",
            "excerpt": "Для входа больше не нужно загружать весь интерфейс кабинета.",
            "body_md": (
                '- Меню выбора темы загружается при первом обращении. Форма доступна до загрузки диагностики.\n'
                '- При смене версии сохраняются скрипты и стили предыдущей сборки для уже открытых страниц.'
            ),
        },
        "en": {
            "title": "Faster sign-in page",
            "excerpt": "The sign-in form can open before the full workspace loads.",
            "body_md": (
                '- The theme menu loads on demand. The form is available before diagnostics finish loading.\n'
                '- The previous release’s scripts and styles remain available to open tabs during an update.'
            ),
        },
    },
    {
        "version": "0.17.11",
        "released_at": datetime(2026, 12, 30, 19, 43, tzinfo=UTC),
        "ru": {
            "title": "Диагностика загрузки страницы",
            "excerpt": "Причину задержки можно уточнить даже при зависании до запуска приложения.",
            "body_md": (
                '- Фиксируем ошибки и превышение восьми секунд ожидания на стартовой заставке.\n'
                '- При открытии страницы измеряем время загрузки самого медленного ресурса без передачи его адреса.'
            ),
        },
        "en": {
            "title": "Page startup diagnostics",
            "excerpt": "Investigate delays even when the application stalls before it starts.",
            "body_md": (
                '- Report startup failures and waits exceeding eight seconds on the splash screen.\n'
                '- Measure the slowest startup resource without sending its address.'
            ),
        },
    },
    {
        "version": "0.17.10",
        "released_at": datetime(2026, 12, 30, 19, 28, tzinfo=UTC),
        "ru": {
            "title": "Трассировка и активная аудитория",
            "excerpt": "Системные администраторы видят активные аккаунты и возвраты через 1, 7 и 30 дней.",
            "body_md": (
                '- В метриках добавлены долгие задачи браузера и соединения WebSocket.\n'
                '- Запросы браузера и сервера можно сопоставить по идентификатору трассировки.\n'
                '- Администраторы получают уведомления об ошибках API и повторяющихся задержках.'
            ),
        },
        "en": {
            "title": "Tracing and active accounts",
            "excerpt": "System administrators can review account activity and returns after 1, 7 and 30 days.",
            "body_md": (
                '- Metrics cover browser long tasks and WebSocket connections.\n'
                '- Match browser requests to server profiles by trace ID.\n'
                '- Administrators receive alerts for API failures and repeated slow responses.'
            ),
        },
    },
    {
        "version": "0.17.9",
        "released_at": datetime(2026, 12, 30, 19, 8, tzinfo=UTC),
        "ru": {
            "title": "Скорость интерфейса и диагностика API",
            "excerpt": "В метриках продукта появились графики активности, скорости страниц и ответов API.",
            "body_md": (
                "- В настройках можно сравнить посещаемость разделов, входы и запуски за выбранный период.\n"
                "- Для запросов видны коды ответа, число измерений, перцентили и максимальное время.\n"
                "- Ошибки браузера и сервера отправляются в отдельные проекты Sentry без текста форм и ключей."
            ),
        },
        "en": {
            "title": "Interface speed and API diagnostics",
            "excerpt": "Product metrics now chart activity, page performance and API responses.",
            "body_md": (
                "- Compare section views, sign-ins and runs for the selected period in Settings.\n"
                "- Review status codes, sample counts, percentiles and peak response times.\n"
                "- Browser and server errors go to separate Sentry projects without form contents or keys."
            ),
        },
    },
    {
        "version": "0.17.8",
        "released_at": datetime(2026, 12, 30, 17, 4, tzinfo=UTC),
        "ru": {
            "title": "Метрики продукта и диагностика ошибок",
            "excerpt": "Системный администратор может посмотреть сводку по входам, запускам и результатам.",
            "body_md": (
                "- В настройках появилась сводка за сегодня, 7 и 30 дней.\n"
                "- Действия в интерфейсе и ответы сервера учитываются отдельно. "
                "Счётчики не содержат идентификаторов пользователей.\n"
                "- Для диагностики ошибок сайта и сервера можно подключить Sentry."
            ),
        },
        "en": {
            "title": "Product metrics and error diagnostics",
            "excerpt": "System administrators can review sign-ins, runs and results.",
            "body_md": (
                "- Settings now includes a summary for today, 7 days or 30 days.\n"
                "- Interface actions and server responses are counted separately. "
                "The counters contain no user identifiers.\n"
                "- Sentry can be configured to diagnose web and server errors."
            ),
        },
    },
    {
        "version": "0.17.7",
        "released_at": datetime(2026, 12, 30, 16, 35, tzinfo=UTC),
        "ru": {
            "title": "Быстрый старт и повторная загрузка страницы входа",
            "excerpt": "Форма входа загружает меньше кода и помогает восстановить соединение.",
            "body_md": (
                "- Компоненты рабочего пространства загружаются отдельно от формы входа.\n"
                "- Если загрузка затянулась, можно повторить попытку или открыть ссылку из Telegram "
                "во внешнем браузере.\n"
                "- Статические файлы приложения для России доступны через Selectel."
            ),
        },
        "en": {
            "title": "Faster startup and sign-in recovery",
            "excerpt": "The sign-in page downloads less code and helps you recover on a slow connection.",
            "body_md": (
                "- Workspace components load separately from the sign-in form.\n"
                "- If loading stalls, retry or open the link from Telegram in your browser.\n"
                "- Static web assets are available through Selectel in Russia."
            ),
        },
    },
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

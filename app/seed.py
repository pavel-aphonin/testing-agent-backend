"""Seed script: on first startup, create the initial admin and (used to)
pre-install Gemma 4 E4B + Qwen 3.5 35B-A3B.

PER-192 (PER-175 Phase 1A): the seed list is now empty. The 12-module
architecture replaces those two monolithic models with a roster of
specialized small models (Planner/Grounder/Memory/Safety/Ambiguity/…)
that operators pick via the admin UI and ModuleAssignment table
(see PER-193). The agent is intentionally dev-only and non-functional
until that migration completes — `seed_initial_models()` therefore
seeds nothing and just logs a hint.
"""

import os

from fastapi_users.exceptions import UserAlreadyExists
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from sqlalchemy import func, select, text

from app.auth.users import UserManager
from app.config import settings
from app.db import async_session_maker
from app.llm_swap import regenerate_swap_config
from app.models.llm_model import LLMModel
from app.models.role import Role
from app.models.user import User
from app.schemas.user import UserCreate


# PER-192: emptied for the 12-module migration. Historical entries
# (Gemma 4 E4B, Qwen 3.5 35B-A3B) are preserved in git history and
# in the data-migration script (alembic 20260527_per192_*) so they
# can be reinstated by an operator if the rollout has to be reverted.
#
# The new roster (Planner=GUI-Owl-1.5-4B, Grounder=UI-TARS-1.5-7B,
# Safety=Llama-Guard-3-1B, Memory=Qwen3-Embedding-0.6B,
# Ambiguity=Qwen3-4B-Instruct-2507, etc.) is *not* seeded — operators
# download via the HF browser and assign per-role via the
# ModuleAssignment table (PER-193). Pre-seeding would defeat the
# whole point of the "operator picks per role" UI.
INITIAL_MODELS: list[dict] = []


REF_DEFECT_KINDS_SEED: list[dict[str, str]] = [
    {"code": "crash", "name": "Аварийное завершение"},
    {"code": "spec_mismatch", "name": "Расхождение со спецификацией"},
    {"code": "ui", "name": "Дефект интерфейса"},
    {"code": "validation", "name": "Ошибка валидации"},
    {"code": "navigation", "name": "Ошибка навигации"},
]

REF_DEFECT_STATUSES_SEED: list[dict[str, object]] = [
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
]


async def seed_ref_defect_kinds() -> None:
    """Ensure formal Russian labels in ``ref_defect_kinds`` and seed ``ref_defect_statuses`` on startup."""
    from app.models.reference import RefDefectStatus

    async with async_session_maker() as session:
        try:
            await session.execute(
                text(
                    "UPDATE ref_defect_kinds "
                    "SET name = :new_name "
                    "WHERE name = :old_name"
                ),
                {
                    "new_name": "Расхождение со спецификацией",
                    "old_name": "Расхождение со спекой",
                },
            )
            for row in REF_DEFECT_STATUSES_SEED:
                existing = (
                    await session.execute(
                        select(RefDefectStatus).where(
                            RefDefectStatus.code == str(row["code"])
                        )
                    )
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        RefDefectStatus(
                            code=str(row["code"]),
                            name=str(row["name"]),
                            color=str(row["color"]),
                            description=str(row["description"]),
                            sort_order=int(row["sort_order"]),
                            is_active=True,
                            is_system=True,
                        )
                    )
                elif not existing.is_system:
                    existing.is_system = True
            await session.execute(
                text(
                    "UPDATE ref_exploration_modes SET name = :name, description = :desc WHERE code = :code"
                ),
                [
                    {
                        "code": "ai",
                        "name": "Только AI",
                        "desc": "Искусственный интеллект осмысленно выбирает и проверяет каждый шаг, как живой тестировщик",
                    },
                    {
                        "code": "hybrid",
                        "name": "Гибридный",
                        "desc": "Сочетает умные подсказки ИИ с быстрым автоматическим обходом разделов приложения",
                    },
                    {
                        "code": "mc",
                        "name": "Быстрый обход",
                        "desc": "Быстрый автоматический обход доступных экранов и кнопок без вызовов ИИ",
                    },
                ],
            )
            await session.commit()
        except Exception as exc:  # noqa: BLE001
            await session.rollback()
            print(f"[seed] Skipped ref_defect_kinds/statuses seed update: {exc}")


async def _ensure_default_workspace(admin_user_id) -> None:
    """Create a default active workspace + owner membership on brand-new deployments."""
    from app.models.workspace import Workspace, WorkspaceMember, WsRole

    async with async_session_maker() as session:
        ws_count = int(
            (
                await session.execute(
                    select(func.count(Workspace.id)).where(
                        Workspace.is_group.is_(False)
                    )
                )
            ).scalar_one_or_none()
            or 0
        )
        if ws_count > 0:
            return

        ws = Workspace(
            code="mobile-qa",
            name="Команда QA",
            description="Основное рабочее пространство мобильного ИИ-тестирования",
            is_archived=False,
            is_group=False,
            created_by_user_id=admin_user_id,
        )
        session.add(ws)
        await session.flush()
        session.add(
            WorkspaceMember(
                workspace_id=ws.id,
                user_id=admin_user_id,
                role=WsRole.OWNER.value,
            )
        )
        await session.commit()
        print(f"[seed] Created default workspace '{ws.name}' ({ws.id})")


async def seed_initial_admin() -> None:
    """Create the first admin if the users table is empty (or sync bootstrap
    admin password on single-user serverless setups) and ensure a default workspace."""
    await seed_ref_defect_kinds()

    target_email = settings.initial_admin_email.strip()
    admin_user_id = None

    async with async_session_maker() as session:
        user_db = SQLAlchemyUserDatabase(session, User)
        user_manager = UserManager(user_db)

        existing_admin = (
            await session.execute(
                select(User).where(
                    func.lower(User.email) == target_email.lower()
                )
            )
        ).scalar_one_or_none()

        total_users = int(
            (
                await session.execute(select(func.count(User.id)))
            ).scalar_one_or_none()
            or 0
        )

        if existing_admin is not None:
            admin_user_id = existing_admin.id
            changed = False
            if not existing_admin.is_active or not existing_admin.is_superuser or not existing_admin.is_verified:
                existing_admin.is_active = True
                existing_admin.is_superuser = True
                existing_admin.is_verified = True
                changed = True

            if existing_admin.role_id is None:
                role_obj = (
                    await session.execute(
                        select(Role).where(Role.code == "admin")
                    )
                ).scalar_one_or_none()
                if role_obj is not None:
                    existing_admin.role_id = role_obj.id
                    changed = True

            force_sync = os.environ.get("SYNC_INITIAL_ADMIN_PASSWORD", "").strip().lower() in (
                "1",
                "true",
                "yes",
            )
            # Applying a schema migration must never reset an existing password.
            if force_sync:
                verified, updated_hash = user_manager.password_helper.verify_and_update(
                    settings.initial_admin_password,
                    existing_admin.hashed_password,
                )
                if not verified:
                    existing_admin.hashed_password = user_manager.password_helper.hash(
                        settings.initial_admin_password
                    )
                    changed = True
                    print(f"[seed] Synced bootstrap password for admin: {existing_admin.email}")
                elif updated_hash:
                    existing_admin.hashed_password = updated_hash
                    changed = True

            if changed:
                await session.commit()
        elif total_users == 0:
            try:
                user = await user_manager.create(
                    UserCreate(
                        email=target_email,
                        password=settings.initial_admin_password,
                        is_superuser=True,
                        is_verified=True,
                        role="admin",
                        must_change_password=False,
                    )
                )
                admin_user_id = user.id
                role_obj = (
                    await session.execute(
                        select(Role).where(Role.code == "admin")
                    )
                ).scalar_one_or_none()
                if role_obj is not None:
                    user_obj = (
                        await session.execute(
                            select(User).where(User.id == user.id)
                        )
                    ).scalar_one()
                    user_obj.role_id = role_obj.id
                    await session.commit()
                print(f"[seed] Created initial admin: {user.email}")
            except UserAlreadyExists:
                print(f"[seed] Admin {target_email} already exists.")
        else:
            first_super = (
                await session.execute(
                    select(User.id).order_by(User.is_superuser.desc()).limit(1)
                )
            ).scalar_one_or_none()
            admin_user_id = first_super

    if admin_user_id is not None:
        await _ensure_default_workspace(admin_user_id)


async def seed_demo_apps() -> None:
    """Pack and register every bundle in app/seed_apps/ as an approved
    public app. Idempotent — skips apps that already exist."""
    import io
    import json as _json
    import zipfile
    from datetime import datetime, timezone
    from pathlib import Path

    from app.models.app_package import (
        AppApprovalStatus,
        AppPackage,
        AppPackageVersion,
    )
    from app.services.app_bundle import extract_and_validate

    apps_root = Path(__file__).parent / "seed_apps"
    if not apps_root.exists():
        return

    async with async_session_maker() as session:
        for seed_dir in sorted(apps_root.iterdir()):
            if not seed_dir.is_dir() or not (seed_dir / "manifest.json").exists():
                continue

            # Peek at the manifest to check uniqueness before doing work.
            try:
                manifest_raw = _json.loads((seed_dir / "manifest.json").read_text())
                code = manifest_raw.get("code")
            except Exception:  # noqa: BLE001
                continue
            if not code:
                continue

            q = await session.execute(select(AppPackage).where(AppPackage.code == code))
            existing_pkg = q.scalar_one_or_none()

            # Skip only if a version row with the manifest's version
            # already exists — allows bumping the version in seed_apps
            # to publish an upgrade.
            manifest_version = manifest_raw.get("version")
            if existing_pkg and manifest_version:
                from app.models.app_package import AppPackageVersion as _V
                vq = await session.execute(
                    select(_V).where(
                        _V.app_package_id == existing_pkg.id,
                        _V.version == manifest_version,
                    )
                )
                existing_ver = vq.scalar_one_or_none()
                if existing_ver is not None:
                    target_dir = (
                        Path(settings.app_uploads_dir)
                        / "app-bundles"
                        / code
                        / str(manifest_version)
                    )
                    target_manifest = target_dir / "manifest.json"
                    missing_logo = (
                        (seed_dir / "logo.png").exists()
                        and not (target_dir / "logo.png").exists()
                    )
                    missing_cover = (
                        (seed_dir / "cover.jpg").exists()
                        and not (target_dir / "cover.jpg").exists()
                    )
                    if target_manifest.exists() and not missing_logo and not missing_cover:
                        if not existing_ver.changelog and manifest_raw.get("changelog"):
                            existing_ver.changelog = manifest_raw.get("changelog")
                            await session.commit()
                        continue  # this exact version already seeded and bundle exists on disk

                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                        for path in seed_dir.rglob("*"):
                            if path.is_file():
                                zf.write(path, path.relative_to(seed_dir).as_posix())
                    zip_bytes = buf.getvalue()
                    try:
                        extracted = extract_and_validate(zip_bytes)
                    except Exception as exc:  # noqa: BLE001
                        print(f"[seed] {code} disk bundle recovery failed: {exc}")
                        continue

                    uploads_root = Path(settings.app_uploads_dir)
                    dirty = False
                    if extracted.logo_relpath and (
                        not existing_pkg.logo_path
                        or not (uploads_root / existing_pkg.logo_path).exists()
                    ):
                        existing_pkg.logo_path = extracted.logo_relpath
                        dirty = True
                    if extracted.cover_relpath and (
                        not existing_pkg.cover_path
                        or not (uploads_root / existing_pkg.cover_path).exists()
                    ):
                        existing_pkg.cover_path = extracted.cover_relpath
                        dirty = True
                    if extracted.bundle_relpath and not existing_ver.bundle_path:
                        existing_ver.bundle_path = extracted.bundle_relpath
                        dirty = True
                    if dirty:
                        await session.commit()
                    print(
                        f"[seed] Restored missing disk bundle: {existing_pkg.name} "
                        f"v{manifest_version}"
                    )
                    continue

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for path in seed_dir.rglob("*"):
                    if path.is_file():
                        zf.write(path, path.relative_to(seed_dir).as_posix())
            zip_bytes = buf.getvalue()

            try:
                extracted = extract_and_validate(zip_bytes)
            except Exception as exc:  # noqa: BLE001
                print(f"[seed] {code} extract failed: {exc}")
                continue

            if existing_pkg:
                # Upgrade path: same code, new version. Update metadata.
                existing_pkg.name = extracted.manifest.name
                existing_pkg.description = extracted.manifest.description
                existing_pkg.category = extracted.manifest.category
                existing_pkg.author = extracted.manifest.author
                if extracted.logo_relpath:
                    existing_pkg.logo_path = extracted.logo_relpath
                if extracted.cover_relpath:
                    existing_pkg.cover_path = extracted.cover_relpath
                pkg = existing_pkg
            else:
                pkg = AppPackage(
                    code=extracted.manifest.code,
                    name=extracted.manifest.name,
                    description=extracted.manifest.description,
                    category=extracted.manifest.category,
                    author=extracted.manifest.author,
                    logo_path=extracted.logo_relpath,
                    cover_path=extracted.cover_relpath,
                    is_public=True,
                    approval_status=AppApprovalStatus.APPROVED.value,
                    approved_at=datetime.now(timezone.utc),
                )
                session.add(pkg)
            await session.flush()
            version = AppPackageVersion(
                app_package_id=pkg.id,
                version=extracted.manifest.version,
                manifest=extracted.manifest.model_dump(),
                bundle_path=extracted.bundle_relpath,
                size_bytes=extracted.size_bytes,
                changelog=extracted.manifest.changelog,
            )
            session.add(version)
            await session.commit()
            print(f"[seed] Registered app: {pkg.name} v{version.version}")


async def seed_help_articles() -> None:
    """Seed a small initial set of help articles so the portal isn't empty.

    Idempotent — skip an article whose slug already exists. We also do
    NOT update existing rows on re-seed (content can be edited in the DB
    after launch and we don't want to clobber those edits). To push a
    rewrite, bump the slug.
    """
    from app.models.help import HelpArticle, HelpArticleSection as S

    seeds = [
        {
            "slug": "welcome",
            "section": S.GETTING_STARTED.value,
            "sort_order": 0,
            "title": "Знакомство с Марковом",
            "excerpt": "Что умеет платформа и с чего начать первый запуск.",
            "body_md": (
                "**Марков** — платформа автоматического исследования мобильных приложений.\n\n"
                "С чего начать:\n\n"
                "1. Создайте рабочее пространство или присоединитесь к существующему.\n"
                "2. Перейдите в раздел **Запуски** и нажмите **Новый запуск**.\n"
                "3. Загрузите сборку приложения (`.app.zip`, `.ipa`, `.apk`).\n"
                "4. Выберите устройство и режим работы агента.\n"
                "5. Нажмите **Запустить** — агент сам пройдётся по экранам.\n\n"
                "Остальные статьи в этом разделе помогут освоить инструмент глубже."
            ),
        },
        {
            "slug": "roles",
            "section": S.GETTING_STARTED.value,
            "sort_order": 1,
            "title": "Роли и права доступа",
            "excerpt": "Администратор, тестировщик, наблюдатель — кому что доступно.",
            "body_md": (
                "В системе три базовые роли, плюс можно создать свои.\n\n"
                "- **Администратор** — полный доступ, в том числе к пользователям, моделям, устройствам.\n"
                "- **Тестировщик** — создание и запуск исследований, сценарии, тестовые данные.\n"
                "- **Наблюдатель** — только чтение результатов.\n\n"
                "Управление ролями — в разделе **Пользователи → Роли** (только для администратора)."
            ),
        },
        {
            "slug": "new-run",
            "section": S.RUNS.value,
            "sort_order": 0,
            "title": "Как запустить исследование",
            "excerpt": "Подробный разбор окна создания запуска.",
            "body_md": (
                "Нажмите **Новый запуск** в разделе **Запуски**.\n\n"
                "### Что заполнить\n"
                "1. **Сборка** — `.app.zip` / `.ipa` для iOS или `.apk` для Android.\n"
                "2. **Устройство** — из списка, который поддерживает администратор.\n"
                "3. **Режим агента** — AI / MC / Hybrid (Hybrid — по умолчанию).\n"
                "4. **Максимум шагов** — сколько экранов агент обойдёт прежде, чем остановиться.\n\n"
                "### Дополнительно\n"
                "- **Сценарии** — можно включить и выбрать те, что нужно пройти.\n"
                "- **Property-Based Testing** — систематическая проверка валидаций форм.\n\n"
                "Прогресс запуска виден в реальном времени на странице «Прогресс»."
            ),
        },
        {
            "slug": "run-modes",
            "section": S.RUNS.value,
            "sort_order": 1,
            "title": "Режимы агента: AI, MC, Hybrid",
            "excerpt": "Чем отличаются и когда что выбирать.",
            "body_md": (
                "- **AI** — на каждом экране конвейер западных языковых моделей (Google Gemma 4 / Mistral Ministral 3 / IBM Granite 4.1) выбирает действие по скриншоту. Медленнее, но глубже.\n"
                "- **MC** (Monte-Carlo) — случайный обход с приоритетом новых состояний. Быстрый, без использования модели.\n"
                "- **Hybrid** — MC для уже виденных экранов, AI для новых. Рекомендуется по умолчанию."
            ),
        },
        {
            "slug": "scenarios",
            "section": S.SCENARIOS.value,
            "sort_order": 0,
            "title": "Что такое сценарии",
            "excerpt": "Повторяемые маршруты, которые агент проходит перед исследованием.",
            "body_md": (
                "Сценарий — это последовательность действий, описанная на естественном языке. "
                "Агент исполняет сценарий как «разминку» перед свободным обходом, чтобы попасть в нужное состояние.\n\n"
                "### Пример\n"
                "```\n"
                "1. Ввести в поле «Телефон» значение +7 (987) 654-32-10\n"
                "2. Нажать «Далее»\n"
                "3. Ввести код 1234 в поле «Код из SMS»\n"
                "4. Нажать «Войти»\n"
                "```\n\n"
                "Сценарии лежат в разделе **Сценарии** и могут использовать переменные из тестовых данных."
            ),
        },
        {
            "slug": "install-app",
            "section": S.APPS.value,
            "sort_order": 0,
            "title": "Установка приложений из магазина",
            "excerpt": "Магазин расширений, установка, настройки.",
            "body_md": (
                "**Магазин приложений** — раздел, где можно установить интеграции (GenAI, Jira) "
                "и прочие расширения в рабочее пространство.\n\n"
                "Как установить:\n\n"
                "1. Откройте **Магазин приложений**.\n"
                "2. Найдите нужное в поиске или выберите из категорий.\n"
                "3. Нажмите **Установить** — появится в **Приложения пространства**.\n"
                "4. Откройте настройки установки (🔧) и заполните обязательные поля.\n\n"
                "Установка возможна только модератором пространства."
            ),
        },
        {
            "slug": "upload-bundle",
            "section": S.APPS.value,
            "sort_order": 1,
            "title": "Загрузка собственного приложения",
            "excerpt": "Формат бандла, манифест, модерация.",
            "body_md": (
                "Для загрузки нужно право `apps.upload`.\n\n"
                "### Структура ZIP-архива\n"
                "```\n"
                "/manifest.json         метаданные, UI-слоты, настройки, хуки\n"
                "/frontend/             статические файлы iframe\n"
                "/logic/                серверные скрипты (Python)\n"
                "/logo.png              иконка (обязательно)\n"
                "/cover.jpg             обложка (опционально)\n"
                "/screenshots/          картинки для карточки\n"
                "/README.md             рендерится на детальной странице\n"
                "```\n\n"
                "После загрузки приложение попадает в статус **На модерации**. "
                "Админ (право `apps.moderate`) может его одобрить или отклонить."
            ),
        },
        {
            "slug": "rbac",
            "section": S.ADMIN.value,
            "sort_order": 0,
            "title": "Управление правами доступа",
            "excerpt": "Системные роли, кастомные роли, тонкие права.",
            "body_md": (
                "Права доступа в Маркове — это набор строк вида `resource.action` "
                "(например, `runs.create`, `apps.upload`).\n\n"
                "Роли — это именованные наборы прав. Системные роли: `admin`, `tester`, `viewer` — "
                "изменять их нельзя, но можно создать свои.\n\n"
                "Управление — в **Пользователи → Роли**."
            ),
        },
        {
            "slug": "api-auth",
            "section": S.API.value,
            "sort_order": 0,
            "title": "Аутентификация в API",
            "excerpt": "Bearer JWT, как получить и использовать.",
            "body_md": (
                "Все эндпоинты (кроме `/auth/jwt/login`) требуют заголовка `Authorization: Bearer <token>`.\n\n"
                "Получить токен:\n\n"
                "```bash\n"
                "curl -X POST https://markov.example.com/auth/jwt/login \\\n"
                "  -H 'Content-Type: application/x-www-form-urlencoded' \\\n"
                "  -d 'username=you@example.com&password=...'\n"
                "```\n\n"
                "В ответе `access_token`. Токен живёт ~24 часа. "
                "Полный каталог эндпоинтов — во вкладке **API** раздела **Настройки**."
            ),
        },
        {
            "slug": "slow-runs",
            "section": S.TROUBLESHOOTING.value,
            "sort_order": 0,
            "title": "Запуск идёт слишком медленно",
            "excerpt": "Что проверить, если агент ползёт.",
            "body_md": (
                "Основные причины:\n\n"
                "1. **Режим AI** — каждое действие проходит через языковую модель. Попробуйте **Hybrid** или **MC**.\n"
                "2. **Слабый хост** — обход на macOS Simulator/Android Emulator требует CPU. Проверьте `Activity Monitor`.\n"
                "3. **Сетевые запросы в приложении** — если ваш бэкенд медленный, агент ждёт ответа экрана.\n"
                "4. **Максимум шагов слишком большой** — начните с 200, увеличивайте, если нужно больше покрытия.\n\n"
                "Обратитесь через форму внизу страницы справки, если ничего не помогло."
            ),
        },
        {
            "slug": "iframe-401",
            "section": S.TROUBLESHOOTING.value,
            "sort_order": 1,
            "title": "Приложение в магазине падает с 401",
            "excerpt": "Iframe не может загрузить ресурсы — что делать.",
            "body_md": (
                "Если вы видите `401 Unauthorized` при открытии приложения из магазина — "
                "ваша установка на старой версии, где iframe требовал Bearer-токен.\n\n"
                "Обновите приложение через **Приложения пространства → Обновления**. "
                "В версии 2.0.1 и выше iframe грузится через статический mount `/app-bundles/` без авторизации, "
                "а API-вызовы идут через короткоживущий installation-токен."
            ),
        },
    ]

    seeds.extend([{'body_md': '## Установите агент\n'
                 '\n'
                 'Откройте приложение для macOS на том Mac, где будут выполняться тесты.\n'
                 '\n'
                 '## Подключите Mac\n'
                 '\n'
                 'В профиле откройте «Компьютеры». Создайте ключ и введите его в агенте.\n'
                 '\n'
                 '## Начните исследование\n'
                 '\n'
                 'Выберите сборку и устройство, затем запустите исследование.',
      'excerpt': 'Первый запуск на Mac',
      'section': 'getting_started',
      'slug': 'guide-first',
      'sort_order': -3,
      'title': 'Первый запуск на Mac',
      'translations': {'en': {'body_md': '## Install the agent\n'
                                         '\n'
                                         'Open the macOS app on the Mac where you will run your tests.\n'
                                         '\n'
                                         '## Connect your Mac\n'
                                         '\n'
                                         'Go to Profile → Computers. Create a pairing key and enter it '
                                         'in the agent.\n'
                                         '\n'
                                         '## Start exploring\n'
                                         '\n'
                                         'Choose a build and a device, then start a run.',
                              'excerpt': 'First run on a Mac',
                              'title': 'First run on a Mac'}}},
     {'body_md': '## Установите агент\n'
                 '\n'
                 'Откройте «Профиль» → «Компьютеры» и скачайте агент на свой Mac.\n'
                 '\n'
                 '## Подключите Mac\n'
                 '\n'
                 'Создайте ключ подключения и введите его в «Марков Агент». Никому не передавайте ключ.\n'
                 '\n'
                 '## Проверьте подключение\n'
                 '\n'
                 'Перед запуском убедитесь, что у вашего Mac в разделе «Компьютеры» указан статус «В '
                 'сети».',
      'excerpt': 'Установка агента',
      'section': 'getting_started',
      'slug': 'guide-install',
      'sort_order': -2,
      'title': 'Подключение агента Mac',
      'translations': {'en': {'body_md': '## Install Markov Agent\n'
                                         '\n'
                                         'Open Profile → Computers and download the agent on your Mac.\n'
                                         '\n'
                                         '## Pair your Mac\n'
                                         '\n'
                                         'Create a pairing key and enter it in Markov Agent. Keep the '
                                         'key private.\n'
                                         '\n'
                                         '## Check the connection\n'
                                         '\n'
                                         'In Computers, check that your Mac is online before starting a '
                                         'run.',
                              'excerpt': 'Install the agent',
                              'title': 'Connect the Mac agent'}}},
     {'body_md': '## Участник\n'
                 '\n'
                 'Работает с запусками в рабочем пространстве. Не может менять состав команды.\n'
                 '\n'
                 '## Модератор\n'
                 '\n'
                 'Может добавлять и удалять участников. Эти права есть и у владельца рабочего '
                 'пространства.\n'
                 '\n'
                 '## Приглашения\n'
                 '\n'
                 'Перед принятием приглашения проверьте название рабочего пространства и назначенную '
                 'роль.',
      'excerpt': 'Управление доступом',
      'section': 'admin',
      'slug': 'guide-access',
      'sort_order': -1,
      'title': 'Роли и приглашения',
      'translations': {'en': {'body_md': '## Member\n'
                                         '\n'
                                         'Can work on runs within the workspace. Members cannot manage '
                                         'the team.\n'
                                         '\n'
                                         '## Moderator\n'
                                         '\n'
                                         'Can add and remove workspace members. Owners can also manage '
                                         'membership.\n'
                                         '\n'
                                         '## Invitations\n'
                                         '\n'
                                         'Check the workspace and the assigned role before accepting an '
                                         'invitation.',
                              'excerpt': 'Access management',
                              'title': 'Roles and invitations'}}}])
    from app.models.help import HelpArticle as _H
    async with async_session_maker() as session:
        for item in seeds:
            q = await session.execute(select(_H).where(_H.slug == item["slug"]))
            if q.scalar_one_or_none() is not None:
                continue
            session.add(_H(**item))
        await session.commit()


# PER-XX (demo polish): seed_demo_dashboard_data and seed_demo_widget_packages
# removed — they populated the DB with fake runs/screens/edges/defects and an
# example widget package so the UI looked alive on a fresh install. For real
# demos this is misleading: users see noise instead of their own data.



def release_notes():
    """Return the canonical Russian release history in publication order."""
    from datetime import datetime as _dt, timezone as _tz

    from app.releases import RELEASES

    return [
        *({"version": row["version"], "released_at": row["released_at"], **row["ru"]}
          for row in RELEASES),
        {
            "version": "0.17.4",
            "title": "Анимация дашборда и таблицы отчёта",
            "excerpt": "Графики плавно обновляются, а таблицу в узле графа можно прокрутить до ID элемента.",
            "released_at": _dt(2026, 12, 30, 15, 34, tzinfo=_tz.utc),
            "body_md": (
                "- **Дашборд.** Столбцы запусков и полосы приложений плавно появляются при открытии и смене периода. Виджеты ApexCharts показывают изменение значений. Если в системе включено уменьшение движения, графики сразу показывают результат.\n"
                "- **На телефоне** даты на оси больше не перекрываются. В последних запусках проще отличить название приложения от его идентификатора.\n"
                "- **Экраны и переходы.** Выровняли кнопки просмотра и запуска с экрана. На узких экранах таблицы располагаются одна под другой.\n"
                "- **Узел графа.** Прокрутите таблицу по горизонтали жестом, кнопками или стрелками на клавиатуре. Клавиши Home и End перемещают к первой и последней колонке.\n"
                "- **Локальный запуск.** Когда агент перестаёт передавать кадры, веб-приложение сразу уточняет статус запуска у сервера."
            ),
        },
        {
            "version": "0.17.3",
            "title": "Редактор справки",
            "excerpt": "Администраторы могут создавать и обновлять статьи на двух языках.",
            "released_at": _dt(2026, 12, 30, 15, 0, tzinfo=_tz.utc),
            "body_md": "В справке выберите «Новая статья» или откройте статью и нажмите «Изменить». Проверьте оформление во вкладке «Просмотр» и опубликуйте текст.",
        },
        {
            "version": "0.17.2",
            "title": "Обновление агента для Mac",
            "excerpt": "Агент пропускает голосование и принятие условий при исследовании приложения.",
            "released_at": _dt(2026, 12, 30, 14, 55, tzinfo=_tz.utc),
            "body_md": "Обновите агент в разделе «Компьютеры». В веб-приложении также исправлены поиск обращений и обновление названия рабочего пространства.",
        },
        {
            "version": "0.17.1",
            "title": "Личные ключи и подключённые компьютеры",
            "excerpt": "Управляйте компьютерами и ключами в профиле. Перед запуском проверьте, какие данные получит провайдер.",
            "released_at": _dt(2026, 12, 30, 14, 45, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.17.1\n\n"
                "- В профиле можно управлять подключёнными компьютерами и назначать модели ролям.\n"
                "- Администратор задаёт правила использования личных ключей для системы, рабочих пространств, групп и пользователей.\n"
                "- Перед запуском на общем Mac можно проверить условия использования ключа или продолжить без него.\n"
            ),
        },
        {
            "version": "0.17.0",
            "title": "Устройства и сборки",
            "excerpt": "На одном эмуляторе можно тестировать несколько версий приложения.",
            "released_at": _dt(2026, 12, 26, 17, 45, tzinfo=_tz.utc),
            "body_md": (
                "- В справочнике облачные устройства доступны команде, а локальные видны только владельцу.\n"
                "- При запуске выберите установленную сборку или установите новую рядом с ней.\n"
                "- Перед прогоном можно очистить данные выбранной сборки. Данные остальных сборок сохранятся."
            ),
        },
        {
            "version": "0.16.12",
            "title": "Ускорение ядра и режима «Только AI» (11 моделей + 2 алгоритмические роли), мультимодельный роутер Metal и тёплый Android-тракт",
            "excerpt": "Ускорена работа агента на iOS и Android, все 13 ролей в локальном режиме «Только AI» разведены 1-к-1 по 11 моделям (8 Metal GGUF + 3 MPS перцептивные) и 2 алгоритмическим модулям, закрыты все 17 регрессий ввода и стабилизации экранов.",
            "released_at": _dt(2026, 12, 26, 16, 40, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.12\n\n"
                "- **13 ролей (11 моделей + 2 алгоритмические роли, строго 1-к-1) на Apple Silicon** — `MarkovAgent.app` автоматически поднимает мультимодельный роутер `llama-server --models-preset` (`-fa on --cache-reuse 256`, 8 GGUF-моделей на `:8080`) вместе с перцептивным MPS-сервисом (`:8090`, DeBERTa v3 + SigLIP 2 + OmniParser v2) и 2 алгоритмическими модулями на шине `memory://`.\n"
                "- **Батчинг `SafetyGuard` (1 запрос вместо 24) и `keep-alive` пул соединений** — устранена очередь фоновых проверок безопасности перед `PLANNER`, добавлен межэкранный кэш безопасных элементов и быстрый путь для `DYNAMIC_PERCEIVER` и `GROUNDING_VERIFIER`.\n"
                "- **Ускорение iOS AXe и `ScenarioRunner` в 2.6× на тяжёлых приложениях** — убрано повторное чтение `describe-ui` после стабилизации экрана, точечные запросы `describe-ui --point` переведены на открытый пайп `AxeServe` (`~50 мс` вместо `830 мс`), исключены ложные веб-сканы на нативных экранах с фоновым `ScrollArea`, устранены регрессии двойного ввода текста и сжатия скриншотов.\n"
                "- **Ускорение Android-тракта** — низколатентные настройки `UiAutomator2`, кэш дедупликации сырого XML `page_source` и пул тёплых сессий Appium."
            ),
        },
        {
            "version": "0.16.11",
            "title": "Локальные демозапуски на Mac",
            "excerpt": "В веб-приложении видно, сколько демозапусков осталось в этом месяце.",
            "released_at": _dt(2026, 12, 22, 14, 20, tzinfo=_tz.utc),
            "body_md": (
                "- В деморежиме можно выполнить пять запусков в месяц. Выберите сборку на Mac и запустите исследование локально.\n"
                "- Личный ключ OpenAI можно сохранить в Связке ключей macOS."
            ),
        },
        {
            "version": "0.16.10",
            "title": "Новый знак «Маркова» и примеры отчётов",
            "excerpt": "Обновили иконку агента для Mac и добавили на сайт десять примеров тестирования.",
            "released_at": _dt(2026, 12, 21, 20, 53, tzinfo=_tz.utc),
            "body_md": (
                "- В Dock появилась новая иконка, в строке меню — одноцветная версия знака.\n"
                "- На сайте можно выбрать отрасль и открыть пример отчёта без регистрации."
            ),
        },
        {
            "version": "0.16.9",
            "title": "Состояния запуска в агенте для Mac",
            "excerpt": "В агенте легче отличить потерю связи от остановки запуска.",
            "released_at": _dt(2026, 12, 21, 12, 43, tzinfo=_tz.utc),
            "body_md": (
                "- Обновили окно активного запуска и индикатор трансляции в светлой и тёмной темах.\n"
                "- При выходе во время запуска агент просит подтверждение."
            ),
        },
        {
            "version": "0.16.8",
            "title": "Обновлённый интерфейс агента для Mac",
            "excerpt": "Окна приложения получили оформление Liquid Glass.",
            "released_at": _dt(2026, 12, 21, 12, 31, tzinfo=_tz.utc),
            "body_md": (
                "Обновили компоновку окон и оформление панелей агента для macOS."
            ),
        },
        {
            "version": "0.16.7",
            "title": "Продуктовые домены markovagent.app / app.markovagent.app, лендинг в стиле macOS 27.3 Liquid Glass и единый режим «Только AI»",
            "excerpt": "Платформа переведена на собственные домены markovagent.app (лендинг), app.markovagent.app (веб-приложение) и api.markovagent.app (API), лендинг выполнен в едином стиле Liquid Glass с нативным клиентом, а режимы приведены к единому названию «Только AI».",
            "released_at": _dt(2026, 12, 21, 11, 15, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.7\n\n"
                "- **Собственные домены `markovagent.app` и `markovagent.dev`** — публичный лендинг размещён на `https://markovagent.app` (с редиректом с `markovagent.dev`), веб-приложение вынесено на `https://app.markovagent.app` (также доступно по `https://cloud.markovagent.app`), а облачный API и пресет `Markov Cloud` в десктопном клиенте переключены на `https://api.markovagent.app`.\n"
                "- **Лендинг в стиле macOS 27.3 Liquid Glass** — витрина продукта приведена к единому дизайн-коду с нативным клиентом `MarkovAgent.app` из Figma: за-оконное свечение, матовые стеклянные панели и интерактивное окно клиента с переключением вкладок.\n"
                "- **Единая терминология «Только AI»** — во всех веб-разделах, клиенте macOS и профилях памяти устранены разночтения: используется согласованное название режима **«Только AI»** (*«Только ядро»* / *«Компактный AI»* / *«Только AI · 13 ролей»*)."
            ),
        },
        {
            "version": "0.16.6",
            "title": "Продуктовый лендинг платформы «Марков» (RU / EN) на markov.artel-ai.dev и очистка сторонней символики",
            "excerpt": "Запущена публичная витрина платформы с живой схемой 13 ИИ-агентов, сравнением профилей macOS и прямой загрузкой клиента MarkovAgent.app, а во всех разделах интерфейса оставлен чистый собственный знак «М».",
            "released_at": _dt(2026, 12, 21, 10, 50, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.6\n\n"
                "- **Продуктовый лендинг платформы «Марков» (`/` и `/welcome`)** — двуязычная (RU / EN) страница в тёмной и светлой темах с демонстрацией живого графа экранов, конвейера из 13 ролей ИИ, трёх аппаратных режимов `MarkovAgent.app` для macOS (`16 ГБ` / `24 ГБ` / `36–96+ ГБ`) и вариантов облачного и On-Premise развёртывания.\n"
                "- **Чистый собственный бренд «Марков»** — из всех компонентов интерфейса и каталога встроенных пакетов убраны сторонние логотипы при полном сохранении фирменной цветовой палитры."
            ),
        },
        {
            "version": "0.16.5",
            "title": "Выверенная форма входа на облачном стенде и автоматическая инициализация первого рабочего пространства",
            "excerpt": "Исправлена вёрстка и вертикальные пропорции карточки входа, устранено мигание стилей при первой загрузке и добавлено автоматическое создание рабочего пространства при развёртывании в облаке.",
            "released_at": _dt(2026, 12, 21, 10, 25, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.5\n\n"
                "- **Аккуратная карточка входа без скачков стилей** — выровнены вертикальные отступы между полями электронной почты, пароля и кнопкой входа, убраны выступающие углы верхней акцентной полосы, добавлен комфортный отступ у иконок полей и синхронизировано снятие загрузочного экрана с применением стилей интерфейса.\n"
                "- **Автоматическая готовность облачного пространства** — при первом запуске в облаке автоматически создаётся основное рабочее пространство с правами владельца для администратора и исключены гонки при одновременных холодных запросах."
            ),
        },
        {
            "version": "0.16.4",
            "title": "Облачный режим на Vercel ($0/мес) с базой Neon Postgres и энергосберегающим режимом ожидания Mac-агента",
            "excerpt": "Добавлены мгновенный запуск облачного сервера на Vercel с автоматическим подключением к облачной базе Neon Postgres, работа без отдельного сервера кэша и умный режим ожидания в MarkovAgent.app для экономии облачных лимитов.",
            "released_at": _dt(2026, 12, 20, 17, 10, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.4\n\n"
                "- **Стабильная работа облачного сервера на Vercel** — серверная часть теперь мгновенно запускается в облаке, автоматически подхватывает облачную базу данных Neon Postgres (включая векторный поиск базы знаний) и не требует отдельного платного сервера кэширования.\n"
                "- **Энергосберегающий облачный режим ожидания в `MarkovAgent.app`** — когда в очереди нет активных проверок, локальный агент на Mac плавно переходит в бережный режим редких проверок связи раз в `5,5 минут` (оставаясь со статусом *«В сети»*), благодаря чему облачная база данных автоматически засыпает в простое и укладывается в бесплатный тариф `$0/мес`."
            ),
        },
        {
            "version": "0.16.3",
            "title": "Прозрачное окно и боковая панель Liquid Glass и 1:1 совпадение нативного приложения MarkovAgent.app с макетами Figma",
            "excerpt": "Включено реальное за-оконное размытие обоев рабочего стола macOS 27.3 сквозь плавающую боковую панель, матовую рабочую область и поповер строки меню, а все вкладки SwiftUI приведены в полное 1:1 соответствие с дизайн-системой в Figma.",
            "released_at": _dt(2026, 12, 18, 21, 40, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.3\n\n"
                "- **Живая за-оконная прозрачность Liquid Glass (`NSVisualEffectView .behindWindow`)** — удалён глухой градиентный фон: теперь сквозь плавающую боковую панель (`r=14`), матовую рабочую область окна и поповер в строке меню мягко просвечивают и преломляются живые обои рабочего стола macOS 27.3 (с автоматическим переходом в плотный режим при включённой опции *«Уменьшить прозрачность»*).\n"
                "- **1:1 совпадение `MarkovAgent.app` с макетами Figma** — перестроена архитектура главного окна `960×656` со скрытым заголовком (светофор окна расположен внутри единой плавающей боковой панели слева на одной оси с единой капсулой статуса справа), а все 4 вкладки (*Подключение*, *Режим и модели*, *Симуляторы и эмуляторы*, *Журнал событий*) и поповер строки меню повторяют макет Figma один в один."
            ),
        },
        {
            "version": "0.16.2",
            "title": "Дизайн-система Apple HIG macOS 27.3 Liquid Glass (Dark, Light и Reduced Transparency) для нативного клиента Марков Агент",
            "excerpt": "Полное приведение макетов Figma и нативного клиента MarkovAgent.app к стандартам Apple HIG macOS 27.3 Liquid Glass и WCAG 2.2 AA / APCA: адаптивная светлая и тёмная темы, концентрические сквирклы, автозапуск SMAppService, защита памяти на 16 ГБ и фильтрация симуляторов и логов.",
            "released_at": _dt(2026, 12, 18, 21, 20, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.2\n\n"
                "- **Эталонная архитектура Apple HIG macOS 27.3 Liquid Glass** — разделены полупрозрачный слой навигации (*Functional Liquid Glass Layer*: плавающая боковая панель `r=14`, капсулы тулбара и поповер `r=24`) и высококонтрастный слой содержимого (*Vibrant Content Layer*), настроены концентрические радиусы G2-сквирклов и монохромные/акцентные символы SF Symbols 7.\n"
                "- **Адаптивные темы Light / Dark и доступность WCAG 2.2 AA / APCA** — клиент `MarkovAgent.app` автоматически переключается между светлой и тёмной палитрами macOS, поддерживает системные режимы *«Уменьшить прозрачность»* и *«Уменьшить движение»*, а также полную клавиатурную навигацию (`⌘0`, `⌘1–⌘4`, `⌘R`, `⌘,`) и разметку VoiceOver.\n"
                "- **Онбординг первого запуска, управление диском и защита 16 ГБ ОЗУ** — добавлены карточка первого подключения с проверкой готовности окружения, безопасная отвязка узла из Связки ключей, автозапуск при входе в систему (`SMAppService`), индикатор свободного места на SSD, очистка папки моделей и защита от перегрузки памяти на Mac с 16 ГБ ОЗУ.\n"
                "- **Поиск симуляторов, проверка записи экрана и диагностический журнал** — добавлены мгновенный поиск и фильтры симуляторов iOS/Android, индикатор разрешения `ScreenCaptureKit` и экспорт структурированного журнала событий в файл."
            ),
        },
        {
            "version": "0.16.1",
            "title": "Синхронизация западного стека моделей (Gemma 4, Ministral 3, Shieldstral, Granite 4.1, Nomic Embed v2) в macOS-клиенте и справочной системе",
            "excerpt": "Менеджер локальных пакетов ИИ в Марков Агент для macOS, шаблоны регистрации моделей и справка полностью переведены на наш утверждённый стек из 11 западных моделей без китайских LLM.",
            "released_at": _dt(2026, 12, 18, 14, 30, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.1\n\n"
                "- **100% западный стек моделей в `MarkovAgent.app` (`ModelPackManager`)** — пакет режима «Только AI · 13 ролей» синхронизирован с фактическим боевым реестром из 11 западных моделей: **Google Gemma 4 E4B/E2B**, **Mistral Ministral 3 8B/3B**, **Mistral Shieldstral 1.0 3B**, **IBM Granite 4.1 3B** и **Nomic Embed Text v2 MoE** (плюс детекторы `OmniParser v2`, `SigLIP 2`, `DeBERTa v3`). Все локальные GGUF-веса на станции автоматически определяются с первого запуска.\n"
                "- **Единые шаблоны и справка без устаревших упоминаний** — обновлены примеры семейств и файлов в разделе «Модели ИИ» (`gemma-4 / ministral / granite / llama-3`) и статьи встроенной справки."
            ),
        },
        {
            "version": "0.16.0",
            "title": "Нативный клиент Markov Agent для macOS 27.3 Liquid Glass, подключение к облаку в 1 клик и адаптивные профили памяти (16 ГБ / 36+ ГБ)",
            "excerpt": "Подключайте любой Mac с Apple Silicon к облачному или локальному серверу Марков в один клик по ссылке markov://, транслируйте живой экран симулятора в браузер и выбирайте режим «Только ядро» для 16 ГБ RAM или «Только AI · 13 ролей» для 36+ ГБ.",
            "released_at": _dt(2026, 12, 18, 14, 15, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.16.0\n\n"
                "- **Нативный клиент Markov Agent для macOS 27.3 (Liquid Glass)** — настольное приложение и агент в строке меню с полупрозрачными материалами Liquid Glass, диагностикой Xcode / iOS Simulator / Android Emulator и управлением локальным ИИ-стеком.\n"
                "- **Подключение к облаку в 1 клик (`markov://connect`)** — выпускайте токены агентов рабочего пространства (`mkv_live_...`), открывайте приложение одним нажатием кнопки из браузера и автоматически наполняйте список доступных симуляторов без настройки портов или VPN.\n"
                "- **Адаптивные профили оборудования: 16 ГБ «Только ядро» и 36+ ГБ «Только AI · 13 ролей»** — владельцы MacBook с **16 ГБ** объединённой памяти могут запускать быстрый структурный обход и автосценарии в режиме *«Только ядро»* без локальных LLM, компьютеры с **24 ГБ** поддерживают режим *«Компактный AI»*, а станции с **36+ ГБ** раскрывают конвейер из 13 специализированных ролей *«Только AI»*.\n"
                "- **Облачная прямая видео-трансляция симулятора и загрузка сборок** — удалённые Mac-агенты за NAT скачивают архивы `.app.zip`, `.ipa` и `.apk` напрямую из облака (включая Vercel Blob) и передают живой поток экрана симулятора в веб-интерфейс в реальном времени."
            ),
        },
        {
            "version": "0.15.3",
            "title": "Объединение всех справочников в единый раздел «Справочники» и конфигурация облачной сборки",
            "excerpt": "Устранён дублирующий пункт «Свои справочники» из бокового меню — все системные и пользовательские справочники собраны в едином разделе «Справочники».",
            "released_at": _dt(2026, 12, 18, 13, 30, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.15.3\n\n"
                "- **Единый раздел «Справочники» без дублирования в меню** — пользовательские справочники рабочего пространства и системные справочники объединены в одном разделе с удобным переключением *«Все / Системные / Свои»* и сохранением автоматической переадресации со старого адреса.\n"
                "- **Поддержка SPA-маршрутизации и зависимостей Python для облачной сборки** — добавлены правила маршрутизации фронтенда (`vercel.json`) и декларация зависимостей бэкенда в `pyproject.toml`."
            ),
        },
        {
            "version": "0.15.2",
            "title": "Понятный человеческий язык в карточках запусков, названиях устройств и разделе результатов",
            "excerpt": "Технические идентификаторы пакетов и образов систем заменены на понятные названия приложений и устройств, убрано дублирование шапки результатов, а вкладки переименованы на простой нетехнический язык.",
            "released_at": _dt(2026, 12, 18, 10, 50, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.15.2\n\n"
                "- **Лаконичная шапка запуска без дублирования** — вся ключевая информация о запуске (*приложение*, *устройство и версия ОС*, *режим*, *время и длительность*) собрана в одну лёгкую строку под заголовком вместо громоздкой таблицы.\n"
                "- **Человеческие названия устройств и приложений** — служебные коды эмуляторов и пакетов (`pixel_10_pro`, `system-images;android-36...`, `com.android.settings`) автоматически преобразуются в понятные названия (**Pixel 10 Pro, Android 16**, **Настройки Android**, **ShopDemo**), а технический идентификатор доступен при наведении.\n"
                "- **Простой нетехнический язык вкладок и режимов** — математические и внутренние термины заменены на понятные каждому пользователю (*«Карта экранов»*, *«Экраны и шаги»*, *«Скачать схему»*, *«Гибридный»*, *«Быстрый обход»*)."
            ),
        },
        {
            "version": "0.15.1",
            "title": "Закрепление колонки действий на узких экранах запусков и чистота всплывающих подсказок дашборда",
            "excerpt": "В списке запусков на экранах 768px колонка «Действия» остаётся закреплённой у правого края, а подсказки кнопок виджета автоматически скрываются при открытии подтверждения удаления.",
            "released_at": _dt(2026, 12, 18, 10, 15, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.15.1\n\n"
                "- **Закреплённая колонка «Действия» в списке запусков на узких экранах (`768px`)** — кнопки перехода к результатам и удаления всегда остаются на виду при просмотре таблицы в режиме разделения экрана.\n"
                "- **Автоматическое скрытие подсказок в карточках дашборда** — при открытии меню экспорта или подтверждения удаления виджета всплывающая подсказка кнопки аккуратно скрывается и не перекрывает диалог."
            ),
        },
        {
            "version": "0.15.0",
            "title": "Командная палитра ⌘K, триаж дефектов, полный двуязычный контент RU/EN и эталонная доступность WCAG 2.2 AA",
            "excerpt": "Мгновенная навигация и быстрые действия по ⌘K / Ctrl+K, справочник статусов триажа дефектов с переходом к экрану, переключатель RU/EN в шапке и на экране входа, 100% английская локализация справки, истории релизов и ИИ-помощника.",
            "released_at": _dt(2026, 12, 18, 10, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.15.0\n\n"
                "- **Глобальная командная палитра `⌘K` / `Ctrl+K`** — быстрый переход к любому разделу, недавним запускам и сценариям, запуск нового исследования, открытие ИИ-помощника и смена темы или языка с клавиатуры.\n"
                "- **Жизненный цикл и триаж дефектов** — новый системный справочник статусов дефектов (*Новый*, *Подтверждён*, *В работе*, *Исправлен*, *Ложное срабатывание*, *Не будет исправлен*), фильтрация в результатах запуска и переход в один клик к нужному экрану.\n"
                "- **Полная двуязычность `RU + EN` на клиенте и сервере** — переключатель языка на экране входа, в верхней панели и в профиле, английская локализация справочного центра, истории версий, источников дашборда, ответов ИИ-помощника и всех 15 системных справочников.\n"
                "- **Полировка дизайн-системы, графов и адаптивности** — повышенная контрастность текста и узлов по стандарту WCAG 2.2 AA, сохранение истории диалога и форматирование Markdown в ИИ-помощнике, адаптивные шторки и закреплённые колонки действий на узких экранах."
            ),
        },
        {
            "version": "0.14.3",
            "title": "Точное сохранение расположения узлов сценария и контроль несохранённых правок",
            "excerpt": "Компактно размещённые узлы «Старт» и «Финиш» сохраняют свои позиции при открытии редактора сценария, а кнопка «Сохранить» активируется только после реального изменения.",
            "released_at": _dt(2026, 12, 17, 15, 37, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.14.3\n\n"
                "- **Сохранение авторской раскладки в блок-схеме сценария** — автоматическое выравнивание применяется только к новым неразмещённым узлам и больше не сдвигает компактно расставленные блоки «Старт» и «Финиш».\n"
                "- **Точный индикатор несохранённых изменений** — при переходе из списка сценариев в визуальный редактор кнопка «Сохранить» остаётся неактивной и не вызывает лишних предупреждений при закрытии вкладки, пока вы не внесли правки."
            ),
        },
        {
            "version": "0.14.2",
            "title": "Удобная таблица запусков на компактных экранах, локализация роли в меню и полировка редактора сценариев",
            "excerpt": "Таблица запусков помещается без горизонтальной прокрутки на экранах от 960px до 1280px, роль пользователя в боковом меню переводится на выбранный язык, а проверка изменений графа стала точнее.",
            "released_at": _dt(2026, 12, 17, 15, 28, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.14.2\n\n"
                "- **Таблица запусков без горизонтальной прокрутки на ноутбуках** — сбалансированы ширины колонок, благодаря чему кнопки перехода к результатам и удаления всегда видны целиком.\n"
                "- **Двуязычная подпись роли и статусов на графе** — роль пользователя в нижней части бокового меню и подписи состояний узлов переключаются между русским и английским синхронно с интерфейсом.\n"
                "- **Надёжное отслеживание правок в блок-схеме сценария** — визуальные служебные параметры схемы больше не воспринимаются как несохранённая правка."
            ),
        },
        {
            "version": "0.14.1",
            "title": "Компактный список запусков, мгновенное переключение языка RU/EN и перевод системных справочников",
            "excerpt": "Колонка действий в запусках всегда на виду на экранах 1280px, статус агента и системные справочники переводятся на английский, а выбор языка сохраняется мгновенно.",
            "released_at": _dt(2026, 12, 17, 15, 20, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.14.1\n\n"
                "- **Оптимизированные колонки списка запусков** — обновлён набор колонок по умолчанию для стандартных экранов ноутбуков (`1280×800`), чтобы действия по запуску всегда оставались под рукой.\n"
                "- **Перевод индикатора агента и системных справочников** — статус подключения воркера в верхней панели, режимы исследования и статусы запусков автоматически отображаются на выбранном языке.\n"
                "- **Мгновенное сохранение языка интерфейса** — переключение между русским и английским в «Настройках» сразу сохраняется в профиле пользователя."
            ),
        },
        {
            "version": "0.14.0",
            "title": "Обновлённая тёмная тема, доступность WCAG 2.2 AA, двуязычный интерфейс RU/EN и ускоренная загрузка",
            "excerpt": "Четырёхуровневая тёмная тема с повышенной контрастностью, поддержка русского и английского языков на всех 37 экранах, мгновенный поиск запусков, вкладки результатов и быстрая загрузка страниц.",
            "released_at": _dt(2026, 12, 17, 15, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.14.0\n\n"
                "### 🎨 Обновлённая тёмная тема и доступность WCAG 2.2 AA\n\n"
                "- **Высококонтрастная палитра и глубина тёмной темы** — выверенный контраст кнопок и меток по стандарту WCAG 2.2 AA в сочетании с чёткой иерархией фонов для холста, карточек, боковых панелей и всплывающих меню.\n"
                "- **Единое оформление разделов и адаптивная навигация** — унифицированы заголовки страниц и пустые состояния, боковое меню автоматически сворачивается на узких экранах, а панель ИИ-помощника удобно помещается на любом мониторе.\n"
                "- **Управление с клавиатуры и бережная анимация** — понятная подсветка фокуса на всех кнопках и ссылках, быстрый переход к основному содержимому и учёт системной настройки уменьшения движения.\n\n"
                "### 🌐 Двуязычный интерфейс (`RU + EN`) и сохранение фильтров в ссылках\n\n"
                "- **Русский и английский языки во всех разделах** — переключение языка в «Настройках» мгновенно обновляет меню, таблицы, диалоговые окна и подсказки на всех 37 экранах платформы.\n"
                "- **Сохранение контекста в адресной строке** — активная вкладка, поисковый запрос, выбранный фильтр статуса и режим редактора сохраняются при обновлении страницы и передаче прямой ссылки коллегам.\n\n"
                "### ⚡ Удобный поиск запусков, вкладки результатов и управление пользователями\n\n"
                "- **Быстрый поиск и фильтрация запусков** — мгновенный поиск по названию и идентификатору приложения, а также быстрые переключатели по статусам.\n"
                "- **Структурированные вкладки результатов** — отчёт о запуске разделён на вкладки «Сводка», «Граф состояний», «Дефекты» и «Экраны и переходы», отменённые запуски отмечены корректным предупреждающим статусом, а устаревшие слепки сессий можно удалять прямо из окна запуска.\n"
                "- **Редактирование пользователей и просмотр документов Базы знаний** — удобное изменение ролей, паролей и статуса блокировки пользователей, а также чтение проиндексированных спецификаций с наглядным процентом релевантности.\n"
                "- **Быстрый первый старт интерфейса** — тяжёлые модули графиков, графа состояний и редактора кода подгружаются по мере обращения к соответствующим разделам."
            ),
        },
        {
            "version": "0.13.1",
            "title": "Компактные метки режимов исследования в списке запусков",
            "excerpt": "Лаконичные теги режимов из системного справочника в таблице запусков («Только AI», «Гибрид», «Монте-Карло») с подробным описанием во всплывающей подсказке.",
            "released_at": _dt(2026, 12, 17, 13, 32, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.13.1\n\n"
                "- **Компактные теги режимов в списке запусков (`/runs`)** — из метки в колонке «Режим» убрано скобочное уточнение `«(LLM на каждом шаге)»`: отображается чистое название из системного справочника (`«Только AI»`, `«Гибрид»`, `«Монте-Карло»`), а подробное пояснение вынесено во всплывающую подсказку при наведении."
            ),
        },
        {
            "version": "0.13.0",
            "title": "Адаптивный интерфейс для split-screen, 100% привязка к справочникам и строгая верификация операций",
            "excerpt": "Полная адаптация интерфейса под узкие окна (768px / 960px / 1280px), синхронизация всех подписей режимов со справочниками, точный контроль выполнения переводов и сквозное версионирование.",
            "released_at": _dt(2026, 12, 17, 13, 20, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.13.0\n\n"
                "### 📱 Адаптивность под split-screen и узкие экраны (`768px` – `1280px`)\n\n"
                "- **Закреплённая шапка и компактные панели** — верхняя панель остаётся закреплённой (`sticky`) при прокрутке длинных страниц, а на экранах уже `1200px` переключатель разделов справочников автоматически перестраивается над таблицей.\n"
                "- **Идеальная сетка редактора тем (`/profile?tab=theme`)** — все цветовые и числовые поля выровнены по единой базовой линии (`0px` смещения независимо от высоты подсказок), а двухколоночные секции («Поверхности») строго совпадают по ширине с трёхколоночной сеткой.\n"
                "- **Читаемые таблицы на любых разрешениях** — устранено сжатие колонки «Описание» в справочниках, сняты жёсткие боковые рамки в «Моих приложениях» и убрана лишняя горизонтальная прокрутка на `1280×800` в модерации приложений и обращениях.\n\n"
                "### 📚 100% привязка к системным справочникам и единое версионирование\n\n"
                "- **Единые названия режимов исследования** — список запусков, карточка прогресса, результаты и источники данных дашборда отображают актуальное название напрямую из справочника режимов (`«Только AI»`).\n"
                "- **Автоматическая синхронизация версии** — версия в боковой панели, `package.json`, OpenAPI `/docs`, ядре исследователя и разделе «Что нового?» синхронизированы с единым журналом релизов (`CHANGELOG.md`).\n\n"
                "### 🎯 Точная верификация финансовых операций в ядре агента\n\n"
                "- **Разделение открытия формы и завершения транзакции** — верификатор шага различает навигационный переход на экран перевода и фактическое подтверждение операции / изменение балансов счетов.\n"
                "- **Контекстная навигация по слотам списания и пополнения** — планировщик различает заполненный слот счёта списания и второй пустой слот получателя, исключает уход во внешние банки СБП и безопасно сворачивает экранную клавиатуру перед координатными нажатиями."
            ),
        },
        {
            "version": "0.12.2",
            "title": "Дезамбигуация шаблонных SDUI-элементов и защита планировщика от тупиковых переходов",
            "excerpt": "Уникальная адресация повторяющихся ячеек списков на iOS и Android, фильтрация полноэкранных контейнеров и исключение повторных заходов в тупиковые ветки.",
            "released_at": _dt(2026, 12, 17, 12, 30, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.12.2\n\n"
                "- **Дезамбигуация повторяющихся идентификаторов (`AXe` и `UIAutomator2`)** — элементы списков с одинаковым шаблонным `accessibilityIdentifier` / `resource-id` (`GenericWrapper_DataView`, `dataContent`, `title`) получают уникальные суффиксы по тексту и координате `Y` с точным разрешением нажатия по кадру строки.\n"
                "- **Фильтрация полноэкранных обёрток** — крупные контейнеры разметки (`Group`, `ScrollArea`) исключены из списка кликабельных кандидатов планировщика, чтобы агент нажимал только реальные интерактивные элементы.\n"
                "- **Запоминание тупиковых веток и валютное форматирование** — при возврате «Назад» из нерелевантного экрана вызвавшая его кнопка блокируется в рамках текущей подцели, а сравнение введённых сумм учитывает пробелы и символ валюты (`1 000 ₽` ≡ `1000`)."
            ),
        },
        {
            "version": "0.12.1",
            "title": "Бесшовное обновление модулей, тёмная тема Swagger API и полировка графа состояний",
            "excerpt": "Защита от ошибок устаревших чанков при горячем деплое, синхронизация тёмной темы со встроенной документацией OpenAPI и улучшенная мини-карта графа.",
            "released_at": _dt(2026, 12, 17, 11, 15, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.12.1\n\n"
                "- **Защита от `ChunkLoadError` при обновлении фронтенда** — добавлен перехват `vite:preloadError` и плавное автообновление при смене хэшей бандлов без падения открытых вкладок.\n"
                "- **Тёмная и светлая темы в Swagger UI (`/settings#api`)** — встроенная документация API автоматически подстраивается под выбранную тему интерфейса через параметр `?theme=` и `postMessage`.\n"
                "- **Полировка графа состояний и шторки экрана** — исправлены габариты узлов на мини-карте (`MiniMap`) в светлой и тёмной темах, расширена шторка деталей экрана (`740px`) и уточнены права чтения справочников сценариев."
            ),
        },
        {
            "version": "0.12.0",
            "title": "Ant Design 6, единая система справочников и обновлённый редактор сценариев",
            "excerpt": "Полный переход на Ant Design 6, адаптивная вёрстка всех таблиц и графов, 20+ системных и пользовательских справочников, визуальные узлы целей и безупречная тёмная тема.",
            "released_at": _dt(2026, 12, 17, 9, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.12.0\n\n"
                "Масштабное обновление пользовательского интерфейса, справочников и визуальных инструментов аналитики.\n\n"
                "### ✨ Интерфейс и Ant Design 6\n\n"
                "- **Полная миграция на Ant Design 6** — обновлены все компоненты уведомлений, таблиц, вкладок, описаний и выпадающих меню без единого устаревшего свойства.\n"
                "- **Адаптивная вёрстка таблиц и карточек** — устранено сжатие заголовков и обрезание колонок на ноутбучных экранах (`1280×800`), закреплена колонка действий, разделены таблицы экранов и переходов в результатах запуска.\n"
                "- **Контрастная тёмная и светлая темы** — автоматическая адаптация пастельных и пользовательских цветов тегов из справочников, переработаны портал «Справка», «Настройки → API» и мини-карта графа.\n\n"
                "### 📚 Справочники и локализация\n\n"
                "- **Все сущности в справочниках** — статусы запусков, режимы исследования, приоритеты/серьёзности/виды дефектов, типы действий, статусы модерации приложений, провайдеры моделей и конфигурации симуляторов вынесены в раздел **Справочники**.\n"
                "- **100% русская локализация** — переведены все клиентские экраны, системные уведомления, подписи свайпов/переходов и ответы серверного API (`X-Lang: ru`).\n\n"
                "### 🧩 Визуальный редактор сценариев и Граф переходов\n\n"
                "- **Узлы целей (`Цель`) и автораскладка** — блок-схема и конструктор поддерживают целевые ИИ-шаги, проверку связности и автоматическую раскладку в один клик.\n"
                "- **Разведение встречных рёбер** — двунаправленные переходы между экранами на графе состояний отрисовываются раздельными дугами без наложения подписей, а в шторке экрана добавлена прямая кнопка **«Запустить с этого экрана»**."
            ),
        },
        {
            "version": "0.11.0",
            "title": "Иерархический планировщик подцелей, Android (.apk) и контур на 3 000 запусков",
            "excerpt": "Автоматическая декомпозиция составных бизнес-целей, загрузка и зеркалирование Android-приложений и горизонтальное масштабирование шины Redis Streams.",
            "released_at": _dt(2026, 12, 16, 18, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.11.0\n\n"
                "### 🧠 Иерархический планировщик подцелей (`SubGoalPlanner`)\n\n"
                "- **Условные и многошаговые цели** — если сценарий требует выполнить действие с проверкой предусловия (например, *«если второго счёта нет — создай его сам, затем переведи 1 000 ₽»*), планировщик оценивает текущий экран и ориентиры сессии, автоматически разбивая задачу на последовательные фазы.\n"
                "- **Защита от преждевременного завершения** — агент сверяет фактический экран с ожидаемым результатом перед переходом к следующему шагу и автоматически прокручивает длинные экраны к целевым элементам.\n\n"
                "### 🤖 Кроссплатформенность Android и масштабирование\n\n"
                "- **Поддержка `.apk`** — загрузка Android-сборок в модалке нового прогона, полный паритет жестов/ввода и потоковое зеркалирование экрана Android-эмулятора.\n"
                "- **Enterprise-контур высокой нагрузки** — персональные потоки ответов `ta:ground.verified:run:<run_id>` и пул слотов воркера проверены на 3 000 конкурентных сессиях."
            ),
        },
        {
            "version": "0.10.0",
            "title": "Эталонные слепки авторизованных сессий и Vault-профили входа",
            "excerpt": "Сохранение авторизованного состояния симулятора, выбор учётных данных из хранилища при старте и мгновенный запуск прогонов из готового слепка.",
            "released_at": _dt(2026, 12, 15, 21, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.10.0\n\n"
                "### 📸 Эталонные слепки сессий (`Baseline Snapshots`)\n\n"
                "- **Сохранение сессии после входа** — успешная авторизация может быть сохранена как эталонный слепок симулятора с Keychain и контейнером данных приложения.\n"
                "- **Мгновенный старт из слепка** — фоновый прогрев standby-клона и очистка устаревшего кэша `LaunchServices` позволяют запускать новые прогоны прямо с экрана ввода PIN-кода без повторной установки тяжёлого бандла.\n\n"
                "### 🔐 Хранилище тестовых данных при запуске\n\n"
                "- В окне **«Новый запуск»** можно явно выбрать, какие записи из хранилища секретов (логин, пароль, PIN-код, SMS-код) разрешено использовать агенту в рамках прогона."
            ),
        },
        {
            "version": "0.9.0",
            "title": "Единый граф состояний, фильтрация SDUI-шума и семантический кэш",
            "excerpt": "Сквозная запись графа переходов в сценарном и исследовательском режимах, устойчивость к динамическим баннерам и ускорение повторных шагов.",
            "released_at": _dt(2026, 12, 14, 19, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.9.0\n\n"
                "- **Единый граф экранов и переходов** — шаги выполнения сценария и последующий свободный обход записываются в общий граф состояний без потери начальных экранов.\n"
                "- **Фильтрация SDUI-шума** — структурные отпечатки экранов игнорируют меняющиеся суммы, таймеры и рекламные карусели, предотвращая дублирование узлов.\n"
                "- **`SemanticActionCache`** — кэширование проверенных решений планировщика и неблокирующая оценка `REWARD_CRITIC` кратно сокращают задержку на знакомых экранах."
            ),
        },
        {
            "version": "0.8.0",
            "title": "13-модульная мультиагентная архитектура и матрица ролей LLM",
            "excerpt": "Разделение конвейера агента на 13 специализированных ролей на шине Redis Streams с гибким назначением локальных и облачных моделей.",
            "released_at": _dt(2026, 12, 12, 16, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.8.0\n\n"
                "- **13 выделенных ролей агента** — `PLANNER`, `GROUNDER`, `GROUNDING_VERIFIER`, `SCREEN_PARSER`, `DYNAMIC_PERCEIVER`, `CONTEXT_IDENTIFIER`, `AMBIGUITY_RESOLVER`, `REFLECTION`, `REWARD_CRITIC`, `SAFETY_GUARD`, `MEMORY`, `SCREEN_SEEKER` и `PLATFORM_ADAPTER` работают изолированно через шину событий.\n"
                "- **Раздел «Распределение по модулям»** — администратор может назначить отдельную специализированную модель и профиль сэмплирования на каждую из ролей, а также скачивать GGUF-модели напрямую из каталога Hugging Face."
            ),
        },
        {
            "version": "0.7.0",
            "title": "Живая видео-трансляция SimMirror и запуск с выбранного экрана",
            "excerpt": "Потоковая трансляция экрана симулятора в реальном времени по WebSocket, поиск кратчайшего маршрута на графе и старт исследования с любой вершины.",
            "released_at": _dt(2026, 12, 8, 14, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового в v0.7.0\n\n"
                "- **Живая трансляция экрана** — на странице активного прогона отображается видеопоток симулятора в реальном времени вместе с живой лентой событий и индикатором этапов запуска.\n"
                "- **Запуск с выбранного экрана и поиск пути** — на графе состояний можно выбрать любой открытый ранее экран, построить маршрут от старта и запустить новый целевой прогон прямо с этой точки."
            ),
        },
        {
            "version": "0.6.0",
            "title": "Дашборды, KPI-виджеты и пакеты",
            "excerpt": "Stat/Progress/Sparkline, стек-бары, экспорт CSV/JSON, drill-down, auto-refresh и пользовательские пакеты виджетов в iframe.",
            "released_at": _dt(2026, 4, 24, 0, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового\n\n"
                "Этот релиз — большой шаг по дашбордам. Теперь на дашборд "
                "можно поставить не только график из ApexCharts, но и "
                "«карточные» виджеты, стековые бары, и даже собственный "
                "HTML+JS в песочнице.\n\n"
                "### 📊 Новые типы виджетов\n\n"
                "- **KPI (stat)** — одно большое число с трендом (стрелка "
                "вверх/вниз + процент изменения). Настраиваются `unit`, "
                "`precision`, «хорошее направление» (рост или падение), "
                "база сравнения (предыдущее значение или первое в ряду).\n"
                "- **Прогресс (progress)** — кольцо / дашборд / полоса к "
                "цели. Задаются `target`, `unit`, `strokeColor`.\n"
                "- **Спарклайн (sparkline)** — компактная линия тренда без "
                "осей, сетки и легенды. Ставится рядом с KPI для визуальной "
                "«кардиограммы».\n\n"
                "### 🧩 Пакеты виджетов (custom)\n\n"
                "На странице **Пакеты виджетов** можно загрузить полноценный "
                "HTML+JS и использовать его на дашборде как виджет типа "
                "`custom`. Пакет рендерится в sandbox-iframe (`allow-scripts` "
                "только) и получает данные через `postMessage`. Доступа к "
                "куки и API у пакета нет — всё, что ему нужно, ему отдаёт "
                "родительский дашборд. Есть пример «большое число» из "
                "коробки — скопируйте и правьте под свои нужды.\n\n"
                "### 🗂 Новые источники данных\n\n"
                "- `runs.by_day_by_status` — мультисерия по статусам (ложится "
                "на stacked bar)\n"
                "- `runs.by_day_by_mode` — AI / MC / Hybrid по дням\n"
                "- `defects.by_day_by_priority` — дефекты по приоритетам во "
                "времени\n\n"
                "### ⚙️ Экспресс-настройки\n\n"
                "В настройках виджета появились галочки и поля, которые "
                "раньше пришлось бы писать в JSON:\n\n"
                "- **Стек** — для `bar` / `barHorizontal` складывает серии "
                "друг на друга.\n"
                "- **Сглаженная линия** — `curve: smooth` vs `straight`.\n"
                "- **Скрыть легенду** — если источник и так понятен.\n"
                "- **Автообновление** — от 10 секунд. В заголовке виджета "
                "появляется бейдж **live**. Работает только на активной "
                "вкладке, чтобы не жрать батарею.\n"
                "- **Ссылка-переход при клике** — переводит на страницу с "
                "плейсхолдерами `{category}`, `{series}`, `{value}`. Пример: "
                "`/runs?status={category}` — клик по столбцу «failed» "
                "откроет список упавших запусков.\n\n"
                "### 📥 Экспорт\n\n"
                "У каждого виджета в заголовке — кнопка со скачиванием:\n\n"
                "- **CSV** — с UTF-8 BOM, открывается в Excel без кракозябр.\n"
                "- **JSON** — сырой `WidgetDataResponse` без служебных полей.\n\n"
                "### 🌙 Тёмная тема — теперь везде\n\n"
                "- Страница приложения (`/apps/:id`): markdown-описание, "
                "ревью и заголовки читаются в тёмной теме.\n"
                "- Магазин приложений: все карточки и чипы используют "
                "theme tokens — никаких белых пятен.\n"
                "- «Что нового»: и в модалке из сайдбара, и на permalink-"
                "странице markdown-тело теперь theme-aware.\n"
                "- Переключатель рабочих пространств в верхней панели — "
                "теперь читаемый в тёмной теме.\n\n"
                "### 🏷️ Цветные теги версий\n\n"
                "В «Что нового» и на странице приложения теги версий стали "
                "цветными:\n\n"
                "- **Зелёный** + бейдж «актуальная» — последняя опубликованная.\n"
                "- **Красный** + «устарела» / «не поддерживается» — старые "
                "или явно deprecated.\n\n"
                "### 🛠 Под капотом\n\n"
                "- Новая модель `WidgetPackage` (миграция "
                "`20260424_widget_pkg`) — код пакета уникален в пределах "
                "пространства, HTML до 256 KiB.\n"
                "- Рендер `custom`-виджета — `<iframe sandbox=\"allow-scripts\">`, "
                "данные летят через `postMessage`. Никакого `allow-same-"
                "origin` — песочница не имеет доступа к нашим cookies/API.\n"
                "- `chart_options` обзавёлся служебными префиксами "
                "`_refresh_seconds`, `_drilldown_url`, `package_id` — всё "
                "с нижним подчёркиванием, чтобы не путать с родными "
                "Apex-полями.\n"
                "- `_densify_multi` — общий хелпер, который превращает "
                "`(day, group, count)` PIVOT из БД в стандартный "
                "`{categories, series}` payload для мультисерийных "
                "источников."
            ),
        },
        {
            "version": "0.5.0",
            "title": "Аватар, навигация и расширенная палитра",
            "excerpt": "Личный аватар, выбор пунктов сайдбара, цвета панели и ссылок, размер шрифта.",
            "released_at": _dt(2026, 4, 23, 4, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового\n\n"
                "### 👤 Аватар пользователя\n"
                "В **Профиль → Аватар** загружается своя картинка (PNG/JPG/WebP/GIF, "
                "до 2 МБ). Без загруженного аватара — стандартный красный круг с "
                "первой буквой почты. Видна вам в сайдбаре и всем коллегам в "
                "пространстве.\n\n"
                "### 🧭 Настройка навигации\n"
                "В **Профиль → Навигация** — список встроенных пунктов сайдбара с "
                "чекбоксами. Снимаете галочку — пункт пропадает только у вас. "
                "Доступ при этом сохраняется (можно зайти по прямой ссылке) — "
                "просто экономим место в меню.\n\n"
                "### 🎨 Расширенная палитра темы\n"
                "Семантические цвета (success/warning/error/info) ушли в "
                "справочники, где им и место. Взамен в палитре появилось то, "
                "что реально хотелось менять:\n\n"
                "- **Акценты и ссылки** — основной цвет, ссылки в обычном "
                "состоянии и при наведении\n"
                "- **Поверхности** — фон карточек и фон страницы\n"
                "- **Боковая панель** — фон сайдбара, подсветка пункта при "
                "наведении, активный пункт\n\n"
                "Плюс к этому — общие параметры: скругление углов и шрифт. "
                "Всё это работает как для системного бренда, так и для "
                "персональных оверрайдов в профиле.\n\n"
                "### 🔠 Размер шрифта\n"
                "В **Профиль → Моя тема** — слайдер 12-18 px. Применяется "
                "глобально ко всему интерфейсу. Хранится на сервере, переезжает "
                "вместе с вами на любое устройство.\n\n"
                "### 🛠 Под капотом\n"
                "- Favicon наконец чинится — `public/` теперь действительно "
                "копируется в Docker-сборку, плюс версионный URL дёргает "
                "Safari из его favicon-кэша\n"
                "- Цвета сайдбара передаются в AntD через CSS-переменные — "
                "`--ta-sidebar-bg`, `--ta-sidebar-hover`, `--ta-sidebar-active`\n"
                "- Описания в тёмной теме читаются через `colorTextTertiary` "
                "(обычный `Typography type=\"secondary\"` слишком тусклый)"
            ),
        },
        {
            "version": "0.4.0",
            "title": "Бренд, темы и «Что нового»",
            "excerpt": "Полная кастомизация бренда компании, темы интерфейса и новый центр релиз-нот.",
            "released_at": _dt(2026, 4, 23, 1, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового\n\n"
                "### 🎨 Бренд на всю систему\n"
                "Админ в **Настройки → Бренд** задаёт название продукта, логотип "
                "(со всеми вариантами: основной, обратная сторона флипа, favicon), "
                "а также палитру темы. Укажите название и цвета, "
                "чтобы адаптировать интерфейс под свою команду.\n\n"
                "### 🌗 Светлая и тёмная темы\n"
                "Переключатель в верхней панели: **Светлая / Тёмная / Как в системе**. "
                "Мода запоминается в браузере. Тёмная тема использует собственные "
                "оттенки для контраста.\n\n"
                "### 🖌️ Персональные оверрайды\n"
                "В **Профиль → Моя тема** каждый пользователь может переопределить "
                "любой оттенок или размер шрифта под свой монитор. Изменения видны "
                "только этому пользователю и сохраняются на сервере — переезжают "
                "вместе с вами с устройства на устройство.\n\n"
                "### 📣 Что нового\n"
                "Этот раздел как раз и есть «Что нового». Плашка в сайдбаре подсвечивает "
                "непрочитанные релизы красной точкой. Прочитать и закрыть — клик на X "
                "в углу заметки. Также доступно из клика по версии в нижнем углу."
            ),
        },
        {
            "version": "0.3.0",
            "title": "Магазин приложений",
            "excerpt": "GenAI, Jira-интеграция, Hello World — каталог, установка, моё и все.",
            "released_at": _dt(2026, 4, 22, 18, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового\n\n"
                "- **Магазин приложений** — Apple-style витрина с разделами "
                "«Рекомендуем», «Популярные», «Новое». Поиск, категории из справочника, "
                "hero-карточки с обложками.\n"
                "- **Установка в рабочее пространство** — с подписью от админа через "
                "новый флоу модерации (`apps.upload` / `apps.moderate`).\n"
                "- **GenAI Sandbox** — полноценный клиент корпоративного LLM: чат, "
                "загрузка файлов для RAG, переключение модели, демо-режим с моками.\n"
                "- **Jira-интеграция** — автоматически заводит баги из найденных "
                "агентом дефектов.\n"
                "- **История установок** — журнал кто/что/когда установил, обновил, "
                "выключил или удалил. Видна в «Приложения пространства → История».\n"
                "- **Обратная связь и справка** — Apple-style справочный центр с "
                "поиском, популярными статьями и формой обращения. Обращения видны "
                "админу в разделе «Обращения»."
            ),
        },
        {
            "version": "0.2.0",
            "title": "Справочники, RBAC, рабочие пространства",
            "excerpt": "Системные справочники, гибкие роли, мультитенантность.",
            "released_at": _dt(2026, 4, 21, 12, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового\n\n"
                "- **Рабочие пространства** — мультитенантная изоляция запусков, "
                "сценариев и тестовых данных. Переключение в шапке.\n"
                "- **RBAC** — системные роли (admin / tester / viewer) плюс "
                "пользовательские с cherry-pick конкретных прав. Установки приложений, "
                "загрузка моделей, модерация расширений — всё по своим правам.\n"
                "- **Системные справочники** — платформы, версии ОС, типы устройств, "
                "типы действий, категории приложений. Редактируются админом, "
                "используются везде как единый источник правды.\n"
                "- **Пользовательские справочники** — свои словари с правами доступа "
                "и ролями редактирования."
            ),
        },
        {
            "version": "0.1.0",
            "title": "Автоматизация устройств",
            "excerpt": "iOS Simulator, Android Emulator, автоматический lifecycle запуска.",
            "released_at": _dt(2026, 4, 20, 15, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового\n\n"
                "- **iOS Simulator** — автосоздание, boot, install, launch, cleanup "
                "через `xcrun simctl`. Поддерживаются iPhone и iPad, iOS 18+.\n"
                "- **Android Emulator** — то же самое через `avdmanager` / `adb`. "
                "Pixel 9 Pro XL, Android 36.\n"
                "- **Загрузка сборки через UI** — `.app.zip`, `.ipa`, `.apk`; "
                "bundle_id извлекается автоматически.\n"
                "- **Администрирование устройств** — админ выбирает, какие устройства "
                "и версии ОС видят тестировщики при создании запуска."
            ),
        },
        {
            "version": "0.0.1",
            "title": "Прототип Маркова",
            "excerpt": "Первая версия: MCTS, AI/MC/Hybrid режимы, два режима вывода.",
            "released_at": _dt(2026, 4, 15, 10, 0, tzinfo=_tz.utc),
            "body_md": (
                "## Что нового\n\n"
                "- **Три режима агента**: AI (языковая модель на каждом шаге), "
                "MC (случайный обход по Monte-Carlo с приоритетом новых состояний), "
                "Hybrid (MC + AI для новых экранов — рекомендуется).\n"
                "- **Gemma 4 E4B + Qwen 3.5 35B-A3B** — две встраиваемые модели "
                "по умолчанию, обе релизнулись 7 апреля 2026.\n"
                "- **Граф переходов** — real-time визуализация исследования "
                "с возможностью открыть экран и увидеть скриншот.\n"
                "- **Сценарии** — повторяемые маршруты на естественном языке, "
                "исполняемые агентом перед свободным обходом.\n"
                "- **База знаний (RAG)** — загрузка PDF/DOCX/TXT для «сверки» "
                "поведения приложения со спецификацией."
            ),
        },
    ]


async def seed_release_notes() -> None:
    """Seed product changelog. Idempotent — skip versions we already have.

    Keep the body readable as markdown: the frontend renders with
    ``react-markdown`` so we can use lists, bold, code spans, links.
    """
    from app.models.release_note import ReleaseNote

    async with async_session_maker() as session:
        notes = release_notes()
        rows = await session.scalars(
            select(ReleaseNote).where(ReleaseNote.version.in_([n["version"] for n in notes]))
        )
        by_version = {row.version: row for row in rows}
        for item in notes:
            existing = by_version.get(item["version"])
            if existing is not None:
                # Refresh only the original 0.17.0 copy, never an administrator's edits.
                if item["version"] == "0.17.0":
                    from hashlib import sha256
                    text = "\n".join((existing.title, existing.excerpt or "", existing.body_md))
                    if sha256(text.encode()).hexdigest() == "0e4ec76ebe888ce6c22f01bd6cbbe858f8ff6f679dcb9eb6cf929afc07f01fae":
                        existing.title = item["title"]
                        existing.excerpt = item["excerpt"]
                        existing.body_md = item["body_md"]
                if str(item["version"]).startswith("0.14."):
                    existing.title = str(item["title"])
                    existing.excerpt = str(item["excerpt"])
                    existing.body_md = str(item["body_md"])
                continue
            session.add(ReleaseNote(**item))
        await session.commit()


async def seed_initial_models() -> None:
    """Insert pre-installed LLM models (PER-192: now a no-op).

    The seed list is intentionally empty during the PER-175 12-module
    migration — operators download role-specific models via the HF
    browser and assign per-role via the ModuleAssignment UI. We still
    regenerate the swap config (covers any models the operator has
    already created via the API) so llama-swap doesn't get out of sync.
    """
    if not INITIAL_MODELS:
        print(
            "[seed] No initial models to insert (PER-192 / PER-175 migration). "
            "Operator must add models via /admin/models or download via HF "
            "browser, then assign roles via /admin/module-assignments."
        )
    else:
        async with async_session_maker() as session:
            for spec in INITIAL_MODELS:
                existing = await session.execute(
                    select(LLMModel).where(LLMModel.name == spec["name"])
                )
                if existing.scalar_one_or_none() is not None:
                    print(f"[seed] LLM model {spec['name']} already exists.")
                    continue
                session.add(LLMModel(**spec, is_active=True))
                print(f"[seed] Created LLM model: {spec['name']}")
            await session.commit()

    # Regenerate swap config either way — picks up any operator-added
    # models that aren't in the seed list.
    async with async_session_maker() as session:
        try:
            await regenerate_swap_config(session)
            print(f"[seed] Wrote {settings.llm_swap_config_path}")
        except Exception as exc:
            print(f"[seed] Failed to write swap config: {exc}")

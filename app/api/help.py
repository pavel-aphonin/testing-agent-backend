"""Help portal API — articles, search, popular, feedback.

  GET  /api/help/articles           list with filters (section, q)
  GET  /api/help/articles/popular   top-N articles by 28-day views
  GET  /api/help/articles/{slug}    one article + records a view
  GET  /api/help/sections           enum of sections (stable keys + ru labels)

  POST /api/help/feedback           submit a feedback ticket (any logged user)
  POST /api/help/access-requests    request instructions from the public landing
  GET  /api/help/admin/access-requests/stats    new tickets by promo link
  GET  /api/help/admin/feedback     admin inbox
  PATCH /api/help/admin/feedback/{id}   update status / notes / external_id
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import current_active_user, require_permission
from app.db import get_async_session
from app.i18n_content import (
    HELP_SECTION_LABELS_EN,
    HELP_ARTICLES_EN,
    localize_help_article_dict,
    pick_request_lang,
)
from app.models.help import (
    FeedbackKind,
    FeedbackStatus,
    FeedbackTicket,
    HelpArticle,
    HelpArticleSection,
    HelpArticleView,
)
from app.models.user import User

router = APIRouter(prefix="/api/help", tags=["help"])


# ── Schemas ──────────────────────────────────────────────────────────────────


class HelpArticleList(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    slug: str
    title: str
    section: str
    excerpt: str | None
    sort_order: int
    views_28d: int
    updated_at: datetime | None
    created_at: datetime


class HelpArticleFull(HelpArticleList):
    body_md: str


class HelpSectionInfo(BaseModel):
    key: str
    label: str
    icon: str


SECTION_LABELS: dict[str, tuple[str, str]] = {
    # key → (Russian label, emoji icon)
    HelpArticleSection.GETTING_STARTED.value: ("Первые шаги", "🚀"),
    HelpArticleSection.RUNS.value: ("Запуски исследования", "▶️"),
    HelpArticleSection.SCENARIOS.value: ("Сценарии", "📝"),
    HelpArticleSection.APPS.value: ("Приложения магазина", "🧩"),
    HelpArticleSection.ADMIN.value: ("Администрирование", "⚙️"),
    HelpArticleSection.API.value: ("API и интеграции", "🔌"),
    HelpArticleSection.TROUBLESHOOTING.value: ("Решение проблем", "🛟"),
}


ACCESS_SUBJECT = "Запрос доступа с лендинга / Access request"


class PromoAttribution(BaseModel):
    """Only accept the public link fields. Never store a raw landing URL."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    utm_source: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")
    utm_medium: Literal["social", "qr"]
    utm_campaign: Literal["markov_vertical"]
    utm_content: Literal["ru-a", "ru-b", "en-a", "en-b", "ru-qr", "en-qr"]

    @model_validator(mode="after")
    def check_channel(self) -> "PromoAttribution":
        qr = self.utm_medium == "qr"
        if qr != (self.utm_source == "qr") or qr != self.utm_content.endswith("-qr"):
            raise ValueError("Shared QR links cannot identify an A/B variant")
        return self


class PromoCount(BaseModel):
    source: str
    content: str
    requests: int
    last_request: datetime | None = None


class AccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: EmailStr = Field(max_length=254)
    language: Literal["ru", "en"]
    attribution: PromoAttribution | None = None


class FeedbackSubmit(BaseModel):
    kind: FeedbackKind
    subject: str = Field(..., min_length=3, max_length=300)
    body: str = Field(..., min_length=5, max_length=10_000)
    context: dict | None = None


class FeedbackRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID | None
    user_email: str | None
    kind: str
    subject: str
    body: str
    context: dict | None
    status: str
    external_id: str | None
    admin_notes: str | None
    created_at: datetime
    updated_at: datetime | None


class FeedbackUpdate(BaseModel):
    status: FeedbackStatus | None = None
    admin_notes: str | None = None
    external_id: str | None = None


# ── Sections (enum endpoint) ─────────────────────────────────────────────────


@router.get("/sections", response_model=list[HelpSectionInfo])
async def list_sections(request: Request) -> list[dict]:
    lang = pick_request_lang(request)
    return [
        {
            "key": key,
            "label": (
                HELP_SECTION_LABELS_EN.get(key, label)
                if lang == "en"
                else label
            ),
            "icon": icon,
        }
        for key, (label, icon) in SECTION_LABELS.items()
    ]


# ── Articles ─────────────────────────────────────────────────────────────────


class ArticleText(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    excerpt: str | None = Field(None, max_length=1000)
    body_md: str = Field(min_length=1, max_length=100000)


class ArticleWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section: HelpArticleSection
    ru: ArticleText | None = None
    en: ArticleText | None = None

    @model_validator(mode="after")
    def has_text(self):
        if not self.ru and not self.en:
            raise ValueError("Provide at least one language")
        return self


class ArticleEdit(ArticleWrite):
    revision: int = Field(ge=1)


class EditorArticle(ArticleEdit):
    slug: str


def _editor(user: Annotated[User, Depends(current_active_user)]) -> User:
    if not user.is_superuser and user.role_code != "admin":
        raise HTTPException(403, "Administrator access required")
    return user


def _editor_data(article: HelpArticle) -> dict:
    source = {k: getattr(article, k) for k in ("title", "excerpt", "body_md")}
    if article.translations is None:
        en = HELP_ARTICLES_EN.get(article.slug)
        ru = source
    else:
        en = article.translations.get("en")
        ru = None if article.translations.get("base") == "en" else source
    return dict(slug=article.slug, section=article.section, revision=article.revision, ru=ru, en=en)


async def _write_article(session: AsyncSession, article: HelpArticle, data: ArticleWrite) -> dict:
    primary = data.ru or data.en
    assert primary
    article.section = data.section.value
    article.title, article.excerpt, article.body_md = primary.title, primary.excerpt, primary.body_md
    article.translations = {}
    if data.ru and data.en:
        article.translations = {"en": data.en.model_dump()}
    elif not data.ru:
        article.translations = {"base": "en", "en": primary.model_dump()}
    session.add(article)
    await session.commit()
    await session.refresh(article)
    return _editor_data(article)


@router.post("/admin/articles", response_model=EditorArticle, status_code=201)
async def create_article(
    data: ArticleWrite,
    _admin: Annotated[User, Depends(_editor)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    return await _write_article(session, HelpArticle(slug="article-" + uuid4().hex), data)


@router.get("/admin/articles/{slug}", response_model=EditorArticle)
async def read_editor(
    slug: str,
    _admin: Annotated[User, Depends(_editor)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    article = await session.scalar(select(HelpArticle).where(HelpArticle.slug == slug))
    if article is None:
        raise HTTPException(404, "Article not found")
    return _editor_data(article)


@router.put("/admin/articles/{slug}", response_model=EditorArticle)
async def update_article(
    slug: str,
    data: ArticleEdit,
    _admin: Annotated[User, Depends(_editor)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    article = await session.scalar(select(HelpArticle).where(HelpArticle.slug == slug).with_for_update())
    if article is None:
        raise HTTPException(404, "Article not found")
    if article.revision != data.revision:
        raise HTTPException(409, "Article has changed")
    article.revision += 1
    return await _write_article(session, article, data)


def _translate(article: HelpArticle, data: dict, lang: str) -> dict:
    if article.translations is None:
        return localize_help_article_dict(data, lang)
    translation = article.translations.get(lang) or {}
    return {key: translation.get(key, value) for key, value in data.items()}


def _article_to_list_dict(article: HelpArticle, lang: str) -> dict:
    base = HelpArticleList.model_validate(article).model_dump()
    return _translate(article, base, lang)


def _article_to_full_dict(article: HelpArticle, lang: str) -> dict:
    base = HelpArticleFull.model_validate(article).model_dump()
    return _translate(article, base, lang)


@router.get("/articles", response_model=list[HelpArticleList])
async def list_articles(
    request: Request,
    _user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    section: str | None = Query(None, description="Filter by section key"),
    q: str | None = Query(None, description="Search by title or body substring"),
) -> list[dict]:
    lang = pick_request_lang(request)
    stmt = select(HelpArticle)
    if section:
        stmt = stmt.where(HelpArticle.section == section)
    if q and lang != "en":
        needle = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                HelpArticle.title.ilike(needle),
                HelpArticle.body_md.ilike(needle),
                HelpArticle.excerpt.ilike(needle),
            )
        )
    stmt = stmt.order_by(HelpArticle.section, HelpArticle.sort_order, HelpArticle.title)
    r = await session.execute(stmt)
    rows = list(r.scalars().all())
    if q and lang == "en":
        needle_l = q.strip().lower()
        filtered: list[dict] = []
        for row in rows:
            full_en = _article_to_full_dict(row, "en")
            haystack = " ".join(
                [
                    str(full_en.get("title") or ""),
                    str(full_en.get("excerpt") or ""),
                    str(full_en.get("body_md") or ""),
                    str(row.title or ""),
                    str(row.excerpt or ""),
                    str(row.body_md or ""),
                ]
            ).lower()
            if needle_l in haystack:
                full_en.pop("body_md", None)
                filtered.append(full_en)
        return filtered
    return [_article_to_list_dict(row, lang) for row in rows]


@router.get("/articles/popular", response_model=list[HelpArticleList])
async def popular_articles(
    request: Request,
    _user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    limit: int = 6,
) -> list[dict]:
    """Top-N by ``views_28d``. We fall back to ``sort_order`` when two
    articles have the same view count so the list is stable."""
    lang = pick_request_lang(request)
    stmt = (
        select(HelpArticle)
        .order_by(HelpArticle.views_28d.desc(), HelpArticle.sort_order)
        .limit(max(1, min(limit, 20)))
    )
    r = await session.execute(stmt)
    return [_article_to_list_dict(row, lang) for row in r.scalars().all()]


@router.get("/articles/{slug}", response_model=HelpArticleFull)
async def get_article(
    slug: str,
    request: Request,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict:
    lang = pick_request_lang(request)
    r = await session.execute(
        select(HelpArticle).where(HelpArticle.slug == slug)
    )
    article = r.scalar_one_or_none()
    if article is None:
        raise HTTPException(404, "Статья не найдена")

    session.add(HelpArticleView(article_id=article.id, user_id=user.id))
    await session.flush()
    cutoff = datetime.now(timezone.utc) - timedelta(days=28)
    count_q = await session.execute(
        select(func.count(HelpArticleView.id)).where(
            HelpArticleView.article_id == article.id,
            HelpArticleView.viewed_at >= cutoff,
        )
    )
    article.views_28d = int(count_q.scalar() or 0)
    await session.commit()
    await session.refresh(article)
    return _article_to_full_dict(article, lang)


# ── Feedback ─────────────────────────────────────────────────────────────────


@router.post("/access-requests", status_code=202)
async def request_access(
    payload: AccessRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict[str, bool]:
    """Queue a manual reply without granting access or exposing account status."""
    # Serialize this small inbox check across serverless instances. Retrying a
    # timed-out request should never create a second ticket for the same email.
    await session.execute(select(func.pg_advisory_xact_lock(77421, 1)))
    now = datetime.now(timezone.utc)
    guest = select(FeedbackTicket.id).where(
        FeedbackTicket.user_id.is_(None),
        FeedbackTicket.subject == ACCESS_SUBJECT,
    )
    duplicate = await session.scalar(guest.where(
        FeedbackTicket.created_at >= now - timedelta(days=1),
        func.lower(FeedbackTicket.user_email) == payload.email.lower(),
    ).limit(1))
    if duplicate is None:
        recent = guest.where(FeedbackTicket.created_at >= now - timedelta(minutes=1))
        if await session.scalar(recent.offset(29).limit(1)) is not None:
            raise HTTPException(status_code=429, detail="Please retry later", headers={"Retry-After": "60"})
        # Preserve the original source on retries, even across variants or languages.
        context = {"source": "landing", "language": payload.language}
        if payload.attribution is not None:
            context.update(payload.attribution.model_dump())
        session.add(FeedbackTicket(
            user_email=payload.email,
            kind=FeedbackKind.QUESTION.value,
            subject=ACCESS_SUBJECT,
            body=f"Инструкция для первого запуска. Язык ответа: {payload.language.upper()}.",
            context=context,
        ))
    await session.commit()
    return {"accepted": True}


@router.get("/admin/access-requests/stats", response_model=list[PromoCount], response_model_exclude_none=True)
async def promo_stats(
    _admin: Annotated[User, Depends(require_permission("users.view"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    start: date,
    end: date,
    include_last: bool = False,
) -> list[PromoCount]:
    """Count created requests, regardless of ticket status, over inclusive UTC dates."""
    if not 0 <= (end - start).days < 366 or end == date.max:
        raise HTTPException(422, "Select 1 to 366 calendar days")
    source = FeedbackTicket.context["utm_source"].astext
    content = FeedbackTicket.context["utm_content"].astext
    query = (
        select(source, content, func.count(), func.max(FeedbackTicket.created_at))
        .where(
            FeedbackTicket.user_id.is_(None),
            FeedbackTicket.subject == ACCESS_SUBJECT,
            FeedbackTicket.context["source"].astext == "landing",
            FeedbackTicket.context["utm_campaign"].astext == "markov_vertical",
            source.is_not(None),
            content.is_not(None),
            FeedbackTicket.created_at >= datetime.combine(start, time.min, tzinfo=timezone.utc),
            FeedbackTicket.created_at < datetime.combine(end + timedelta(days=1), time.min, tzinfo=timezone.utc),
        )
        .group_by(source, content)
        .order_by(source, content)
    )
    return [
        PromoCount(source=platform, content=creative, requests=count, last_request=last if include_last else None)
        for platform, creative, count, last in await session.execute(query)
    ]


@router.post("/feedback", response_model=FeedbackRead, status_code=201)
async def submit_feedback(
    payload: FeedbackSubmit,
    user: Annotated[User, Depends(current_active_user)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> FeedbackTicket:
    ticket = FeedbackTicket(
        user_id=user.id,
        user_email=user.email,
        kind=payload.kind.value,
        subject=payload.subject,
        body=payload.body,
        context=payload.context,
    )
    session.add(ticket)
    await session.commit()
    await session.refresh(ticket)
    return ticket


@router.get("/admin/feedback", response_model=list[FeedbackRead])
async def list_feedback(
    _admin: Annotated[User, Depends(require_permission("users.view"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
    status: FeedbackStatus | None = None,
    limit: int = 100,
) -> list[FeedbackTicket]:
    stmt = select(FeedbackTicket)
    if status is not None:
        stmt = stmt.where(FeedbackTicket.status == status.value)
    stmt = stmt.order_by(FeedbackTicket.created_at.desc()).limit(
        max(1, min(limit, 500))
    )
    r = await session.execute(stmt)
    return list(r.scalars().all())


@router.patch("/admin/feedback/{ticket_id}", response_model=FeedbackRead)
async def update_feedback(
    ticket_id: UUID,
    payload: FeedbackUpdate,
    _admin: Annotated[User, Depends(require_permission("users.view"))],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> FeedbackTicket:
    row = await session.get(FeedbackTicket, ticket_id)
    if row is None:
        raise HTTPException(404, "Обращение не найдено")
    if payload.status is not None:
        row.status = payload.status.value
    if payload.admin_notes is not None:
        row.admin_notes = payload.admin_notes
    if payload.external_id is not None:
        row.external_id = payload.external_id
    await session.commit()
    await session.refresh(row)
    return row

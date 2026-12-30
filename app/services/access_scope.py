"""Workspace visibility for list and RAG reads.

Omitting ``workspace_id`` used to mean "return every row". Clients still
omit the parameter, so the compatible fix is to keep the parameter
optional and restrict the result to workspaces the caller belongs to.
A superuser keeps the previous unfiltered admin view.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.models.workspace import WorkspaceMember


async def visible_workspace_ids(session: AsyncSession, user: User) -> list[UUID] | None:
    """Return workspace ids the user may read, or None when the user may read all."""
    if user.is_superuser:
        return None
    rows = await session.execute(
        select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)
    )
    return [row[0] for row in rows.all()]


def row_visible(
    *,
    workspace_id: UUID | None,
    owner_id: UUID | None,
    user_id: UUID,
    allowed: list[UUID] | None,
) -> bool:
    """True when a row is inside the caller's visible set.

    ``allowed is None`` means unrestricted (superuser). A row without a
    workspace stays visible to its creator and to a superuser.
    """
    if allowed is None:
        return True
    if workspace_id is not None:
        return workspace_id in allowed
    return owner_id == user_id


def workspace_filter(column, owner_column, user_id: UUID, allowed: list[UUID] | None):
    """SQLAlchemy filter matching ``row_visible``. None means no extra filter."""
    if allowed is None:
        return None
    legacy = column.is_(None) & (owner_column == user_id)
    if not allowed:
        return legacy
    return or_(column.in_(allowed), legacy)

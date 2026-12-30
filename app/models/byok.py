"""Only identifiers, masked suffixes and policy metadata. Secrets stay on Mac."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Policy(Base):
    __tablename__ = "byok_policy"
    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int]
    document: Mapped[dict] = mapped_column(JSONB)


class History(Base):
    __tablename__ = "byok_history"
    version: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[UUID]
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    event: Mapped[dict] = mapped_column(JSONB)


class Connection(Base):
    __tablename__ = "byok_connections"
    __table_args__ = (UniqueConstraint("id", "user_id", "workspace_id"),)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    node_id: Mapped[UUID] = mapped_column(ForeignKey("runner_nodes.id", ondelete="CASCADE"))
    service: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(64))
    suffix: Mapped[str] = mapped_column(String(4))
    generation: Mapped[UUID]


class Assignment(Base):
    __tablename__ = "byok_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["connection_id", "user_id", "workspace_id"],
            ["byok_connections.id", "byok_connections.user_id", "byok_connections.workspace_id"],
            ondelete="CASCADE",
        ),
    )
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(40), primary_key=True)
    connection_id: Mapped[UUID]
    model: Mapped[str] = mapped_column(String(128))

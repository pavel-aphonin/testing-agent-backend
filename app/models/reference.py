"""System reference dictionaries.

Compact ENUM-like tables for things admins curate centrally:
  - platforms / OS versions / device types — used by the device picker
  - action types — what an agent step can do (per-platform)
  - test data types — categories for test data entries

These are simple key/value tables; tree grouping isn't needed.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class RefPlatform(Base):
    __tablename__ = "ref_platforms"
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)


class RefOsVersion(Base):
    __tablename__ = "ref_os_versions"
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    platform_code: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)


class RefDeviceType(Base):
    __tablename__ = "ref_device_types"
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    platform_code: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)


class RefActionType(Base):
    __tablename__ = "ref_action_types"
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    platform_scope: Mapped[str] = mapped_column(String(50), default="universal", nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # PER-111 v2: JSON Schema for this action's args. Worker builds
    # the dynamic response_format around it so the LLM physically
    # cannot pick the action with wrong arguments. ``{}`` = action
    # takes no args (default for tap / back / etc).
    # Example for swipe:
    #   {"type":"object","required":["direction"],
    #    "properties":{"direction":{"type":"string",
    #      "enum":["up","down","left","right"]}}}
    arguments_schema: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )


class RefTestDataType(Base):
    __tablename__ = "ref_test_data_types"
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class WorkspaceActionSetting(Base):
    """Per-workspace toggle for an action type."""
    __tablename__ = "workspace_action_settings"
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), index=True, nullable=False)
    action_type_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), index=True, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class RefAppCategory(Base):
    """Categories displayed in the app store filter chips + on app cards.

    Admin-curated — used to be hardcoded in the frontend (``integration``,
    ``automation``, etc). Putting them in a table lets ops rename, add,
    disable, or reorder without a deploy. ``icon`` is a free-form emoji or
    icon name consumed by the frontend; ``sort_order`` controls chip order.
    """

    __tablename__ = "ref_app_categories"
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    icon: Mapped[str | None] = mapped_column(String(50), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # System rows (seeded on install) cannot be deleted via the admin
    # UI — the reference-CRUD factory already honours this flag.
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class _StyledRefMixin:
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    color: Mapped[str] = mapped_column(String(32), default="#8c8c8c", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class RefDefectKind(_StyledRefMixin, Base):
    """Configurable defect classification kinds (functional, ui, validation, etc.)."""

    __tablename__ = "ref_defect_kinds"


class RefExplorationMode(_StyledRefMixin, Base):
    """Configurable exploration modes (ai, hybrid, mc, etc.)."""

    __tablename__ = "ref_exploration_modes"


class RefRunStatus(_StyledRefMixin, Base):
    """Configurable run lifecycle status labels and colours."""

    __tablename__ = "ref_run_statuses"


class RefAppStatus(_StyledRefMixin, Base):
    """Configurable app store moderation status labels and colours."""

    __tablename__ = "ref_app_statuses"


class RefLlmProvider(_StyledRefMixin, Base):
    """Configurable LLM / perception runtime providers."""

    __tablename__ = "ref_llm_providers"


class RefDefectStatus(_StyledRefMixin, Base):
    """Configurable defect triage lifecycle statuses (open, confirmed, etc.)."""

    __tablename__ = "ref_defect_statuses"


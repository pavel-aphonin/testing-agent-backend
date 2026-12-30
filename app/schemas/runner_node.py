"""Pydantic schemas for remote macOS RunnerNode management."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

VALID_PROFILE_MODES = ("core_only", "compact_ai", "full_ai")


def default_supported_modes(profile_mode: str | None) -> list[str]:
    mode = (profile_mode or "core_only").strip().lower()
    if mode in ("compact_ai", "full_ai"):
        return ["deterministic", "hybrid", "llm_only"]
    return ["deterministic"]


class RunnerNodeCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    profile_mode: str | None = Field(default="core_only", max_length=32)
    workspace_id: UUID | None = None


class RunnerNodeUpdate(BaseModel):
    is_shared: bool | None = Field(None, strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    is_active: bool | None = None
    profile_mode: str | None = Field(default=None, max_length=32)


class RunnerNodeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID | None = None
    created_by_id: UUID | None = None
    name: str
    is_shared: bool
    token_prefix: str
    profile_mode: str
    status: str
    hostname: str | None = None
    os_info: str | None = None
    chip_name: str | None = None
    ram_gb: int | None = None
    capabilities_json: dict | None = None
    supported_modes: list[str] = Field(default_factory=list)
    current_run_id: UUID | None = None
    last_heartbeat_at: datetime | None = None
    is_active: bool
    created_at: datetime


class RunnerNodeCreatedRead(RunnerNodeRead):
    """Returned once on POST /api/runners — carries raw token and markov:// URI."""

    token: str
    pairing_uri: str
    server_url: str

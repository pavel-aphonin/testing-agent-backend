"""Pydantic schemas for the Run resource."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.run import RunMode


class RunCreate(BaseModel):
    """V1 run creation — requires pre-existing device + manually installed app."""

    bundle_id: str = Field(..., min_length=1, max_length=200)
    device_id: str = Field(..., min_length=1, max_length=200)
    platform: str = Field(default="ios", max_length=20)
    mode: str = Field(default=RunMode.AI.value)
    max_steps: int = Field(default=200, ge=1, le=10000)
    parallel_workers: int = Field(default=1, ge=1, le=4)
    c_puct: float = Field(default=2.0, ge=0.0, le=10.0)
    rollout_depth: int = Field(default=5, ge=0, le=100)


class RunCreateV2(BaseModel):
    """V2 run creation — worker auto-provisions simulator/emulator."""

    # Optional user-supplied name for the run, e.g. "Smoke 2026-04-15".
    # Empty/None = backend will not store anything; UI renders "Запуск от
    # {created_at}" as a fallback.
    title: str | None = Field(default=None, max_length=200)
    # Reference to the uploaded .app.zip / .ipa / .apk (from POST /api/uploads/app)
    app_file_id: str = Field(..., min_length=1, max_length=200)
    local_bundle_id: str | None = Field(None, pattern=r"^[a-zA-Z0-9_.-]{1,200}$")
    local_platform: str | None = Field(None, pattern="^(ios|android)$")
    # Device config ID from the admin-curated list (GET /api/devices)
    device_config_id: UUID
    mode: str = Field(default=RunMode.AI.value)
    # PER-106 #5: which LLM the agent should drive this run with. None
    # tells the backend to fall back to the user's AgentSettings
    # default_llm_model_id. The resolved model is persisted on
    # Run.llm_model_id and shipped to the worker via RunClaimResponse,
    # so per-run model selection is finally honoured end-to-end.
    llm_model_id: UUID | None = None
    max_steps: int = Field(default=200, ge=1, le=10000)
    parallel_workers: int = Field(default=1, ge=1, le=4)
    c_puct: float = Field(default=2.0, ge=0.0, le=10.0)
    rollout_depth: int = Field(default=5, ge=0, le=100)
    # Optional scenarios to run before free exploration (empty = free only).
    # The agent executes scenarios sequentially, then continues with free
    # exploration for the remaining max_steps.
    scenario_ids: list[UUID] = Field(default_factory=list)
    # Optional dedicated entry/auth scenario run first (and optionally snapshotted)
    auth_scenario_id: UUID | None = None
    # Start directly by cloning a saved authenticated baseline simulator UDID
    baseline_udid: str | None = Field(default=None, max_length=64)
    # Capture a reusable authenticated baseline snapshot after entry scenario
    save_baseline_name: str | None = Field(default=None, max_length=200)
    # Explicit vault entries (TestData IDs) permitted for this run.
    test_data_ids: list[UUID] | None = None
    # Property-based testing: probe form validation with edge-case values.
    pbt_enabled: bool = False
    # Workspace this run belongs to. The frontend sends the active
    # workspace from the WorkspaceSwitcher.
    workspace_id: UUID | None = None
    # Run-scoped attribute values: { attribute_id: value }. Backend
    # persists each as an AttributeValue row with entity_type="run"
    # and entity_id=new_run.id.
    attribute_values: dict[str, object] | None = None


class RunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    title: str | None = None
    bundle_id: str
    device_id: str
    platform: str
    mode: str
    # PER-106 #5: surface the resolved model so the UI can show which
    # model produced this run and so reruns can default to the same
    # one. None on runs created before model selection was wired —
    # the worker then falls back to its TA_LLM_MODEL_NAME env var.
    llm_model_id: UUID | None = None
    status: str
    max_steps: int
    parallel_workers: int = 1
    c_puct: float
    rollout_depth: int
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_message: str | None = None
    stats_json: dict | None = None
    # V2 fields
    device_type: str | None = None
    os_version: str | None = None
    app_file_path: str | None = None
    baseline_udid: str | None = None
    save_baseline_name: str | None = None
    auth_scenario_id: UUID | None = None
    # PER-40 / PER-41: replay metadata so the UI can render the
    # "this is a replay of X" / "started from screen Y" banners.
    # All null on regular runs.
    replay_of: UUID | None = None
    started_from_screen_hash: str | None = None
    test_data_ids: list[str] | None = None


class ReplayPathRequest(BaseModel):
    """PER-40: re-run a recorded edge sequence as a brand-new run."""
    edge_ids: list[int] = Field(..., min_length=1, max_length=500)
    # When None — reuse the source run's app_file / device_config.
    app_file_id: str | None = None
    device_config_id: UUID | None = None
    mode: str | None = None  # default = source run's mode
    # When True, exploration continues after the replay finishes;
    # otherwise the run stops once the path is reproduced.
    continue_after_replay: bool = False


class StartFromScreenRequest(BaseModel):
    """PER-41: start a fresh exploration from a chosen screen by
    replaying the navigation path the original run discovered."""
    target_screen_hash: str = Field(..., min_length=1, max_length=64)
    max_steps: int = Field(default=30, ge=1, le=1000)
    mode: str | None = None  # default = source run's mode
    app_file_id: str | None = None
    device_config_id: UUID | None = None


# ── Simulator config schemas (for admin device management) ──

class SimulatorRuntime(BaseModel):
    name: str
    identifier: str
    platform: str

class SimulatorDeviceType(BaseModel):
    name: str
    identifier: str
    platform: str

class SimulatorConfigReport(BaseModel):
    runtimes: list[SimulatorRuntime]
    device_types: list[SimulatorDeviceType]


# ── Device config schemas (admin-curated) ──

class DeviceConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    platform: str
    device_type: str
    device_identifier: str
    os_version: str
    os_identifier: str
    is_active: bool
    created_at: datetime

class DeviceConfigCreate(BaseModel):
    platform: str = Field(..., min_length=1, max_length=50)
    device_type: str = Field(..., min_length=1, max_length=200)
    device_identifier: str = Field(..., min_length=1, max_length=300)
    os_version: str = Field(..., min_length=1, max_length=50)
    os_identifier: str = Field(..., min_length=1, max_length=300)

class DeviceConfigUpdate(BaseModel):
    is_active: bool | None = None


class ScreenRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    screen_id_hash: str
    name: str
    visit_count: int
    screenshot_path: str | None
    first_seen_at: datetime


class EdgeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_screen_hash: str
    target_screen_hash: str
    action_type: str
    action_details_json: dict | None
    success: bool
    step_idx: int
    # Timeline (PER-25). Relative paths under app_uploads_dir; the UI
    # combines them with /api/runs/{id}/file?path=… to fetch.
    screenshot_before_path: str | None = None
    screenshot_after_path: str | None = None
    llm_reasoning: str | None = None
    # PER-36: per-step RAG verdict — the UI shows ✓/⚠/✗ next to the
    # action and a tooltip with the matched snippet.
    rag_verdict_json: dict | None = None
    created_at: datetime


class RunResultRead(BaseModel):
    """Bundled run + its discovered screens and edges for the Results page."""

    run: RunRead
    screens: list[ScreenRead]
    edges: list[EdgeRead]

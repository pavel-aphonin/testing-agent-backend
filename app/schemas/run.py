"""Pydantic schemas for Run and DeviceConfig resources."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.run import RunMode

DeviceKind = Literal["emulator", "physical"]
DeviceScope = Literal["cloud", "local"]
BuildInstallMode = Literal["use_installed", "side_by_side", "replace"]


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
    """V2 run creation — runs on a selected dictionary emulator or physical device."""

    title: str | None = Field(default=None, max_length=200)
    # Device/emulator selected from the dictionary (GET /api/devices)
    device_config_id: UUID
    # Build source & installation strategy:
    # - "use_installed": launch an already-installed build (`installed_bundle_id`) on the device
    # - "side_by_side": install uploaded build (`app_file_id`) alongside existing builds
    # - "replace": overwrite existing build (`installed_bundle_id` or upload's bundle_id)
    install_mode: BuildInstallMode = "side_by_side"
    # Reference to uploaded .app.zip / .ipa / .apk (optional when install_mode="use_installed")
    app_file_id: str | None = Field(default=None, max_length=200)
    # Bundle/package ID of an already-installed build on the chosen emulator/device
    installed_bundle_id: str | None = Field(default=None, max_length=200)
    # Separate explicit option: reset app data/cache/Keychain from previous run before launch
    reset_app_data: bool = False
    local_bundle_id: str | None = Field(None, pattern=r"^[a-zA-Z0-9_.-]{1,200}$")
    byok_connection: UUID | None = None
    byok_generation: UUID | None = None
    byok_model: str | None = Field(None, max_length=128)
    byok_consent: bool = Field(False, strict=True)
    local_platform: str | None = Field(None, pattern="^(ios|android)$")
    mode: str = Field(default=RunMode.AI.value)
    llm_model_id: UUID | None = None
    max_steps: int = Field(default=200, ge=1, le=10000)
    parallel_workers: int = Field(default=1, ge=1, le=4)
    c_puct: float = Field(default=2.0, ge=0.0, le=10.0)
    rollout_depth: int = Field(default=5, ge=0, le=100)
    scenario_ids: list[UUID] = Field(default_factory=list)
    auth_scenario_id: UUID | None = None
    test_data_ids: list[UUID] | None = None
    pbt_enabled: bool = False
    workspace_id: UUID | None = None
    attribute_values: dict[str, object] | None = None


class RunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    title: str | None = None
    bundle_id: str
    device_id: str
    device_config_id: UUID | None = None
    platform: str
    mode: str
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
    defect_count: int | None = None
    device_type: str | None = None
    os_version: str | None = None
    app_file_path: str | None = None
    install_mode: str = "side_by_side"
    reset_app_data: bool = False
    auth_scenario_id: UUID | None = None
    replay_of: UUID | None = None
    started_from_screen_hash: str | None = None
    test_data_ids: list[str] | None = None


class ReplayPathRequest(BaseModel):
    """PER-40: re-run a recorded edge sequence as a brand-new run."""

    edge_ids: list[int] = Field(..., min_length=1, max_length=500)
    app_file_id: str | None = None
    device_config_id: UUID | None = None
    mode: str | None = None
    continue_after_replay: bool = False
    reset_app_data: bool = False


class StartFromScreenRequest(BaseModel):
    """PER-41: start a fresh exploration from a chosen screen."""

    target_screen_hash: str = Field(..., min_length=1, max_length=64)
    max_steps: int = Field(default=30, ge=1, le=1000)
    mode: str | None = None
    app_file_id: str | None = None
    device_config_id: UUID | None = None
    reset_app_data: bool = False


# ── Installed app build & discovered device schemas ──


class InstalledAppBuild(BaseModel):
    bundle_id: str
    base_bundle_id: str | None = None
    app_name: str | None = None
    version: str | None = None
    build_number: str | None = None
    upload_id: str | None = None
    installed_at: str | None = None


class DiscoveredDeviceItem(BaseModel):
    target_udid: str
    name: str
    platform: str
    device_kind: DeviceKind = "emulator"
    device_type: str = ""
    device_identifier: str = ""
    os_version: str = ""
    os_identifier: str = ""
    state: str = "Shutdown"
    runner_node_id: str | None = None
    runner_name: str | None = None
    scope_hint: DeviceScope = "cloud"
    installed_apps: list[InstalledAppBuild] = Field(default_factory=list)


class SimulatorRuntime(BaseModel):
    name: str
    identifier: str
    platform: str


class SimulatorDeviceType(BaseModel):
    name: str
    identifier: str
    platform: str


class SimulatorConfigReport(BaseModel):
    runtimes: list[SimulatorRuntime] = Field(default_factory=list)
    device_types: list[SimulatorDeviceType] = Field(default_factory=list)
    discovered_devices: list[DiscoveredDeviceItem] = Field(default_factory=list)


# ── Device config schemas (dictionary of persistent emulators & physical devices) ──


class DeviceConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str = ""
    device_kind: DeviceKind = "emulator"
    scope: DeviceScope = "cloud"
    workspace_id: UUID | None = None
    owner_user_id: UUID | None = None
    runner_node_id: UUID | None = None
    platform: str
    device_type: str
    device_identifier: str
    os_version: str
    os_identifier: str
    target_udid: str | None = None
    provisioning_state: str = "ready"
    status_detail: str | None = None
    installed_apps: list[InstalledAppBuild] = Field(default_factory=list)
    is_active: bool
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def _populate_derived_fields(cls, data: object) -> object:
        if hasattr(data, "installed_apps_json"):
            raw_apps = getattr(data, "installed_apps_json", None) or []
            raw_name = getattr(data, "name", "") or ""
            dt = getattr(data, "device_type", "") or ""
            os_v = getattr(data, "os_version", "") or ""
            return {
                "id": getattr(data, "id"),
                "name": raw_name.strip() or f"{dt} · {os_v}".strip(" ·"),
                "device_kind": getattr(data, "device_kind", "emulator") or "emulator",
                "scope": getattr(data, "scope", "cloud") or "cloud",
                "workspace_id": getattr(data, "workspace_id", None),
                "owner_user_id": getattr(data, "owner_user_id", None),
                "runner_node_id": getattr(data, "runner_node_id", None),
                "platform": getattr(data, "platform"),
                "device_type": dt,
                "device_identifier": getattr(data, "device_identifier"),
                "os_version": os_v,
                "os_identifier": getattr(data, "os_identifier"),
                "target_udid": getattr(data, "target_udid", None),
                "provisioning_state": getattr(data, "provisioning_state", "ready") or "ready",
                "status_detail": getattr(data, "status_detail", None),
                "installed_apps": raw_apps if isinstance(raw_apps, list) else [],
                "is_active": getattr(data, "is_active", True),
                "created_at": getattr(data, "created_at"),
            }
        if isinstance(data, dict) and "installed_apps" not in data and "installed_apps_json" in data:
            copy = dict(data)
            copy["installed_apps"] = copy.get("installed_apps_json") or []
            return copy
        return data


class DeviceConfigCreate(BaseModel):
    is_active: bool = True
    name: str | None = Field(default=None, max_length=200)
    device_kind: DeviceKind = "emulator"
    scope: DeviceScope = "cloud"
    platform: str = Field(..., min_length=1, max_length=50)
    device_type: str = Field(..., min_length=1, max_length=200)
    device_identifier: str = Field(..., min_length=1, max_length=300)
    os_version: str = Field(..., min_length=1, max_length=50)
    os_identifier: str = Field(..., min_length=1, max_length=300)
    target_udid: str | None = Field(default=None, max_length=200)
    runner_node_id: UUID | None = None
    workspace_id: UUID | None = None


class DeviceConfigUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None
    scope: DeviceScope | None = None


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
    screenshot_before_path: str | None = None
    screenshot_after_path: str | None = None
    llm_reasoning: str | None = None
    rag_verdict_json: dict | None = None
    created_at: datetime


class RunResultRead(BaseModel):
    """Bundled run + its discovered screens and edges for the Results page."""

    run: RunRead
    screens: list[ScreenRead]
    edges: list[EdgeRead]

"""Run + Screen + Edge: the actual exploration data."""

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

if TYPE_CHECKING:
    from app.models.llm_model import LLMModel
    from app.models.user import User


class RunMode(StrEnum):
    AI = "ai"
    MC = "mc"
    HYBRID = "hybrid"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Run(Base):
    """A single exploration session."""

    __tablename__ = "runs"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)

    # Owner
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # User-supplied display name. Optional in the API — if empty we
    # render "Запуск от {created_at}" in the UI. Stored verbatim, no
    # validation beyond length.
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)

    # Target app
    bundle_id: Mapped[str] = mapped_column(String(200), nullable=False)
    device_id: Mapped[str] = mapped_column(String(200), nullable=False)
    platform: Mapped[str] = mapped_column(String(20), default="ios", nullable=False)

    # Configuration
    mode: Mapped[str] = mapped_column(String(20), default=RunMode.AI.value, nullable=False)
    llm_model_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("llm_models.id", ondelete="SET NULL"),
        nullable=True,
    )
    max_steps: Mapped[int] = mapped_column(Integer, default=200, nullable=False)
    parallel_workers: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    c_puct: Mapped[float] = mapped_column(default=2.0, nullable=False)
    rollout_depth: Mapped[int] = mapped_column(Integer, default=5, nullable=False)

    # Lifecycle
    status: Mapped[str] = mapped_column(
        String(20), default=RunStatus.PENDING.value, nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Stats summary (denormalized for fast list queries)
    demo_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stats_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Simulator auto-provisioning (V2 flow). Nullable because the legacy
    # flow (V1) sends a pre-existing device_id and doesn't need these.
    device_type: Mapped[str | None] = mapped_column(String(200), nullable=True)
    os_version: Mapped[str | None] = mapped_column(String(200), nullable=True)
    app_file_path: Mapped[str | None] = mapped_column(Text, nullable=True)

    # PER-162: clone-from-baseline simulator. When set, the worker
    # uses ``simctl clone`` from this UDID instead of ``simctl create
    # + install``. The baseline is a pre-configured iOS simulator
    # (manually: logged into the app, dismissed onboarding, granted
    # permissions) — clone starts in the authorised zone, so
    # post-login scenarios don't have to replay login on every run
    # and don't trigger anti-fraud bans on repeated failed attempts.
    # Mutually exclusive with ``device_type``/``os_version`` —
    # operator picks one path per run.
    baseline_udid: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
    )
    save_baseline_name: Mapped[str | None] = mapped_column(
        String(200), nullable=True,
    )
    auth_scenario_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("scenarios.id", ondelete="SET NULL"),
        nullable=True,
    )

    # PER-40 / PER-41: a re-run of a previously-recorded path. When set,
    # ``replay_actions_json`` carries the action sequence the worker
    # should execute before falling into free exploration; ``replay_of``
    # links back to the source run for provenance / banner display.
    # Both null on regular runs (the common case).
    replay_of: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    replay_actions_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # PER-41 specifically: target screen hash the worker should land on
    # before starting free exploration. Useful for the banner "started
    # from screen X". Falls back to NULL for plain replays (PER-40).
    started_from_screen_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Path on disk for the explorer output dir (graph.json, screenshots, etc.)
    output_dir: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Workspace this run belongs to. Nullable so legacy runs (from before
    # workspaces existed) keep working — new runs always have one.
    workspace_id = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    # Optional scenarios to follow before free exploration. Stored as a JSON
    # array of scenario UUIDs (as strings). Empty list = pure free exploration.
    # When set, the worker expands each scenario into its steps_json and
    # prepends them to the agent's action queue (or injects into the prompt
    # depending on mode). See schemas/scenario.py for the step format.
    scenario_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    # Explicit vault entries (``test_data.id`` UUID strings) the operator
    # checked at run start. ``[]`` = agent receives zero vault entries;
    # ``None`` = legacy run created before per-run vault selection existed.
    test_data_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    # When true, the agent's system prompt includes per-field-type validation
    # variants (empty / overflow / XSS / SQL injection / unicode) so it
    # systematically probes form validation. The DefectDetector then catches
    # "app accepted invalid input" as a P1 validation defect. Adds 5-8x more
    # steps per form, so off by default for free exploration.
    pbt_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="false"
    )

    # Relationships
    screens: Mapped[list["Screen"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    edges: Mapped[list["Edge"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class Screen(Base):
    """One unique screen discovered in a run, identified by accessibility hash."""

    __tablename__ = "screens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    screen_id_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(500), nullable=False)
    visit_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    screenshot_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    elements_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    run: Mapped["Run"] = relationship(back_populates="screens")


class Edge(Base):
    """A transition: action taken on screen A landed on screen B."""

    __tablename__ = "edges"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_screen_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    target_screen_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    action_type: Mapped[str] = mapped_column(String(50), nullable=False)  # tap | type | swipe
    action_details_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    step_idx: Mapped[int] = mapped_column(Integer, nullable=False)
    # Timeline (PER-25): per-edge artefacts the worker captures around
    # the action. ``before`` = the screen the agent saw when it picked
    # the action; ``after`` = what landed afterwards. ``llm_reasoning``
    # is the model's one-line "why I did this" — only populated when
    # the loop ran in HYBRID/AI mode. All three are nullable so older
    # runs (and runs from non-LLM modes) keep loading.
    screenshot_before_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    screenshot_after_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    # PER-36: RAG verdict for the post-action observation. Shape:
    #   {"matched": bool, "score": float, "snippet": str,
    #    "document_id": str | null, "document_title": str | null}
    # NULL when RAG was disabled / unreachable (legacy behaviour).
    rag_verdict_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    run: Mapped["Run"] = relationship(back_populates="edges")

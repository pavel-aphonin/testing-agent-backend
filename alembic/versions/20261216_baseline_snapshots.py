"""Baseline session snapshots + entry profile fields on runs.

Revision ID: 20261216_baseline_snapshots
Revises: 20260527_per193_mod_assign
Create Date: 2026-12-16
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261216_baseline_snapshots"
down_revision = "20260527_per193_mod_assign"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "baseline_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=True,
            index=True,
        ),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("bundle_id", sa.String(length=200), nullable=False, index=True),
        sa.Column(
            "platform",
            sa.String(length=20),
            nullable=False,
            server_default="ios",
        ),
        sa.Column("simulator_udid", sa.String(length=64), nullable=False),
        sa.Column("device_type", sa.String(length=200), nullable=True),
        sa.Column("os_version", sa.String(length=200), nullable=True),
        sa.Column(
            "source_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )

    op.add_column(
        "runs",
        sa.Column("save_baseline_name", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "runs",
        sa.Column(
            "auth_scenario_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("scenarios.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("runs", "auth_scenario_id")
    op.drop_column("runs", "save_baseline_name")
    op.drop_table("baseline_snapshots")

"""Add runner_nodes table for remote macOS Markov Agent clients.

Revision ID: 20261218_runner_nodes
Revises: 20261218_ref_defect_statuses
Create Date: 2026-12-18
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261218_runner_nodes"
down_revision = "20261218_ref_defect_statuses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "runner_nodes" not in existing_tables:
        op.create_table(
            "runner_nodes",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
            ),
            sa.Column(
                "workspace_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column(
                "created_by_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("token_prefix", sa.String(length=28), nullable=False),
            sa.Column("token_hash", sa.String(length=128), nullable=False),
            sa.Column(
                "profile_mode",
                sa.String(length=32),
                nullable=False,
                server_default="core_only",
            ),
            sa.Column(
                "status",
                sa.String(length=32),
                nullable=False,
                server_default="offline",
            ),
            sa.Column("hostname", sa.String(length=255), nullable=True),
            sa.Column("os_info", sa.String(length=255), nullable=True),
            sa.Column("chip_name", sa.String(length=128), nullable=True),
            sa.Column("ram_gb", sa.Integer(), nullable=True),
            sa.Column("capabilities_json", sa.JSON(), nullable=True),
            sa.Column(
                "current_run_id",
                postgresql.UUID(as_uuid=True),
                nullable=True,
            ),
            sa.Column(
                "last_heartbeat_at",
                sa.DateTime(timezone=True),
                nullable=True,
            ),
            sa.Column(
                "is_active",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("true"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )

    existing_indexes = {
        idx["name"] for idx in sa.inspect(bind).get_indexes("runner_nodes")
    }
    if "ix_runner_nodes_workspace_id" not in existing_indexes:
        op.create_index(
            "ix_runner_nodes_workspace_id",
            "runner_nodes",
            ["workspace_id"],
            unique=False,
        )
    if "ix_runner_nodes_token_hash" not in existing_indexes:
        op.create_index(
            "ix_runner_nodes_token_hash",
            "runner_nodes",
            ["token_hash"],
            unique=True,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "runner_nodes" in set(inspector.get_table_names()):
        existing_indexes = {
            idx["name"] for idx in inspector.get_indexes("runner_nodes")
        }
        if "ix_runner_nodes_token_hash" in existing_indexes:
            op.drop_index("ix_runner_nodes_token_hash", table_name="runner_nodes")
        if "ix_runner_nodes_workspace_id" in existing_indexes:
            op.drop_index("ix_runner_nodes_workspace_id", table_name="runner_nodes")
        op.drop_table("runner_nodes")

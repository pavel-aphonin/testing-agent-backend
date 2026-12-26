"""Persistent dictionary devices/emulators (cloud & local, emulator & physical),
coexisting app builds, per-run data reset, and removal of baseline snapshots."""

from alembic import op
import sqlalchemy as sa

revision = "20261226_device_targets"
down_revision = "20261222_demo_quota"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Extend device_configs into persistent dictionary targets
    op.add_column(
        "device_configs",
        sa.Column("name", sa.String(length=200), nullable=False, server_default=""),
    )
    op.add_column(
        "device_configs",
        sa.Column(
            "device_kind",
            sa.String(length=20),
            nullable=False,
            server_default="emulator",
        ),
    )
    op.add_column(
        "device_configs",
        sa.Column(
            "scope",
            sa.String(length=20),
            nullable=False,
            server_default="cloud",
        ),
    )
    op.add_column(
        "device_configs",
        sa.Column(
            "workspace_id",
            sa.UUID(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column(
        "device_configs",
        sa.Column(
            "owner_user_id",
            sa.UUID(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column(
        "device_configs",
        sa.Column(
            "runner_node_id",
            sa.UUID(),
            sa.ForeignKey("runner_nodes.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "device_configs",
        sa.Column("target_udid", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "device_configs",
        sa.Column(
            "provisioning_state",
            sa.String(length=30),
            nullable=False,
            server_default="ready",
        ),
    )
    op.add_column(
        "device_configs",
        sa.Column("status_detail", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "device_configs",
        sa.Column("installed_apps_json", sa.JSON(), nullable=True),
    )

    op.create_index(
        "ix_device_configs_workspace_id", "device_configs", ["workspace_id"]
    )
    op.create_index(
        "ix_device_configs_owner_user_id", "device_configs", ["owner_user_id"]
    )
    op.create_index(
        "ix_device_configs_target_udid", "device_configs", ["target_udid"]
    )

    op.execute(
        """
        UPDATE device_configs
        SET name = TRIM(device_type || ' · ' || os_version),
            owner_user_id = created_by_user_id,
            installed_apps_json = '[]'::json
        WHERE name = '' OR name IS NULL
        """
    )

    # 2. Extend runs with device_config_id, install_mode, reset_app_data
    op.add_column(
        "runs",
        sa.Column(
            "device_config_id",
            sa.UUID(),
            sa.ForeignKey("device_configs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "runs",
        sa.Column(
            "install_mode",
            sa.String(length=30),
            nullable=False,
            server_default="side_by_side",
        ),
    )
    op.add_column(
        "runs",
        sa.Column(
            "reset_app_data",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_index("ix_runs_device_config_id", "runs", ["device_config_id"])

    # 3. Drop legacy baseline_snapshots crutch
    op.execute("DROP TABLE IF EXISTS baseline_snapshots CASCADE")
    op.execute("ALTER TABLE runs DROP COLUMN IF EXISTS baseline_udid")
    op.execute("ALTER TABLE runs DROP COLUMN IF EXISTS save_baseline_name")


def downgrade() -> None:
    op.add_column(
        "runs", sa.Column("baseline_udid", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "runs", sa.Column("save_baseline_name", sa.String(length=200), nullable=True)
    )
    op.drop_index("ix_runs_device_config_id", table_name="runs")
    op.drop_column("runs", "reset_app_data")
    op.drop_column("runs", "install_mode")
    op.drop_column("runs", "device_config_id")

    op.drop_index("ix_device_configs_target_udid", table_name="device_configs")
    op.drop_index("ix_device_configs_owner_user_id", table_name="device_configs")
    op.drop_index("ix_device_configs_workspace_id", table_name="device_configs")
    op.drop_column("device_configs", "installed_apps_json")
    op.drop_column("device_configs", "status_detail")
    op.drop_column("device_configs", "provisioning_state")
    op.drop_column("device_configs", "target_udid")
    op.drop_column("device_configs", "runner_node_id")
    op.drop_column("device_configs", "owner_user_id")
    op.drop_column("device_configs", "workspace_id")
    op.drop_column("device_configs", "scope")
    op.drop_column("device_configs", "device_kind")
    op.drop_column("device_configs", "name")

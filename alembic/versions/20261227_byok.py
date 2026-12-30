"""Personal model permissions. Never store provider secrets in PostgreSQL."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261227_byok"
down_revision = "20261226_device_targets"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "byok_policy",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("document", JSONB, nullable=False),
        sa.CheckConstraint("id = 1"),
    )
    op.execute("INSERT INTO byok_policy VALUES (1, 1, '{}'::jsonb)")
    op.create_table(
        "byok_history",
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("actor", sa.Uuid, nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("event", JSONB, nullable=False),
    )
    op.create_table(
        "byok_connections",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "node_id", sa.Uuid, sa.ForeignKey("runner_nodes.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "user_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "workspace_id",
            sa.Uuid,
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("service", sa.String(64), nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("suffix", sa.String(4), nullable=False),
        sa.Column("generation", sa.Uuid, nullable=False),
        sa.UniqueConstraint("id", "user_id", "workspace_id"),
    )
    op.create_index("byok_owner", "byok_connections", ["user_id", "workspace_id"])
    op.create_table(
        "byok_assignments",
        sa.Column("user_id", sa.Uuid, primary_key=True),
        sa.Column("workspace_id", sa.Uuid, primary_key=True),
        sa.Column("role", sa.String(40), primary_key=True),
        sa.Column("connection_id", sa.Uuid, nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.ForeignKeyConstraint(
            ["connection_id", "user_id", "workspace_id"],
            ["byok_connections.id", "byok_connections.user_id", "byok_connections.workspace_id"],
            ondelete="CASCADE",
        ),
    )
    op.add_column("runs", sa.Column("byok_selection", sa.JSON, nullable=True))


def downgrade():
    op.drop_column("runs", "byok_selection")
    for table in ("byok_assignments", "byok_connections", "byok_history", "byok_policy"):
        op.drop_table(table)

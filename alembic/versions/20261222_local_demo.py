"""Local demo runs and bounded private report previews."""
from alembic import op
import sqlalchemy as sa

revision = "20261222_local_demo"
down_revision = "20261218_runner_nodes"
branch_labels = None
depends_on = None


def upgrade():
    # Older deployed databases may already have these two model fields.
    # Do not remove them on rollback, since prior application versions use them.
    op.execute("ALTER TABLE runs ADD COLUMN IF NOT EXISTS parallel_workers INTEGER NOT NULL DEFAULT 1")
    op.execute("ALTER TABLE runs ADD COLUMN IF NOT EXISTS test_data_ids JSON")
    op.add_column("runs", sa.Column("demo_sequence", sa.Integer(), nullable=True))
    op.create_table(
        "demo_previews",
        sa.Column("run_id", sa.UUID(), sa.ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("jpeg", sa.LargeBinary(), nullable=False),
    )
    op.create_index("ix_demo_finished", "runs", ["finished_at"],
                    postgresql_where=sa.text("demo_sequence IS NOT NULL"))


def downgrade():
    op.drop_index("ix_demo_finished", table_name="runs")
    op.drop_table("demo_previews")
    op.drop_column("runs", "demo_sequence")

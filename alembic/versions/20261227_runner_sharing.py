"""New Mac pairings are private until their owner shares the runner."""

import sqlalchemy as sa
from alembic import op

revision = "20261227_runner_sharing"
down_revision = "20261227_byok"
branch_labels = depends_on = None


def upgrade():
    # Existing team runners must keep accepting queued workspace jobs.
    op.add_column(
        "runner_nodes",
        sa.Column("is_shared", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.alter_column("runner_nodes", "is_shared", server_default=sa.false())


def downgrade():
    op.drop_column("runner_nodes", "is_shared")

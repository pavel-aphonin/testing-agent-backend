"""Optional profile name for the workspace menu and member list."""

import sqlalchemy as sa
from alembic import op

revision = "20261229_profile_name"
down_revision = "20261227_runner_sharing"
branch_labels = depends_on = None


def upgrade():
    op.add_column("users", sa.Column("full_name", sa.String(120), nullable=True))


def downgrade():
    op.drop_column("users", "full_name")

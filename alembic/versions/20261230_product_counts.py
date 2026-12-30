"""Daily aggregate counters only. No user, device, workspace or run identifiers."""

import sqlalchemy as sa

from alembic import op

revision = "20261230_product_counts"
down_revision = "20261230_help_editor"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "product_counts",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("source", sa.String(3), primary_key=True),
        sa.Column("event", sa.String(48), primary_key=True),
        sa.Column("outcome", sa.String(16), primary_key=True),
        sa.Column("latency", sa.String(16), primary_key=True),
        sa.Column("total", sa.BigInteger(), nullable=False),
    )


def downgrade():
    op.drop_table("product_counts")

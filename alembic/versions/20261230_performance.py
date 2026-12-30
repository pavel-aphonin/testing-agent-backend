"""Bounded histograms for browser measurements and API time to response headers."""

import sqlalchemy as sa

from alembic import op

revision = "20261230_performance"
down_revision = "20261230_product_counts"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "performance_counts",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("source", sa.String(3), primary_key=True),
        sa.Column("metric", sa.String(255), primary_key=True),
        sa.Column("status", sa.SmallInteger(), primary_key=True),
        sa.Column("bucket", sa.BigInteger(), primary_key=True),
        sa.Column("total", sa.BigInteger(), nullable=False),
        sa.Column("peak", sa.BigInteger(), nullable=False),
    )


def downgrade():
    op.drop_table("performance_counts")

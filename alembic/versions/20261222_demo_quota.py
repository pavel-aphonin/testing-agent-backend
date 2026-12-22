"""Monthly local demo usage survives report removal."""
import sqlalchemy as sa
from alembic import op

revision = "20261222_demo_quota"
down_revision = "20261222_local_demo"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "demo_usage",
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("month", sa.Date(), primary_key=True),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.CheckConstraint("used BETWEEN 1 AND 5", name="ck_demo_usage_range"),
    )
    op.execute("""
        INSERT INTO demo_usage(user_id, month, used)
        SELECT user_id, date_trunc('month', created_at AT TIME ZONE 'UTC')::date,
               least(count(*), 5)
        FROM runs
        WHERE demo_sequence IS NOT NULL AND user_id IS NOT NULL
        GROUP BY 1, 2
    """)


def downgrade():
    op.drop_table("demo_usage")

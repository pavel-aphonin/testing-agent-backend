"""Editable, localized help with optimistic concurrency."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261230_help_editor"
down_revision = "20261229_profile_name"
branch_labels = depends_on = None


def upgrade():
    op.add_column("help_articles", sa.Column("translations", JSONB, nullable=True))
    op.add_column("help_articles", sa.Column("revision", sa.Integer, nullable=False, server_default="1"))


def downgrade():
    op.drop_column("help_articles", "revision")
    op.drop_column("help_articles", "translations")

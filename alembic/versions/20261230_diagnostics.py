"""Short-lived request profiles, active account days, deduplicated incidents."""

from alembic import op

revision = "20261230_diagnostics"
down_revision = "20261230_performance"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE request_profiles (
        recorded_at timestamptz NOT NULL DEFAULT now(),
        trace_id uuid NOT NULL, parent_id varchar(16), route varchar(255) NOT NULL,
        status smallint NOT NULL, elapsed_ms bigint NOT NULL, init_ms bigint NOT NULL,
        db_ms bigint NOT NULL, queries int NOT NULL, cold boolean NOT NULL,
        sent int NOT NULL, received int NOT NULL, profile jsonb NOT NULL
    )""")
    op.execute("CREATE INDEX profiles_time ON request_profiles(recorded_at)")
    op.execute("CREATE INDEX profiles_trace ON request_profiles(trace_id)")
    op.execute("""CREATE TABLE activity_days (
        day date NOT NULL, actor bytea NOT NULL, PRIMARY KEY(day,actor)
    )""")
    op.execute("""CREATE TABLE diagnostic_alerts (
        window_start timestamptz NOT NULL, reason text NOT NULL, route text NOT NULL,
        hits int NOT NULL, PRIMARY KEY(window_start, reason, route)
    )""")


def downgrade():
    for table in ("diagnostic_alerts", "activity_days", "request_profiles"):
        op.drop_table(table)

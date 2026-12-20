"""Operator settings that change without a redeploy (pricing mode).

Additive: one new table. Absent rows mean "use the environment default".

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "app_settings" in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(320), nullable=True),
        sa.PrimaryKeyConstraint("key", name="pk_app_settings"),
    )
    if bind.dialect.name == "postgresql":
        # Keep it away from Supabase's public API roles, like the other admin tables.
        op.execute("ALTER TABLE app_settings ENABLE ROW LEVEL SECURITY")
        op.execute("""
            DO $$
            DECLARE r text;
            BEGIN
                FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                        EXECUTE format('REVOKE ALL ON app_settings FROM %I', r);
                    END IF;
                END LOOP;
            END $$
        """)


def downgrade() -> None:
    op.drop_table("app_settings")

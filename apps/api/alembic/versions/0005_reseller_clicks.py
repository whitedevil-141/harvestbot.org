"""Clicks on reseller links, totalled per link and day.

Additive: one new table.

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "reseller_clicks" in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        "reseller_clicks",
        sa.Column("reseller_id", sa.String(36), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("link", sa.String(16), nullable=False),
        sa.Column("clicks", sa.BigInteger(), nullable=False),
        sa.Column("visitors", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("reseller_id", "day", "link", name="pk_reseller_clicks"),
        sa.ForeignKeyConstraint(["reseller_id"], ["resellers.id"], name="fk_reseller_clicks_reseller_id_resellers"),
        sa.CheckConstraint("link IN ('website','discord')", name="link_valid"),
    )
    if bind.dialect.name == "postgresql":
        # Keep it away from Supabase's public API roles, like the other admin tables.
        op.execute("ALTER TABLE reseller_clicks ENABLE ROW LEVEL SECURITY")
        op.execute("""
            DO $$
            DECLARE r text;
            BEGIN
                FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                        EXECUTE format('REVOKE ALL ON reseller_clicks FROM %I', r);
                    END IF;
                END LOOP;
            END $$
        """)


def downgrade() -> None:
    op.drop_table("reseller_clicks")

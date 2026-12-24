"""Reseller program: partners, who they referred, commissions and payouts.

Additive: four new tables. verified_payments and discord_users are not touched,
so the running API and the Discord bot are unaffected while this runs.

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TABLES = ("resellers", "reseller_referrals", "reseller_commissions", "reseller_payouts")


def upgrade() -> None:
    bind = op.get_bind()
    if "resellers" in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        "resellers",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("discord_id", sa.String(32)),
        sa.Column("rates", sa.JSON),
        sa.Column("note", sa.Text),
        sa.Column("portal_key_hash", sa.String(64), nullable=False),
        sa.Column("discord_role_id", sa.String(32)),
        sa.Column("discord_invite_code", sa.String(64)),
        sa.Column("payout_method", sa.String(16)),
        sa.Column("payout_address", sa.String(128)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(320)),
        sa.PrimaryKeyConstraint("id", name="pk_resellers"),
        sa.UniqueConstraint("code", name="uq_resellers_code"),
        sa.UniqueConstraint("portal_key_hash", name="uq_resellers_portal_key_hash"),
        sa.UniqueConstraint("discord_role_id", name="uq_resellers_discord_role_id"),
        # The naming convention expands these to ck_<table>_<name>.
        sa.CheckConstraint("status IN ('active','paused')", name="status_valid"),
    )
    op.create_table(
        "reseller_referrals",
        sa.Column("discord_id", sa.String(32), nullable=False),
        sa.Column("reseller_id", sa.String(36), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("username", sa.String(100)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("discord_id", name="pk_reseller_referrals"),
        sa.ForeignKeyConstraint(["reseller_id"], ["resellers.id"], name="fk_reseller_referrals_reseller_id_resellers"),
        sa.CheckConstraint("source IN ('discord_invite','website','manual')", name="source_valid"),
    )
    op.create_index("ix_reseller_referrals_reseller_id", "reseller_referrals", ["reseller_id"])
    op.create_table(
        "reseller_commissions",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("reseller_id", sa.String(36), nullable=False),
        sa.Column("payment_id", sa.BigInteger, nullable=False),
        sa.Column("discord_id", sa.String(32)),
        sa.Column("plan_id", sa.String(16), nullable=False),
        sa.Column("sale_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("rate_pct", sa.Numeric(5, 2), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_reseller_commissions"),
        sa.UniqueConstraint("payment_id", name="uq_reseller_commissions_payment_id"),
        sa.ForeignKeyConstraint(["reseller_id"], ["resellers.id"], name="fk_reseller_commissions_reseller_id_resellers"),
    )
    op.create_index("ix_reseller_commissions_reseller_id", "reseller_commissions", ["reseller_id"])
    op.create_table(
        "reseller_payouts",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("reseller_id", sa.String(36), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("address", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_by", sa.String(320)),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("resolved_by", sa.String(320)),
        sa.Column("tx_reference", sa.String(128)),
        sa.Column("note", sa.Text),
        sa.PrimaryKeyConstraint("id", name="pk_reseller_payouts"),
        sa.ForeignKeyConstraint(["reseller_id"], ["resellers.id"], name="fk_reseller_payouts_reseller_id_resellers"),
        sa.CheckConstraint("status IN ('requested','paid','rejected')", name="status_valid"),
        sa.CheckConstraint("amount > 0", name="amount_positive"),
    )
    op.create_index("ix_reseller_payouts_reseller_id", "reseller_payouts", ["reseller_id"])
    op.create_index(
        "uq_reseller_payouts_one_open",
        "reseller_payouts",
        ["reseller_id"],
        unique=True,
        postgresql_where=sa.text("status = 'requested'"),
        sqlite_where=sa.text("status = 'requested'"),
    )
    if bind.dialect.name == "postgresql":
        # Keep them away from Supabase's public API roles, like the other admin tables.
        for table in TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"""
            DO $$
            DECLARE r text;
            BEGIN
                FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                        EXECUTE format('REVOKE ALL ON {", ".join(TABLES)} FROM %I', r);
                    END IF;
                END LOOP;
            END $$
        """)


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)

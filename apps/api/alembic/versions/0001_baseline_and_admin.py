"""Baseline the shared payment tables and add the admin tables.

PRODUCTION SAFETY. `verified_payments` and `discord_users` already exist in the
live database and are shared with the Discord bot, so this migration:

* creates them only when absent (fresh dev/CI databases),
* otherwise only ADDS columns, each nullable or defaulted, so every existing
  row and every existing reader keeps working,
* never drops, renames or retypes anything.

The new admin tables get row level security switched on with no policies and
their anon/authenticated grants revoked. Supabase exposes the public schema over
PostgREST, so a new table without this would be readable with the public anon
key -- and these hold password hashes and session tokens. The backend connects
as the table owner, which bypasses RLS.

Enabling RLS on the three pre-existing tables is deliberately NOT done here: it
would cut off any other client using the anon key (the Discord bot), so it is a
separate, manual step -- see apps/api/docs/rls.sql.

Revision ID: 0001
Revises:
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

NEW_TABLES = ("admin_users", "admin_sessions", "auth_attempts", "audit_log")


def _columns(inspector, table: str) -> set[str]:
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing = set(insp.get_table_names())
    pg = bind.dialect.name == "postgresql"

    # --- verified_payments --------------------------------------------------
    if "verified_payments" not in existing:
        op.create_table(
            "verified_payments",
            sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
            sa.Column("reference_id", sa.Text, nullable=False, unique=True),
            sa.Column("order_id", sa.Text),
            sa.Column("transaction_id", sa.Text),
            sa.Column("amount", sa.Numeric, nullable=False),
            sa.Column("coin", sa.Text, nullable=False),
            sa.Column("network", sa.Text),
            sa.Column("key", sa.Text, nullable=False, server_default=""),
            sa.Column(
                "verified_at", sa.DateTime(timezone=True), nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.CheckConstraint("length(trim(reference_id)) > 0", name="reference_not_blank"),
        )

    cols = _columns(sa.inspect(bind), "verified_payments")
    additions = [
        ("status", sa.Column("status", sa.String(16), nullable=False, server_default="completed")),
        ("source", sa.Column("source", sa.String(16), nullable=False, server_default="auto")),
        ("note", sa.Column("note", sa.Text)),
        ("created_by", sa.Column("created_by", sa.String(36))),
        ("voided_at", sa.Column("voided_at", sa.DateTime(timezone=True))),
        ("voided_by", sa.Column("voided_by", sa.String(36))),
        ("void_reason", sa.Column("void_reason", sa.Text)),
    ]
    for name, column in additions:
        if name not in cols:
            op.add_column("verified_payments", column)

    has_status_check = bind.execute(sa.text(
        "SELECT 1 FROM pg_constraint WHERE conname = 'ck_verified_payments_status_valid'"
    )).first() if pg else None
    if not has_status_check:
        op.create_check_constraint(
            # The metadata naming convention prefixes this to ck_verified_payments_status_valid.
            "status_valid", "verified_payments",
            "status IN ('pending','completed','voided')",
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_verified_payments_verified_at "
        "ON verified_payments (verified_at)"
    )

    # --- discord_users ------------------------------------------------------
    if "discord_users" not in existing:
        op.create_table(
            "discord_users",
            sa.Column("discord_id", sa.Text, primary_key=True),
            sa.Column("paid", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("paid_at", sa.DateTime(timezone=True)),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.Column("username", sa.Text),
        )

    # --- admin tables -------------------------------------------------------
    op.create_table(
        "admin_users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("totp_secret", sa.String(64)),
        sa.Column("totp_enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "admin_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("csrf_token", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("ip", sa.String(64)),
        sa.Column("user_agent", sa.String(300)),
    )
    op.create_index("ix_admin_sessions_user_id", "admin_sessions", ["user_id"])
    op.create_table(
        "auth_attempts",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("ip", sa.String(64), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("succeeded", sa.Boolean, nullable=False),
    )
    op.create_index("ix_auth_attempts_ip_created", "auth_attempts", ["ip", "created_at"])
    op.create_index("ix_auth_attempts_email_created", "auth_attempts", ["email", "created_at"])
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("actor_id", sa.String(36)),
        sa.Column("actor_email", sa.String(320)),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(32)),
        sa.Column("entity_id", sa.String(128)),
        sa.Column("reason", sa.Text),
        sa.Column("before", sa.JSON),
        sa.Column("after", sa.JSON),
        sa.Column("ip", sa.String(64)),
    )
    op.create_index("ix_audit_log_created_at", "audit_log", ["created_at"])
    op.create_index("ix_audit_log_entity", "audit_log", ["entity_type", "entity_id"])

    if pg:
        # Append-only audit trail.
        op.execute("""
            CREATE FUNCTION audit_log_immutable() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'audit_log is append-only';
            END;
            $$ LANGUAGE plpgsql
        """)
        op.execute("""
            CREATE TRIGGER audit_log_no_update_delete
            BEFORE UPDATE OR DELETE ON audit_log
            FOR EACH ROW EXECUTE FUNCTION audit_log_immutable()
        """)
        # Lock the new tables away from Supabase's public API roles.
        for table in NEW_TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute("""
            DO $$
            DECLARE r text;
            BEGIN
                FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                        EXECUTE format(
                            'REVOKE ALL ON admin_users, admin_sessions, auth_attempts, audit_log FROM %I', r);
                    END IF;
                END LOOP;
            END $$
        """)


def downgrade() -> None:
    """Drops only what this migration created. The additive columns on the
    shared payment tables are left in place on purpose: removing them could
    destroy void/audit data, and nothing else depends on their absence."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS audit_log_no_update_delete ON audit_log")
        op.execute("DROP FUNCTION IF EXISTS audit_log_immutable()")
    for table in ("audit_log", "auth_attempts", "admin_sessions", "admin_users"):
        op.drop_table(table)

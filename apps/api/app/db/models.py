"""ORM models.

`verified_payments` and `discord_users` already exist in production and are
shared with the Discord bot, so the model matches their live shape and every
change to them is additive (see alembic/versions/0001_*). The admin tables are
new.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, BigIntPK, TZDateTime, new_id, utcnow

# --- payments ---------------------------------------------------------------

STATUS_PENDING = "pending"  # reference claimed, license not yet issued
STATUS_COMPLETED = "completed"  # license issued / payment recorded
STATUS_VOIDED = "voided"  # removed by an admin; the reference stays burned

SOURCE_AUTO = "auto"
SOURCE_MANUAL = "manual"


class VerifiedPayment(Base):
    """One row per consumed payment reference.

    `reference_id` is UNIQUE: that constraint, not a read-then-write check, is
    what makes a payment single-use. Rows are never deleted -- removing a
    transaction voids it, because deleting would free the reference to be
    replayed for another license.
    """

    __tablename__ = "verified_payments"
    __table_args__ = (
        CheckConstraint("length(trim(reference_id)) > 0", name="reference_not_blank"),
        CheckConstraint("status IN ('pending','completed','voided')", name="status_valid"),
        Index("ix_verified_payments_verified_at", "verified_at"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    reference_id: Mapped[str] = mapped_column(Text, unique=True)
    order_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    transaction_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric)
    coin: Mapped[str] = mapped_column(Text)
    network: Mapped[str | None] = mapped_column(Text, nullable=True)
    key: Mapped[str] = mapped_column(Text, default="", server_default="")
    verified_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, server_default=text("CURRENT_TIMESTAMP"))

    # Added by 0001. Existing rows are 'completed' / 'auto'.
    status: Mapped[str] = mapped_column(String(16), default=STATUS_COMPLETED, server_default=STATUS_COMPLETED)
    source: Mapped[str] = mapped_column(String(16), default=SOURCE_AUTO, server_default=SOURCE_AUTO)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    voided_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    voided_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    void_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class DiscordUser(Base):
    __tablename__ = "discord_users"

    discord_id: Mapped[str] = mapped_column(Text, primary_key=True)
    paid: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    paid_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, server_default=text("CURRENT_TIMESTAMP"))
    username: Mapped[str | None] = mapped_column(Text, nullable=True)


# --- admin ------------------------------------------------------------------


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True)  # stored lowercased
    password_hash: Mapped[str] = mapped_column(Text)
    totp_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)

    sessions: Mapped[list["AdminSession"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class AdminSession(Base):
    """A server-side login. The cookie carries a random token; only its SHA-256
    is stored, so a database leak does not yield usable sessions."""

    __tablename__ = "admin_sessions"
    __table_args__ = (Index("ix_admin_sessions_user_id", "user_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("admin_users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime)  # absolute cap
    revoked_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)

    user: Mapped[AdminUser] = relationship(back_populates="sessions")


class AuthAttempt(Base):
    """Login attempts, the source of truth for throttling."""

    __tablename__ = "auth_attempts"
    __table_args__ = (
        Index("ix_auth_attempts_ip_created", "ip", "created_at"),
        Index("ix_auth_attempts_email_created", "email", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    ip: Mapped[str] = mapped_column(String(64))
    email: Mapped[str] = mapped_column(String(320))
    succeeded: Mapped[bool] = mapped_column(Boolean)


class AuditLog(Base):
    """Append-only record of admin actions. On Postgres a trigger rejects
    UPDATE and DELETE (see 0001)."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_created_at", "created_at"),
        Index("ix_audit_log_entity", "entity_type", "entity_id"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    entity_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    before: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AppSetting(Base):
    """Operator-controlled settings that change without a redeploy.

    One row per key. An absent row means "use the environment default", so a
    fresh database behaves exactly as before this table existed.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
    updated_by: Mapped[str | None] = mapped_column(String(320), nullable=True)


# --- resellers --------------------------------------------------------------
#
# All of this lives in new tables. Nothing is added to verified_payments or
# discord_users, so checkout keeps working on a database that has not run
# migration 0003 yet.

RESELLER_ACTIVE = "active"
RESELLER_PAUSED = "paused"  # links stop earning; the balance stays payable

REFERRAL_DISCORD = "discord_invite"
REFERRAL_WEBSITE = "website"
REFERRAL_MANUAL = "manual"

PAYOUT_REQUESTED = "requested"
PAYOUT_PAID = "paid"
PAYOUT_REJECTED = "rejected"


class Reseller(Base):
    """A partner who brings in customers for a commission. Never deleted, only
    paused: their sales and payouts are financial records."""

    __tablename__ = "resellers"
    __table_args__ = (CheckConstraint("status IN ('active','paused')", name="status_valid"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    #: The ?ref= value: always the Discord invite's own code, so a partner has one
    #: code everywhere. Random and never shown until the invite exists.
    code: Mapped[str] = mapped_column(String(32), unique=True)
    #: Codes of replaced invites. Website links already published keep counting.
    old_codes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    name: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16), default=RESELLER_ACTIVE)
    #: The reseller's own Discord account, so their own purchases earn nothing.
    discord_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: plan id -> percent, only for plans that differ from the program default.
    rates: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: SHA-256 of the partner-page key. The key itself is shown once.
    portal_key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    #: The invite grants this role on join; holding it is what identifies who
    #: brought a member in (see modules/resellers/attribution.py).
    discord_role_id: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    discord_invite_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: Where the last payout request asked to be paid, to prefill the next one.
    payout_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    payout_address: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    created_by: Mapped[str | None] = mapped_column(String(320), nullable=True)


class ResellerReferral(Base):
    """Which reseller brought a customer in. The primary key makes it permanent
    and exclusive: the first reseller recorded for a Discord account keeps it."""

    __tablename__ = "reseller_referrals"
    __table_args__ = (
        Index("ix_reseller_referrals_reseller_id", "reseller_id"),
        CheckConstraint("source IN ('discord_invite','website','manual')", name="source_valid"),
    )

    discord_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    reseller_id: Mapped[str] = mapped_column(ForeignKey("resellers.id"))
    source: Mapped[str] = mapped_column(String(16))
    username: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class ResellerClicks(Base):
    """Clicks on a reseller's links, one row per link and day. Only totals: nothing
    about who clicked is kept. Browsers report them, so they inform and never pay."""

    __tablename__ = "reseller_clicks"
    __table_args__ = (CheckConstraint("link IN ('website','discord')", name="link_valid"),)

    reseller_id: Mapped[str] = mapped_column(ForeignKey("resellers.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)  # UTC
    link: Mapped[str] = mapped_column(String(16), primary_key=True)
    clicks: Mapped[int] = mapped_column(BigInteger)
    #: Clicks by browsers that had not used this link before on this day.
    visitors: Mapped[int] = mapped_column(BigInteger)


class ResellerCommission(Base):
    """One credited sale. The rate and amount are frozen at the time of sale, so
    changing a rate never rewrites what was already earned.

    Whether it counts is decided by the payment's own status, so removing a
    transaction takes its commission back and restoring it returns it.
    """

    __tablename__ = "reseller_commissions"
    __table_args__ = (Index("ix_reseller_commissions_reseller_id", "reseller_id"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    reseller_id: Mapped[str] = mapped_column(ForeignKey("resellers.id"))
    #: verified_payments.id. Not a foreign key: that table is shared with other
    #: clients and a constraint would change what they may do with it.
    payment_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    discord_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    plan_id: Mapped[str] = mapped_column(String(16))
    sale_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    rate_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class ResellerPayout(Base):
    __tablename__ = "reseller_payouts"
    __table_args__ = (
        CheckConstraint("status IN ('requested','paid','rejected')", name="status_valid"),
        CheckConstraint("amount > 0", name="amount_positive"),
        Index("ix_reseller_payouts_reseller_id", "reseller_id"),
        # At most one open request each. The database decides, so two requests
        # racing each other cannot both reserve the same balance.
        Index(
            "uq_reseller_payouts_one_open",
            "reseller_id",
            unique=True,
            postgresql_where=text("status = 'requested'"),
            sqlite_where=text("status = 'requested'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    reseller_id: Mapped[str] = mapped_column(ForeignKey("resellers.id"))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    method: Mapped[str] = mapped_column(String(16))
    address: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default=PAYOUT_REQUESTED)
    requested_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    #: The admin who opened it, or NULL when the reseller asked for it.
    requested_by: Mapped[str | None] = mapped_column(String(320), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(320), nullable=True)
    #: Proof of payment: the transaction hash or Binance order id.
    tx_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

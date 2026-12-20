"""ORM models.

`verified_payments` and `discord_users` already exist in production and are
shared with the Discord bot, so the model matches their live shape and every
change to them is additive (see alembic/versions/0001_*). The admin tables are
new.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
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

"""Application configuration.

Everything is environment-driven so one image runs unchanged across dev,
staging and prod. Every field has a blank/no-op default so `Settings()` never
raises; what a live deployment actually needs is validated in the lifespan
(see `config_problems`), where dev and prod can be told apart.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _blank_to_none(v: object) -> object:
    return None if isinstance(v, str) and not v.strip() else v


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Some fields carry a validation_alias for a legacy env name; without
        # this they would accept ONLY the alias and `Settings(field=...)` (how
        # the tests build one) would raise.
        populate_by_name=True,
    )

    # ---- App ---------------------------------------------------------------
    app_name: str = "HarvestBot API"
    environment: Literal["dev", "staging", "prod"] = "dev"
    log_level: str = "INFO"

    # ---- Database ----------------------------------------------------------
    # Postgres (Supabase) in deployment, e.g.
    #   postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres
    # `postgresql://` is rewritten to the asyncpg driver; sqlite+aiosqlite:// is
    # accepted for local dev and the test suite.
    database_url: str = ""
    db_pool_size: int = 5
    db_max_overflow: int = 5

    # ---- Browser access ----------------------------------------------------
    # Explicit origins only: the admin session is a credentialed cookie, which
    # a wildcard origin cannot carry. These are also the origins an admin
    # state-changing request may come from (see modules/auth/deps.py).
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000,https://harvestbot.org,https://www.harvestbot.org"

    # ---- Admin sessions ----------------------------------------------------
    # Opaque tokens stored hashed server-side. Sliding idle timeout, hard
    # absolute cap.
    session_idle_seconds: int = 60 * 60 * 12
    session_absolute_seconds: int = 60 * 60 * 24 * 7
    session_cookie_name: str = "hb_session"
    # Blank = host-only cookie (dev). In prod set `.harvestbot.org` so the
    # cookie minted by api.harvestbot.org is same-site for harvestbot.org.
    session_cookie_domain: str = ""
    # Tri-state: blank auto-detects (Secure in prod, off elsewhere).
    session_cookie_secure: bool | None = None
    totp_issuer: str = "HarvestBot"

    # Login throttling (persisted, so it survives restarts and replicas).
    login_window_seconds: int = 15 * 60
    login_max_failures_per_identity: int = 5  # per (ip, email)
    login_max_failures_per_ip: int = 20  # per ip, any email
    login_max_failures_per_email: int = 20  # per email, any ip (defeats rotating source addresses)

    # ---- Payments ----------------------------------------------------------
    # None auto-detects from credentials; an explicit false makes the payment
    # routes answer 503 (what the test suite uses).
    payments_enabled: bool | None = None
    pricing_mode: Literal["promo", "regular", "both"] = "promo"

    binance_api_key: str = Field("", validation_alias=AliasChoices("BINANCE_API_KEY", "API_KEY"))
    binance_api_secret: str = Field("", validation_alias=AliasChoices("BINANCE_API_SECRET", "API_SECRET"))
    cmc_api_key: str = ""
    cmc_price_ttl_seconds: int = 86400

    keyauth_api_url: str = Field("", validation_alias=AliasChoices("KEYAUTH_API_URL", "API_URL"))
    keyauth_seller_key: str = Field("", validation_alias=AliasChoices("KEYAUTH_SELLER_KEY", "SELLER_KEY"))
    keyauth_cache_ttl_seconds: int = 30
    keyauth_stale_max_seconds: int = 600
    keyauth_refresh_timeout_seconds: float = 6.0

    # Shared secret for the machine-to-machine /vars/resources route.
    payment_app_secret: str = Field("", validation_alias=AliasChoices("PAYMENT_APP_SECRET", "APP_SECRET"))

    discord_webhook_url: str = ""
    discord_client_id: str = ""
    discord_client_secret: str = ""
    discord_redirect_uri: str = ""
    discord_bot_token: str = ""
    discord_guild_id: str = Field("", validation_alias=AliasChoices("DISCORD_GUILD_ID", "GUILD_ID"))
    discord_premium_role_id: str = Field(
        "", validation_alias=AliasChoices("DISCORD_PREMIUM_ROLE_ID", "PREMIUM_ROLE_ID")
    )
    discord_api_base: str = "https://discord.com/api"

    # ---- Resellers ---------------------------------------------------------
    # Public address of the website, used to build referral and partner links.
    site_url: str = "https://harvestbot.org"
    # Channel the reseller invites open. Blank = the server's system or rules channel.
    discord_invite_channel_id: str = ""
    # How often to record members who joined through a reseller invite and take the
    # tracking role off them. 0 = never (they keep the role, which checkout reads).
    reseller_sync_seconds: int = 60

    verify_timeout_seconds: float = 25.0
    verify_concurrency_limit: int = 20

    # ---- Rate limiting (names kept stable for operators) -------------------
    rate_limit_enabled: bool = True
    rate_limit_window_seconds: int = 60
    rate_limit_max_requests: int = 60
    verify_rl_window_seconds: int = 60
    verify_rl_max_requests: int = 5
    convert_rl_window_seconds: int = 60
    convert_rl_max_requests: int = 30
    stats_rl_window_seconds: int = 60
    stats_rl_max_requests: int = 60
    vars_rl_window_seconds: int = 60
    vars_rl_max_requests: int = 30
    discord_login_rl_window_seconds: int = 60
    discord_login_rl_max_requests: int = 20
    discord_callback_rl_window_seconds: int = 60
    discord_callback_rl_max_requests: int = 10
    webhook_rl_window_seconds: int = 60
    webhook_rl_max_requests: int = 60
    health_rl_window_seconds: int = 60
    health_rl_max_requests: int = 120
    root_rl_window_seconds: int = 60
    root_rl_max_requests: int = 120
    #: Generous: many viewers of one video can share a mobile carrier's address.
    referral_click_rl_window_seconds: int = 60
    referral_click_rl_max_requests: int = 120
    admin_login_rl_window_seconds: int = 60
    admin_login_rl_max_requests: int = 10

    # ---- validators --------------------------------------------------------
    @field_validator("payments_enabled", "session_cookie_secure", mode="before")
    @classmethod
    def _blank_means_auto(cls, v: object) -> object:
        """`PAYMENTS_ENABLED=` (blank) means "no opinion", not a malformed bool."""
        return _blank_to_none(v)

    @field_validator("pricing_mode", mode="before")
    @classmethod
    def _normalize_pricing_mode(cls, v: object) -> object:
        if not isinstance(v, str):
            return v
        return v.strip().lower() or "promo"

    # ---- derived -----------------------------------------------------------
    @property
    def discord_guild_configured(self) -> bool:
        return bool(self.discord_bot_token and self.discord_guild_id)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

    @property
    def cookie_secure(self) -> bool:
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return self.environment == "prod"

    @property
    def async_database_url(self) -> str:
        """The configured URL with an async driver."""
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://") :]
        if url.startswith("postgresql://"):
            url = "postgresql+asyncpg://" + url[len("postgresql://") :]
        return url

    @property
    def payments_configured(self) -> bool:
        return bool(self.binance_api_key and self.binance_api_secret and self.database_url)

    @property
    def payments_active(self) -> bool:
        if self.payments_enabled is None:
            return self.payments_configured
        return self.payments_enabled

    def config_problems(self) -> list[str]:
        """Configuration gaps, as human-readable strings. Never raises."""
        problems: list[str] = []
        if not self.database_url:
            problems.append("DATABASE_URL missing: admin login and payments cannot run")
        if self.environment == "prod" and not self.session_cookie_domain:
            problems.append(
                "SESSION_COOKIE_DOMAIN blank in prod: the admin cookie will be "
                "host-only on the API host (use .harvestbot.org)"
            )
        if self.payments_active:
            if not self.binance_api_key or not self.binance_api_secret:
                problems.append("BINANCE_API_KEY / BINANCE_API_SECRET missing")
            if not self.keyauth_api_url or not self.keyauth_seller_key:
                problems.append(
                    "KEYAUTH_API_URL / KEYAUTH_SELLER_KEY missing: license generation and the stats endpoint will fail"
                )
            if not self.cmc_api_key:
                problems.append("CMC_API_KEY missing: USD->LTC quoting will fail")
        if not self.payment_app_secret:
            problems.append("PAYMENT_APP_SECRET blank: /vars/resources will reject every request")
        return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()

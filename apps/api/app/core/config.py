"""Application configuration.

All settings are environment-driven so the same image runs unchanged across
dev / staging / prod. Every field defaults to a blank/no-op value so that
constructing `Settings()` never raises — validation of what a live deployment
actually needs happens in the lifespan, where it can distinguish dev from prod.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_ADMIN_COOKIE_SAMESITE = "lax"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Several payment fields were renamed on the way in and carry a
        # validation_alias. Without this, such a field accepts ONLY the alias,
        # so `Settings(binance_api_key=...)` — how every test builds one —
        # would raise instead of populating it.
        populate_by_name=True,
    )

    # ---- App ---------------------------------------------------------------
    app_name: str = "Binance Payment Gateway"
    environment: Literal["dev", "staging", "prod"] = "dev"
    log_level: str = "INFO"
    debug: bool = False

    # ---- Security / CORS ---------------------------------------------------
    # Not "*": the gateway serves a browser frontend and the admin session
    # cookie, and a wildcard origin cannot carry credentials. See
    # _configure_cors in app/main.py.
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000,https://harvestbot.org"

    # ---- Admin API ---------------------------------------------------------
    # Cookie-authenticated operator surface (verified payments, ops actions).
    # Set ADMIN_PASSWORD_HASH in production; ADMIN_PASSWORD is a dev shortcut.
    # If neither is set the admin API refuses every login (fail closed).
    admin_password: str = ""
    admin_password_hash: str = ""
    # Signs the session cookie. Blank -> a random per-process value, which
    # logs everyone out on restart. Set it explicitly for a stable session.
    admin_session_secret: str = ""
    admin_session_ttl_seconds: int = 60 * 60 * 12
    # Admin session cookie controls. Defaults keep the cookie on the same site
    # (Lax, no Secure flag in dev). For a cross-origin admin UI served from a
    # different domain, set ADMIN_COOKIE_SAMESITE=none and ADMIN_COOKIE_SECURE=true
    # over HTTPS. SameSite=None requires Secure=True or the browser will reject it.
    admin_cookie_samesite: str = _DEFAULT_ADMIN_COOKIE_SAMESITE
    admin_cookie_secure: bool | None = None
    # Cookie Domain attribute. Blank (default) means host-only: the cookie is
    # bound to the exact host that set it. Set it to a registrable domain with a
    # leading dot (e.g. `.harvestbot.org`) when one login must be honoured across
    # sibling subdomains — here so the login this gateway mints at
    # api.harvestbot.org is also sent to the split-out chatbot at
    # chatbot.harvestbot.org. Leave blank for single-host deployments.
    admin_cookie_domain: str = ""
    # Admin frontend dev server origin, added to CORS so `npm run dev` can
    # reach the API. This service serves no frontend itself.
    dashboard_origin: str = "http://localhost:5173"

    # ---- Payments ----------------------------------------------------------
    # Every field below defaults to a blank/no-op value so that constructing
    # Settings() never raises. The gateway used to fail at import time on
    # missing credentials, which made the app unimportable — and the test
    # suite unrunnable — on any machine without production secrets. Validation
    # now happens in the lifespan, where it can distinguish dev from prod.
    #
    # Tri-state: None auto-detects from the credentials, an explicit false
    # runs the API with the payment routes returning 503 (what tests use).
    payments_enabled: bool | None = None

    @field_validator("payments_enabled", mode="before")
    @classmethod
    def _blank_means_auto(cls, v: object) -> object:
        """Treat `PAYMENTS_ENABLED=` as unset.

        Leaving a var blank is the obvious way to express "no opinion", but
        pydantic reads '' as a malformed bool and refuses to build Settings at
        all — taking the whole app down over an empty line in .env.
        """
        return None if isinstance(v, str) and not v.strip() else v

    # Which price list is accepted: "promo", "regular", or "both". See
    # app/services/payments/plans.py.
    pricing_mode: Literal["promo", "regular", "both"] = "promo"

    @field_validator("pricing_mode", mode="before")
    @classmethod
    def _normalize_pricing_mode(cls, v: object) -> object:
        """Case-insensitive; blank falls back to the default."""
        if not isinstance(v, str):
            return v
        normalized = v.strip().lower()
        return normalized or "promo"

    @field_validator("admin_cookie_samesite", mode="before")
    @classmethod
    def _normalize_samesite(cls, v: object) -> object:
        """Env vars are often uppercase; normalize and validate values.

        An empty value falls back to the default.
        """
        if not isinstance(v, str):
            return v
        normalized = v.strip().lower()
        if not normalized:
            return _DEFAULT_ADMIN_COOKIE_SAMESITE
        allowed = {"lax", "strict", "none"}
        if normalized not in allowed:
            raise ValueError(f"ADMIN_COOKIE_SAMESITE must be one of {allowed}")
        return normalized

    @field_validator("admin_cookie_secure", mode="before")
    @classmethod
    def _blank_cookie_secure_means_auto(cls, v: object) -> object:
        """Treat `ADMIN_COOKIE_SECURE=` as unset so it defaults by environment."""
        return None if isinstance(v, str) and not v.strip() else v

    # Renamed from API_KEY / API_SECRET. The old name sat one character from
    # `api_keys` above, where a typo in either direction silently produces a
    # working-but-wrong config.
    binance_api_key: str = Field(
        "", validation_alias=AliasChoices("BINANCE_API_KEY", "API_KEY")
    )
    binance_api_secret: str = Field(
        "", validation_alias=AliasChoices("BINANCE_API_SECRET", "API_SECRET")
    )

    # Was hardcoded in payment_service.py. Billable, and in git history.
    cmc_api_key: str = ""
    cmc_price_ttl_seconds: int = 86400

    keyauth_api_url: str = Field(
        "", validation_alias=AliasChoices("KEYAUTH_API_URL", "API_URL")
    )
    keyauth_seller_key: str = Field(
        "", validation_alias=AliasChoices("KEYAUTH_SELLER_KEY", "SELLER_KEY")
    )
    keyauth_cache_ttl_seconds: int = 30
    keyauth_stale_max_seconds: int = 600
    keyauth_refresh_timeout_seconds: float = 6.0

    supabase_url: str = ""
    supabase_key: str = ""  # service role, backend only

    # Was hardcoded at main.py:44 and compared with `!=`.
    payment_app_secret: str = Field(
        "", validation_alias=AliasChoices("PAYMENT_APP_SECRET", "APP_SECRET")
    )

    discord_webhook_url: str = ""
    discord_client_id: str = ""
    discord_client_secret: str = ""
    discord_redirect_uri: str = ""
    discord_bot_token: str = ""
    discord_guild_id: str = Field(
        "", validation_alias=AliasChoices("DISCORD_GUILD_ID", "GUILD_ID")
    )
    discord_premium_role_id: str = Field(
        "", validation_alias=AliasChoices("DISCORD_PREMIUM_ROLE_ID", "PREMIUM_ROLE_ID")
    )
    discord_api_base: str = "https://discord.com/api"

    email_user: str = ""
    email_pass: str = ""
    imap_server: str = ""

    verify_timeout_seconds: float = 25.0
    verify_concurrency_limit: int = 20

    # ---- Rate limiting -----------------------------------------------------
    # Env names are kept byte-identical to the gateway's previous os.getenv
    # calls so no operator-visible tuning changes.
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

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def admin_auth_configured(self) -> bool:
        return bool(self.admin_password_hash or self.admin_password)

    @property
    def admin_cookie_secure_value(self) -> bool:
        """True when the admin session cookie should carry the Secure flag.

        Explicit ADMIN_COOKIE_SECURE overrides the environment-based default.
        """
        if self.admin_cookie_secure is not None:
            return self.admin_cookie_secure
        return self.environment == "prod"

    @property
    def payments_configured(self) -> bool:
        """Whether the credentials a payment flow cannot run without are set."""
        return bool(
            self.binance_api_key
            and self.binance_api_secret
            and self.supabase_url
            and self.supabase_key
        )

    @property
    def payments_active(self) -> bool:
        if self.payments_enabled is None:
            return self.payments_configured
        return self.payments_enabled

    def payment_config_problems(self) -> list[str]:
        """Report configuration gaps without raising.

        Returns human-readable problems; the caller decides severity. The
        gateway previously raised RuntimeError at import for the first four of
        these, which is the right behaviour in prod and the wrong one
        everywhere else.
        """
        problems: list[str] = []
        if not self.binance_api_key or not self.binance_api_secret:
            problems.append("BINANCE_API_KEY / BINANCE_API_SECRET missing")
        if not self.supabase_url or not self.supabase_key:
            problems.append("SUPABASE_URL / SUPABASE_KEY missing")
        if not self.keyauth_api_url or not self.keyauth_seller_key:
            problems.append(
                "KEYAUTH_API_URL / KEYAUTH_SELLER_KEY missing: license "
                "generation and the stats endpoint will fail"
            )
        if not self.payment_app_secret:
            problems.append(
                "PAYMENT_APP_SECRET is blank: the legacy admin endpoints will "
                "reject every request (fail closed)"
            )
        if not self.cmc_api_key:
            problems.append("CMC_API_KEY missing: USD->LTC quoting will fail")
        return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()

"""Admin authentication: login, sessions, CSRF, throttling, 2FA."""

from __future__ import annotations

import pyotp
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, create_schema, seed_admin, sql

LOGIN = "/api/admin/auth/login"


@pytest.fixture
def anon(app_env, db_path):
    seed_admin()
    with TestClient(create_app()) as c:
        yield c


def _login(c, password=ADMIN_PASSWORD, email=ADMIN_EMAIL, **extra):
    return c.post(LOGIN, json={"email": email, "password": password, **extra})


class TestLogin:
    def test_success_sets_an_httponly_cookie_and_returns_a_csrf_token(self, anon):
        r = _login(anon)
        assert r.status_code == 200
        body = r.json()
        assert body["authenticated"] and body["user"]["email"] == ADMIN_EMAIL
        assert body["csrf_token"]
        cookie = r.headers["set-cookie"].lower()
        assert "hb_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
        # The session token must not leak into the body.
        assert "hb_session" not in r.text

    def test_email_is_case_insensitive(self, anon):
        assert _login(anon, email=ADMIN_EMAIL.upper()).status_code == 200

    def test_wrong_password_and_unknown_email_look_identical(self, anon):
        wrong = _login(anon, password="nope-nope-nope")
        ghost = _login(anon, email="ghost@example.com")
        assert wrong.status_code == ghost.status_code == 401
        assert wrong.json() == ghost.json()

    def test_only_a_hash_of_the_session_token_is_stored(self, anon, db_path):
        _login(anon)
        token = anon.cookies.get("hb_session")
        stored = sql(db_path, "SELECT token_hash FROM admin_sessions")[0][0]
        assert token and stored != token and len(stored) == 64

    def test_me_reports_signed_out_without_an_error(self, anon):
        r = anon.get("/api/admin/auth/me")
        assert r.status_code == 200 and r.json() == {
            "authenticated": False,
            "user": None,
            "csrf_token": None,
            "expires_at": None,
        }

    def test_the_password_is_hashed_with_argon2id(self, anon, db_path):
        assert sql(db_path, "SELECT password_hash FROM admin_users")[0][0].startswith("$argon2id$")


class TestThrottling:
    def test_repeated_failures_lock_the_identity_even_for_the_right_password(self, anon):
        for _ in range(5):
            assert _login(anon, password="wrong-wrong-wrong").status_code == 401
        r = _login(anon)  # correct password, but throttled
        assert r.status_code == 429
        assert int(r.headers["Retry-After"]) > 0

    def test_a_forged_forwarded_for_header_does_not_dodge_the_throttle(self, anon):
        """Each guess claims a fresh source address. The limiter must key on the
        socket peer, not on a header the attacker controls."""
        for i in range(5):
            r = anon.post(
                LOGIN,
                json={"email": ADMIN_EMAIL, "password": "wrong-wrong-wrong"},
                headers={"X-Forwarded-For": f"203.0.113.{i}", "X-Real-IP": f"198.51.100.{i}"},
            )
            assert r.status_code == 401
        r = anon.post(
            LOGIN,
            json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
            headers={"X-Forwarded-For": "203.0.113.250"},
        )
        assert r.status_code == 429

    def test_failures_from_many_addresses_still_lock_one_account(self, anon, db_path):
        """A distributed guesser spreads attempts over many IPs, so no single
        (ip, email) bucket fills. The per-account cap catches it."""
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for i in range(20):
            sql(
                db_path,
                "INSERT INTO auth_attempts (created_at, ip, email, succeeded) VALUES (?,?,?,0)",
                (now, f"198.51.100.{i}", ADMIN_EMAIL),
            )
        assert _login(anon).status_code == 429  # the real password, from a fresh address

    def test_other_accounts_are_unaffected_by_that_lock(self, anon, db_path):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for i in range(20):
            sql(
                db_path,
                "INSERT INTO auth_attempts (created_at, ip, email, succeeded) VALUES (?,?,?,0)",
                (now, f"198.51.100.{i}", "someone-else@example.com"),
            )
        assert _login(anon).status_code == 200

    def test_a_good_login_forgives_earlier_typos(self, anon):
        for _ in range(3):
            _login(anon, password="wrong-wrong-wrong")
        assert _login(anon).status_code == 200
        for _ in range(4):  # the budget is fresh again
            assert _login(anon, password="wrong-wrong-wrong").status_code == 401

    def test_throttle_state_survives_a_restart(self, app_env, db_path):
        seed_admin()
        with TestClient(create_app()) as c:
            for _ in range(5):
                _login(c, password="wrong-wrong-wrong")
        with TestClient(create_app()) as c:  # a "restarted" process
            assert _login(c).status_code == 429


class TestGuard:
    def test_protected_routes_require_a_session(self, anon):
        assert anon.get("/api/admin/transactions").status_code == 401
        assert anon.get("/api/admin/audit").status_code == 401
        assert anon.get("/api/admin/overview").status_code == 401

    def test_state_changes_need_the_csrf_token(self, anon):
        _login(anon)
        r = anon.post("/api/admin/auth/logout-all")
        assert r.status_code == 403 and "CSRF" in r.json()["detail"]

    def test_a_wrong_csrf_token_is_rejected(self, anon):
        _login(anon)
        r = anon.post("/api/admin/auth/logout-all", headers={"X-CSRF-Token": "forged"})
        assert r.status_code == 403

    def test_a_foreign_origin_is_rejected_even_with_the_token(self, anon):
        csrf = _login(anon).json()["csrf_token"]
        r = anon.post(
            "/api/admin/auth/logout-all",
            headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example"},
        )
        assert r.status_code == 403 and "Origin" in r.json()["detail"]

    def test_an_allowed_origin_passes(self, anon):
        csrf = _login(anon).json()["csrf_token"]
        r = anon.post(
            "/api/admin/auth/logout-all",
            headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:3000"},
        )
        assert r.status_code == 204

    def test_login_from_a_foreign_origin_is_rejected(self, anon):
        r = anon.post(
            LOGIN,
            json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
            headers={"Origin": "https://evil.example"},
        )
        assert r.status_code == 403

    def test_cors_allows_credentials_for_the_site_only(self, anon):
        ok = anon.options(LOGIN, headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST"})
        assert ok.headers["access-control-allow-origin"] == "http://localhost:3000"
        assert ok.headers["access-control-allow-credentials"] == "true"
        bad = anon.options(LOGIN, headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
        assert "access-control-allow-origin" not in bad.headers


class TestSessions:
    def test_logout_revokes_the_session_server_side(self, anon):
        csrf = _login(anon).json()["csrf_token"]
        token = anon.cookies.get("hb_session")
        assert anon.post("/api/admin/auth/logout").status_code == 204
        # Replaying the old cookie must fail: the token is dead, not just forgotten.
        anon.cookies.set("hb_session", token)
        assert anon.get("/api/admin/transactions").status_code == 401
        assert anon.get("/api/admin/auth/me").json()["authenticated"] is False
        assert csrf  # (token was valid before logout)

    def test_logout_all_ends_every_session(self, anon, app_env):
        _login(anon)
        with TestClient(create_app()) as other:
            _login(other)
            other_token = other.cookies.get("hb_session")
        csrf = anon.get("/api/admin/auth/me").json()["csrf_token"]
        assert anon.post("/api/admin/auth/logout-all", headers={"X-CSRF-Token": csrf}).status_code == 204
        anon.cookies.set("hb_session", other_token)
        assert anon.get("/api/admin/transactions").status_code == 401

    def test_idle_sessions_expire(self, anon, db_path):
        _login(anon)
        sql(db_path, "UPDATE admin_sessions SET last_seen_at = datetime('now', '-13 hours')")
        assert anon.get("/api/admin/transactions").status_code == 401

    def test_sessions_have_an_absolute_lifetime(self, anon, db_path):
        _login(anon)
        sql(db_path, "UPDATE admin_sessions SET expires_at = datetime('now', '-1 minute')")
        assert anon.get("/api/admin/transactions").status_code == 401

    def test_activity_keeps_a_session_alive(self, anon, db_path):
        _login(anon)
        sql(db_path, "UPDATE admin_sessions SET last_seen_at = datetime('now', '-11 hours')")
        assert anon.get("/api/admin/transactions").status_code == 200  # touches last_seen
        sql(db_path, "UPDATE admin_sessions SET created_at = datetime('now', '-2 days')")
        assert anon.get("/api/admin/transactions").status_code == 200

    def test_a_disabled_account_loses_access_immediately(self, anon, db_path):
        _login(anon)
        sql(db_path, "UPDATE admin_users SET is_active = 0")
        assert anon.get("/api/admin/transactions").status_code == 401
        assert _login(anon).status_code == 401

    def test_sessions_can_be_listed_and_revoked(self, anon, app_env):
        _login(anon)
        with TestClient(create_app()) as other:
            _login(other)
        csrf = anon.get("/api/admin/auth/me").json()["csrf_token"]
        listed = anon.get("/api/admin/auth/sessions").json()
        assert len(listed) == 2 and sum(s["current"] for s in listed) == 1
        victim = next(s for s in listed if not s["current"])
        assert (
            anon.delete(f"/api/admin/auth/sessions/{victim['id']}", headers={"X-CSRF-Token": csrf}).status_code == 204
        )
        assert len(anon.get("/api/admin/auth/sessions").json()) == 1


class TestPasswordChange:
    NEW = "a brand new passphrase 42"

    def _csrf(self, c):
        return {"X-CSRF-Token": c.get("/api/admin/auth/me").json()["csrf_token"]}

    def test_changes_the_password_and_ends_other_sessions(self, anon, app_env):
        _login(anon)
        with TestClient(create_app()) as other:
            _login(other)
            r = anon.post(
                "/api/admin/auth/change-password",
                headers=self._csrf(anon),
                json={"current_password": ADMIN_PASSWORD, "new_password": self.NEW},
            )
            assert r.status_code == 204
            assert other.get("/api/admin/transactions").status_code == 401  # kicked out
        assert anon.get("/api/admin/transactions").status_code == 200  # this one stays
        assert _login(anon, password=ADMIN_PASSWORD).status_code == 401
        assert _login(anon, password=self.NEW).status_code == 200

    def test_requires_the_current_password(self, anon):
        _login(anon)
        r = anon.post(
            "/api/admin/auth/change-password",
            headers=self._csrf(anon),
            json={"current_password": "wrong-wrong-wrong", "new_password": self.NEW},
        )
        assert r.status_code == 400

    def test_enforces_the_password_policy(self, anon):
        _login(anon)
        r = anon.post(
            "/api/admin/auth/change-password",
            headers=self._csrf(anon),
            json={"current_password": ADMIN_PASSWORD, "new_password": "short"},
        )
        assert r.status_code == 422


class TestTwoFactor:
    def _csrf(self, c):
        return {"X-CSRF-Token": c.get("/api/admin/auth/me").json()["csrf_token"]}

    def _enable(self, c):
        secret = c.post("/api/admin/auth/totp/setup", headers=self._csrf(c)).json()["secret"]
        r = c.post("/api/admin/auth/totp/enable", headers=self._csrf(c), json={"code": pyotp.TOTP(secret).now()})
        assert r.status_code == 204
        return secret

    def test_setup_does_not_enforce_until_a_code_is_confirmed(self, anon):
        _login(anon)
        anon.post("/api/admin/auth/totp/setup", headers=self._csrf(anon))
        anon.post("/api/admin/auth/logout")
        assert _login(anon).status_code == 200  # not enabled yet

    def test_enabled_2fa_is_required_at_login(self, anon):
        _login(anon)
        secret = self._enable(anon)
        anon.post("/api/admin/auth/logout")

        missing = _login(anon)
        assert missing.status_code == 401 and missing.json()["detail"] == "totp_required"
        assert _login(anon, totp_code="000000").status_code == 401
        assert _login(anon, totp_code=pyotp.TOTP(secret).now()).status_code == 200

    def test_a_wrong_code_counts_toward_the_throttle(self, anon):
        _login(anon)
        self._enable(anon)
        anon.post("/api/admin/auth/logout")
        for _ in range(5):
            assert _login(anon, totp_code="000000").status_code == 401
        assert _login(anon, totp_code="000000").status_code == 429

    def test_disabling_needs_the_password_and_a_code(self, anon):
        _login(anon)
        secret = self._enable(anon)
        bad = anon.post(
            "/api/admin/auth/totp/disable",
            headers=self._csrf(anon),
            json={"password": "wrong-wrong-wrong", "code": pyotp.TOTP(secret).now()},
        )
        assert bad.status_code == 400
        ok = anon.post(
            "/api/admin/auth/totp/disable",
            headers=self._csrf(anon),
            json={"password": ADMIN_PASSWORD, "code": pyotp.TOTP(secret).now()},
        )
        assert ok.status_code == 204


def test_the_cookie_is_secure_and_domain_scoped_in_prod(app_env, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("ENVIRONMENT", "prod")
    monkeypatch.setenv("SESSION_COOKIE_DOMAIN", ".harvestbot.org")
    get_settings.cache_clear()
    seed_admin()
    with TestClient(create_app(), base_url="https://api.harvestbot.org") as c:
        cookie = _login(c).headers["set-cookie"].lower()
    assert "secure" in cookie and "domain=.harvestbot.org" in cookie and "httponly" in cookie


def test_the_cli_creates_an_admin_that_can_log_in(app_env, capsys):
    import sys
    from unittest import mock

    from app import cli

    create_schema()
    with mock.patch.object(sys, "argv", ["cli", "create-admin", "ops@example.com", "--password", ADMIN_PASSWORD]):
        with pytest.raises(SystemExit) as exit_:
            cli.main()
    assert exit_.value.code == 0
    with TestClient(create_app()) as c:
        assert _login(c, email="ops@example.com").status_code == 200


def test_clear_throttle_unlocks_an_account_locked_by_someone_elses_guesses(app_env, db_path, capsys):
    from unittest import mock

    from app import cli

    seed_admin()
    with TestClient(create_app()) as c:
        for _ in range(5):
            _login(c, password="wrong-wrong-wrong")
        assert _login(c).status_code == 429  # locked, even for the owner

    with mock.patch("sys.argv", ["app.cli", "clear-throttle", ADMIN_EMAIL.upper()]), pytest.raises(SystemExit) as done:
        cli.main()
    assert done.value.code == 0
    assert "Cleared 5" in capsys.readouterr().out

    with TestClient(create_app()) as c:
        assert _login(c).status_code == 200

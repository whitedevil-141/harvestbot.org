"""The reseller program: who gets credit for a sale, what they are owed, and how
they are paid. Runs the real endpoints against a small in-memory Discord server
that behaves as its API documents invites with roles to behave."""

from __future__ import annotations

import json
import time
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app.container import get_payments
from app.core.config import Settings, get_settings
from app.db.base import utcnow
from app.integrations.discord_guild import DiscordError, DiscordGuild
from app.main import create_app
from app.modules.resellers.attribution import sync_members
from app.modules.resellers.wallets import valid_address
from app.tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, seed_admin, sql
from app.tests.test_payments_api import FakeBinance, FakePayments

ADMIN = "/api/admin/resellers"
PARTNER = "/api/website/partner"
TRON = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
LTC = "LM2WMpR1Rp6j3Sa59cMXMs1SPzj9eXpGc1"

BUYER = "100000000000000001"
OTHER = "100000000000000002"
OWNER = "100000000000000009"


class FakeDiscord:
    """One Discord server. Joining through an invite grants that invite's roles."""

    def __init__(self):
        self.roles: dict[str, str] = {}
        self.invites: dict[str, list[str]] = {}
        self.members: dict[str, dict] = {}
        self.fail: dict[str, int] = {}  # path fragment -> status to answer with
        self.attach_roles = True
        self.invite_extra: dict = {}
        self.before_removal = lambda user: None
        self.oauth_user = {"id": BUYER, "username": "buyer"}

    def join(self, user_id: str, invite: str | None = None, *, bot: bool = False) -> None:
        roles = self.invites[invite.rsplit("/", 1)[-1]] if invite else []
        self.members[user_id] = {
            "user": {"id": user_id, "username": f"user{user_id[-1]}", "bot": bot},
            "roles": list(roles),
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path.removeprefix("/api"), request.method
        for fragment, code in self.fail.items():
            if fragment in path:
                return httpx.Response(code, json={"message": "nope"})
        if path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "t"})
        if path == "/users/@me":
            return httpx.Response(200, json=self.oauth_user)
        assert request.headers["authorization"] == "Bot bot-token"
        if path == "/guilds/77":
            return httpx.Response(200, json={"system_channel_id": "55"})
        if path == "/guilds/77/roles":
            if method == "GET":
                return httpx.Response(200, json=[{"id": i, "name": n} for i, n in self.roles.items()])
            body = json.loads(request.content)
            assert body["permissions"] == "0", "a tracking role must grant nothing"
            role = str(900 + len(self.roles))
            self.roles[role] = body["name"]
            return httpx.Response(200, json={"id": role})
        if path == "/channels/55/invites":
            body = json.loads(request.content)
            assert (body["max_age"], body["max_uses"], body["unique"]) == (0, 0, True)
            code = f"Inv{len(self.invites) + 1}"
            self.invites[code] = body["role_ids"] if self.attach_roles else []
            made = {"code": code, "max_age": 0, "max_uses": 0, "expires_at": None}
            made["roles"] = [{"id": r} for r in self.invites[code]]
            return httpx.Response(200, json=made | self.invite_extra)
        if path == "/guilds/77/members":
            after, limit = int(request.url.params["after"]), int(request.url.params["limit"])
            ids = sorted((i for i in self.members if int(i) > after), key=int)[:limit]
            return httpx.Response(200, json=[self.members[i] for i in ids])
        if method == "DELETE" and "/roles/" in path:
            user, role = path.split("/")[4], path.split("/")[6]
            self.before_removal(user)
            if user not in self.members:
                return httpx.Response(404, json={"message": "Unknown Member"})
            self.members[user]["roles"].remove(role)
            return httpx.Response(204)
        if path.startswith("/guilds/77/members/"):
            member = self.members.get(path.rsplit("/", 1)[-1])
            if method == "PUT":
                return httpx.Response(204)
            return httpx.Response(200, json=member) if member else httpx.Response(404, json={})
        raise AssertionError(f"unexpected Discord call: {method} {path}")


class World:
    """The app, an admin session, checkout and Discord, wired together."""

    def __init__(self, client: TestClient, discord: FakeDiscord, payments: FakePayments, db_path):
        self.c, self.discord, self.payments, self.db = client, discord, payments, db_path
        self._tx = 0

    def set_rates(self, minimum="10", **rates):
        full = {"7d": "10", "15d": "10", "30d": "20", "lifetime": "30"} | rates
        r = self.c.put(f"{ADMIN}/program", json={"rates": full, "min_payout": minimum})
        assert r.status_code == 200, r.text

    def reseller(self, name="Alice", **body) -> dict:
        r = self.c.post(ADMIN, json={"name": name, **body})
        assert r.status_code == 201, r.text
        out = r.json()
        return out["reseller"] | {"key": out["portal_url"].split("#key=")[1], "invite_error": out["invite_error"]}

    def buy(self, discord_id=None, ref=None, amount=6, tx=None, **extra) -> str:
        self._tx += 1
        tx = tx or f"tx-{self._tx}"
        self.payments.binance._amount = Decimal(amount)
        body = {"tx_id": tx, "coin": "USDT", "discord_id": discord_id, "ref": ref, **extra}
        r = self.c.post("/api/website/payments/verify", json=body)
        assert r.status_code == 200 and r.json()["key"], r.text
        self.settle(tx)
        return tx

    def settle(self, tx: str) -> None:
        """Commission is recorded in the background; wait until nothing is pending."""
        from app.integrations import notifications

        for _ in range(200):
            if not notifications._pending:
                return
            time.sleep(0.01)
        raise AssertionError(f"background work for {tx} never finished")

    def stats(self, reseller: dict) -> dict:
        return self.detail(reseller)["reseller"]["stats"]

    def detail(self, reseller: dict) -> dict:
        r = self.c.get(f"{ADMIN}/{reseller['id']}")
        assert r.status_code == 200, r.text
        return r.json()

    def owners(self) -> dict[str, str]:
        return dict(sql(self.db, "SELECT discord_id, source FROM reseller_referrals"))

    def mark_paid_customer(self, discord_id: str) -> None:
        sql(
            self.db,
            "INSERT INTO discord_users (discord_id, paid, created_at) VALUES (?, 1, CURRENT_TIMESTAMP)",
            (discord_id,),
        )

    def void(self, tx: str, action="void") -> None:
        [(row_id,)] = sql(self.db, "SELECT id FROM verified_payments WHERE reference_id = ?", (tx,))
        r = self.c.post(f"/api/admin/transactions/{row_id}/{action}", json={"reason": "test reason"})
        assert r.status_code == 200, r.text

    def partner(self, key: str, method="GET", path="/me", **kwargs):
        return self.c.request(method, PARTNER + path, headers={"Authorization": f"Bearer {key}"}, **kwargs)

    def ask_payout(self, reseller: dict, address=TRON, method="TRX"):
        return self.partner(reseller["key"], "POST", "/payouts", json={"method": method, "address": address})


@pytest.fixture
def world(app_env, db_path, monkeypatch):
    monkeypatch.setenv("DISCORD_CLIENT_ID", "client")
    monkeypatch.setenv("DISCORD_CLIENT_SECRET", "secret")
    monkeypatch.setenv("DISCORD_GUILD_ID", "77")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "bot-token")
    monkeypatch.setenv("RESELLER_SYNC_SECONDS", "0")  # tests sync when they choose to
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://site.test/payment/")
    monkeypatch.setenv("SITE_URL", "https://site.test/")
    get_settings.cache_clear()
    seed_admin()

    discord = FakeDiscord()
    http = httpx.AsyncClient(transport=httpx.MockTransport(discord))
    app = create_app()
    payments = FakePayments(binance=FakeBinance(amount=Decimal("6")))
    payments._app = app
    payments.guild = DiscordGuild(get_settings(), http)
    app.dependency_overrides[get_payments] = lambda: payments
    payments.http_async = http
    with TestClient(app) as c:
        app.state.guild = payments.guild
        r = c.post("/api/admin/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        yield World(c, discord, payments, db_path)


# --- creating resellers -----------------------------------------------------


class TestCreating:
    def test_the_website_link_and_the_invite_share_one_code(self, world):
        a, b = world.reseller("Alice Smith"), world.reseller("Alice Smith")
        assert (a["code"], a["invite_error"]) == ("Inv1", None)
        assert a["invite_url"] == "https://discord.gg/Inv1"
        assert a["referral_url"] == "https://site.test/?ref=Inv1"
        assert b["code"] == "Inv2"
        assert list(world.discord.roles.values()) == ["Invited by Alice Smith"] * 2

    def test_a_replaced_invite_changes_both_links_and_old_links_still_count(self, world):
        world.set_rates()
        a = world.reseller()
        for code in ("Inv2", "Inv3"):
            now = world.c.post(f"{ADMIN}/{a['id']}/invite").json()["reseller"]
            assert (now["code"], now["referral_url"]) == (code, f"https://site.test/?ref={code}")
            assert now["invite_url"] == f"https://discord.gg/{code}"
        for n, code in enumerate(("Inv1", "Inv2", "Inv3")):
            world.buy(str(300000000000000000 + n), ref=code)
        assert world.stats(a)["sales"] == 3

    @pytest.mark.parametrize("limit", [{"max_age": 604800}, {"max_uses": 1}, {"expires_at": "2030-01-01T00:00:00Z"}])
    def test_an_invite_that_would_expire_is_never_handed_out(self, world, limit):
        world.discord.invite_extra = limit
        r = world.reseller()
        assert r["invite_url"] is None and "expires" in r["invite_error"]

    def test_discord_being_down_keeps_the_reseller_and_retry_reuses_the_role(self, world):
        world.discord.fail = {"/invites": 403}
        r = world.reseller()
        assert r["invite_url"] is None and "Create Invite" in r["invite_error"]
        assert r["code"] is None and r["referral_url"] is None  # no code to share yet
        assert world.c.post(f"{ADMIN}/{r['id']}/invite").status_code == 502

        world.discord.fail = {}
        done = world.c.post(f"{ADMIN}/{r['id']}/invite")
        assert done.status_code == 200 and done.json()["reseller"]["invite_url"]
        assert len(world.discord.roles) == 1

    def test_an_invite_that_does_not_carry_the_role_is_never_handed_out(self, world):
        world.discord.attach_roles = False
        r = world.reseller()
        assert r["invite_url"] is None and "tracking role" in r["invite_error"]

    def test_everything_needs_an_admin(self, client):
        assert client.get(ADMIN).status_code == 401
        assert client.post(ADMIN, json={"name": "x"}).status_code == 401
        assert client.post(f"{ADMIN}/payouts/1/pay", json={"tx_reference": "abc"}).status_code == 401


# --- crediting sales --------------------------------------------------------


class TestDiscordInvite:
    def test_a_member_who_joined_through_the_invite_is_credited_every_time_they_buy(self, world):
        world.set_rates()
        a, b = world.reseller("Alice"), world.reseller("Bob")
        world.discord.join(BUYER, b["invite_url"])

        world.buy(BUYER, amount=6)  # Monthly at 20%
        world.buy(BUYER, amount=6)
        assert world.stats(b) | {"sales": 2, "sales_amount": 12, "earned": 2.4, "balance": 2.4} == world.stats(b)
        assert world.stats(a)["sales"] == 0
        assert world.owners() == {BUYER: "discord_invite"}

    def test_the_invite_outranks_a_website_code(self, world):
        world.set_rates()
        a, b = world.reseller("Alice"), world.reseller("Bob")
        world.discord.join(BUYER, a["invite_url"])
        world.buy(BUYER, ref=b["code"])
        assert world.stats(a)["sales"] == 1 and world.stats(b)["sales"] == 0

    def test_sync_records_joins_before_anyone_buys_and_survives_them_leaving(self, world):
        world.set_rates()
        a = world.reseller(discord_id=OWNER)
        world.discord.join(BUYER, a["invite_url"])
        world.discord.join(OWNER, a["invite_url"])  # the reseller themselves
        world.discord.join("100000000000000003", a["invite_url"], bot=True)
        world.discord.join("100000000000000004")  # an ordinary invite
        world.mark_paid_customer(OTHER)
        world.discord.join(OTHER, a["invite_url"])  # was already a customer

        assert world.c.post(f"{ADMIN}/sync").json() == {"added": 1}
        assert world.c.post(f"{ADMIN}/sync").json() == {"added": 0}
        assert world.owners() == {BUYER: "discord_invite"}
        assert world.stats(a)["referrals_discord"] == 1

        world.discord.members.clear()
        world.buy(BUYER)
        assert world.stats(a)["sales"] == 1

    def test_the_role_comes_off_everyone_once_the_inviter_is_saved(self, world):
        world.set_rates()
        a = world.reseller(discord_id=OWNER)
        world.mark_paid_customer(OTHER)
        for user in (BUYER, OTHER, OWNER):
            world.discord.join(user, a["invite_url"])
        world.discord.members[BUYER]["roles"].append("555")  # a role of the server's own
        saved = []
        world.discord.before_removal = lambda user: saved.append(user != BUYER or BUYER in world.owners())

        world.c.post(f"{ADMIN}/sync")
        assert saved == [True] * 3
        assert {u: m["roles"] for u, m in world.discord.members.items()} == {BUYER: ["555"], OTHER: [], OWNER: []}
        world.buy(BUYER)
        world.buy(BUYER)
        assert world.stats(a)["sales"] == 2

    def test_a_role_that_cannot_be_removed_yet_is_retried(self, world):
        a = world.reseller()
        world.discord.join(BUYER, a["invite_url"])
        world.discord.fail = {"/roles/": 403}
        r = world.c.post(f"{ADMIN}/sync")
        assert r.status_code == 502 and "Manage Roles" in r.json()["detail"]
        assert world.owners() == {BUYER: "discord_invite"}  # the join itself is not lost

        world.discord.fail = {}
        assert world.c.post(f"{ADMIN}/sync").json() == {"added": 0}
        assert world.discord.members[BUYER]["roles"] == []

    def test_a_member_who_left_meanwhile_does_not_stop_the_rest(self, world):
        a = world.reseller()
        world.discord.join(BUYER, a["invite_url"])
        world.discord.join(OTHER, a["invite_url"])
        world.discord.before_removal = lambda user: world.discord.members.pop(BUYER, None)
        assert world.c.post(f"{ADMIN}/sync").json() == {"added": 2}
        assert world.discord.members[OTHER]["roles"] == []

    def test_a_purchase_while_the_role_is_being_removed_is_still_credited(self, world, monkeypatch):
        """Checkout looked for a record, found none, and then the sync ran."""
        world.set_rates()
        a = world.reseller()
        world.discord.join(BUYER, a["invite_url"])
        real = DiscordGuild.member_role_ids

        async def synced_just_before(guild, discord_id):
            await sync_members(world.payments.sessionmaker, guild)
            return await real(guild, discord_id)

        monkeypatch.setattr(DiscordGuild, "member_role_ids", synced_just_before)
        world.buy(BUYER)
        assert world.discord.members[BUYER]["roles"] == [] and world.stats(a)["sales"] == 1

    def test_joining_through_a_paused_reseller_counts_once_they_are_resumed(self, world):
        world.set_rates()
        a = world.reseller()
        world.c.patch(f"{ADMIN}/{a['id']}", json={"status": "paused"})
        world.discord.join(BUYER, a["invite_url"])
        world.c.post(f"{ADMIN}/sync")
        world.buy(BUYER)
        assert world.discord.members[BUYER]["roles"] == [] and world.stats(a)["sales"] == 0
        world.c.patch(f"{ADMIN}/{a['id']}", json={"status": "active"})
        world.buy(BUYER)
        assert world.stats(a)["sales"] == 1

    def test_more_than_one_page_of_members_is_read(self, world):
        a = world.reseller()
        for n in range(1005):
            world.discord.join(str(200000000000000000 + n), a["invite_url"] if n % 201 == 0 else None)
        assert world.c.post(f"{ADMIN}/sync").json() == {"added": 5}

    def test_discord_failing_at_checkout_falls_back_to_the_website_code(self, world):
        world.set_rates()
        a = world.reseller()
        world.discord.fail = {"/members": 500}
        world.buy(BUYER, ref=a["code"])
        assert world.stats(a)["sales"] == 1


class TestWebsiteLink:
    def test_a_purchase_with_the_code_is_credited_and_remembered(self, world):
        world.set_rates()
        a, b = world.reseller("Alice"), world.reseller("Bob")
        world.buy(BUYER, ref="INV1 ")  # case and spaces do not matter
        world.buy(BUYER, ref=b["code"])  # the first reseller keeps the customer
        assert world.stats(a)["sales"] == 2 and world.stats(b)["sales"] == 0

    def test_connecting_discord_records_the_referral(self, world):
        world.set_rates()
        a = world.reseller()
        r = world.c.get("/api/website/auth/discord/callback", params={"code": "x", "ref": a["code"]})
        assert r.status_code == 200 and r.json()["discord_id"] == BUYER
        assert world.owners() == {BUYER: "website"}
        world.buy(BUYER)  # another browser: no code this time
        assert world.stats(a)["sales"] == 1

    def test_a_failed_payment_cannot_claim_someone(self, world):
        """Otherwise a reseller could post every member's id and own them all."""
        a = world.reseller()
        world.payments.binance._amount = Decimal(0)
        body = {"tx_id": "fake", "coin": "USDT", "discord_id": BUYER, "ref": a["code"]}
        assert world.c.post("/api/website/payments/verify", json=body).status_code == 400
        assert world.owners() == {}


class TestWhoIsNotCredited:
    def test_someone_who_was_already_a_customer(self, world):
        world.set_rates()
        a = world.reseller()
        world.mark_paid_customer(BUYER)
        world.discord.join(BUYER, a["invite_url"])
        world.buy(BUYER, ref=a["code"])
        assert world.stats(a)["sales"] == 0 and world.owners() == {}

    def test_the_resellers_own_purchases(self, world):
        world.set_rates()
        a = world.reseller(discord_id=BUYER)
        world.discord.join(BUYER, a["invite_url"])
        world.buy(BUYER, ref=a["code"])
        assert world.stats(a)["sales"] == 0

    def test_a_paused_reseller_earns_nothing_but_keeps_their_customers(self, world):
        world.set_rates()
        a, b = world.reseller("Alice"), world.reseller("Bob")
        world.buy(BUYER, ref=a["code"])
        assert world.c.patch(f"{ADMIN}/{a['id']}", json={"status": "paused"}).status_code == 200
        world.buy(BUYER, ref=b["code"])
        world.buy(OTHER, ref=a["code"])
        assert world.stats(a)["sales"] == 1 and world.stats(b)["sales"] == 0

        world.c.patch(f"{ADMIN}/{a['id']}", json={"status": "active"})
        world.buy(BUYER)
        assert world.stats(a)["sales"] == 2

    @pytest.mark.parametrize("junk", ["", "someone#1234", 5, {"a": 1}, ["x"], "9" * 400])
    def test_nonsense_never_blocks_a_purchase(self, world, junk):
        world.buy(junk, ref=junk)
        assert world.owners() == {}


class TestClicks:
    def open(self, world, code, link="discord", new=True):
        r = world.c.post("/api/website/referral/click", json={"code": code, "link": link, "new_visitor": new})
        assert r.status_code == 200, r.text
        return r.json()["invite_url"]

    def test_each_link_is_counted_on_its_own_and_the_partner_sees_it(self, world):
        a, b = world.reseller("Alice"), world.reseller("Bob")
        assert a["join_url"] == "https://site.test/join/?ref=Inv1"
        assert self.open(world, "Inv1") == a["invite_url"]
        self.open(world, "inv1", new=False)  # the site sends codes in lowercase
        self.open(world, "Inv1", "website")
        for stats in (world.stats(a), world.partner(a["key"]).json()["stats"]):
            assert (stats["clicks_discord"], stats["visitors_discord"]) == (2, 1)
            assert (stats["clicks_website"], stats["visitors_website"]) == (1, 1)
        assert world.stats(b)["clicks_discord"] == 0

    def test_an_old_code_opens_the_new_invite(self, world):
        a = world.reseller()
        world.c.post(f"{ADMIN}/{a['id']}/invite")
        assert self.open(world, "Inv1") == "https://discord.gg/Inv2"
        assert world.stats(a)["clicks_discord"] == 1

    def test_an_unknown_code_never_becomes_an_invite(self, world):
        """Otherwise our address could be used to send people to any server."""
        world.reseller()
        assert self.open(world, "someoneelse") is None

    def test_a_code_nobody_was_given_opens_nothing(self, world):
        world.discord.fail = {"/invites": 403}
        world.reseller()
        (hidden,) = sql(world.db, "SELECT code FROM resellers")[0]
        assert self.open(world, hidden) is None

    def test_clicks_alone_earn_nothing(self, world):
        world.set_rates()
        a = world.reseller()
        self.open(world, "Inv1")
        assert world.stats(a)["referrals"] == 0 and world.stats(a)["balance"] == 0

    def test_a_count_that_cannot_be_saved_still_opens_the_invite(self, world):
        a = world.reseller()
        sql(world.db, "DROP TABLE reseller_clicks")
        assert self.open(world, "Inv1") == a["invite_url"]

    def test_only_the_two_links_exist(self, world):
        body = {"code": "Inv1", "link": "email", "new_visitor": True}
        assert world.c.post("/api/website/referral/click", json=body).status_code == 422

    def test_the_partner_sees_their_own_clicks_day_by_day(self, world):
        a, b = world.reseller("Alice"), world.reseller("Bob")
        self.open(world, "Inv1")
        self.open(world, "Inv1", new=False)
        self.open(world, "Inv1", "website")
        self.open(world, "Inv2")  # Bob's
        (a_id,) = sql(world.db, "SELECT id FROM resellers WHERE name = 'Alice'")[0]
        today = utcnow().date()
        for ago, clicks in ((3, 5), (30, 7)):  # the second is outside a 30-day window
            day = (today - timedelta(days=ago)).isoformat()
            sql(
                world.db,
                "INSERT INTO reseller_clicks (reseller_id, day, link, clicks, visitors) VALUES (?, ?, 'discord', ?, 2)",
                (a_id, day, clicks),
            )

        r = world.partner(a["key"], path="/clicks")
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store"
        body = r.json()
        assert body["days"] == 30 and len(body["daily"]) == 30
        assert body["daily"][-1]["day"] == today.isoformat()
        assert body["daily"][0]["day"] == (today - timedelta(days=29)).isoformat()
        assert body["daily"][-1] == {
            "day": today.isoformat(),
            "clicks_website": 1,
            "visitors_website": 1,
            "clicks_discord": 2,
            "visitors_discord": 1,
        }
        assert body["daily"][-4]["clicks_discord"] == 5
        assert sum(d["clicks_discord"] for d in body["daily"][:-4]) == 0
        assert (body["clicks_discord"], body["visitors_discord"]) == (7, 3)
        assert (body["clicks_website"], body["visitors_website"]) == (1, 1)

        longer = world.partner(a["key"], path="/clicks", params={"days": 31}).json()
        assert longer["clicks_discord"] == 14 and len(longer["daily"]) == 31
        assert world.partner(b["key"], path="/clicks", params={"days": 7}).json()["clicks_discord"] == 1

    def test_clicks_need_a_valid_partner_key(self, world):
        world.reseller()
        assert world.partner("not-a-key", path="/clicks").status_code == 401
        assert world.c.get(PARTNER + "/clicks").status_code == 401

    @pytest.mark.parametrize("days", [0, 366, "week"])
    def test_the_click_window_is_bounded(self, world, days):
        a = world.reseller()
        assert world.partner(a["key"], path="/clicks", params={"days": days}).status_code == 422


class TestCheckoutIsNeverHarmed:
    def test_missing_reseller_tables_do_not_stop_a_sale(self, world):
        """The API may be deployed before the migration has been run."""
        for table in ("reseller_clicks", "reseller_commissions", "reseller_referrals", "reseller_payouts", "resellers"):
            sql(world.db, f"DROP TABLE {table}")
        world.buy(BUYER, ref="alice")
        r = world.c.get("/api/website/auth/discord/callback", params={"code": "x", "ref": "alice"})
        assert r.status_code == 200

    def test_a_commission_that_cannot_be_saved_is_reported(self, world):
        a = world.reseller()
        sql(world.db, "DROP TABLE reseller_commissions")
        tx = world.buy(BUYER, ref=a["code"])
        alert = next(m for m in world.payments.notifier.sent if m.get("title") == "Reseller Sale Not Credited")
        assert tx in alert["fields"][0]["value"]


# --- rates ------------------------------------------------------------------


class TestRates:
    def test_rates_start_at_zero_and_say_so(self, world):
        program = world.c.get(f"{ADMIN}/program").json()
        assert program["configured"] is False and all(r["rate_pct"] == 0 for r in program["rates"])
        world.set_rates()
        program = world.c.get(f"{ADMIN}/program").json()
        assert program["configured"] is True
        assert [r["rate_pct"] for r in program["rates"]] == [10, 10, 20, 30]

    def test_a_reseller_can_have_their_own_rate_for_one_plan(self, world):
        world.set_rates()
        a = world.reseller(rates={"30d": "50"})
        assert {r["plan_id"]: r["rate_pct"] for r in a["rates"]} == {"7d": 10, "15d": 10, "30d": 50, "lifetime": 30}
        world.buy(BUYER, ref=a["code"], amount=6)
        assert world.stats(a)["earned"] == 3

    def test_changing_a_rate_leaves_past_sales_alone(self, world):
        world.set_rates()
        a = world.reseller()
        world.buy(BUYER, ref=a["code"])
        world.set_rates(**{"30d": "50"})
        world.buy(BUYER)
        assert [s["commission"] for s in world.detail(a)["sales"]] == [3, 1.2]

    @pytest.mark.parametrize("bad", ["-1", "101", "10.123", "abc"])
    def test_impossible_rates_are_refused(self, world, bad):
        body = {"rates": {"7d": bad, "15d": "1", "30d": "1", "lifetime": "1"}, "min_payout": "10"}
        assert world.c.put(f"{ADMIN}/program", json=body).status_code == 422

    def test_every_plan_needs_a_rate(self, world):
        assert world.c.put(f"{ADMIN}/program", json={"rates": {"7d": "1"}, "min_payout": "5"}).status_code == 422

    def test_editing_a_reseller_only_changes_what_was_sent(self, world):
        a = world.reseller(rates={"30d": "50"}, note="yt", discord_id=OWNER)
        world.c.patch(f"{ADMIN}/{a['id']}", json={"name": "New", "discord_id": ""})
        r = world.detail(a)["reseller"]
        assert (r["name"], r["note"], r["discord_id"], r["custom_rates"]) == ("New", "yt", None, {"30d": 50})


# --- money ------------------------------------------------------------------


@pytest.fixture
def earner(world):
    """A reseller with $18 waiting: three Monthly sales at 100%."""
    world.set_rates(**{"30d": "100"})
    a = world.reseller()
    a["txs"] = [world.buy(BUYER, ref=a["code"]) for _ in range(3)]
    assert world.stats(a)["balance"] == 18
    return a


class TestPayouts:
    def test_request_pay_and_start_again(self, world, earner):
        r = world.ask_payout(earner)
        assert r.status_code == 201, r.text
        assert r.json()["stats"] | {"balance": 0, "requested": 18} == r.json()["stats"]

        [p] = world.c.get(f"{ADMIN}/payouts", params={"payout_status": "requested"}).json()
        assert (p["amount"], p["address"], p["requested_by"], p["address_changed"]) == (18, TRON, None, False)
        assert world.c.get(ADMIN).json()["open_payouts"] == 1

        assert world.c.post(f"{ADMIN}/payouts/{p['id']}/pay", json={"tx_reference": " "}).status_code == 422
        paid = world.c.post(f"{ADMIN}/payouts/{p['id']}/pay", json={"tx_reference": "hash123"})
        assert paid.json()["status"] == "paid"
        assert world.stats(earner) | {"balance": 0, "requested": 0, "paid_out": 18} == world.stats(earner)
        assert world.c.post(f"{ADMIN}/payouts/{p['id']}/pay", json={"tx_reference": "again"}).status_code == 409

        me = world.partner(earner["key"]).json()
        assert me["payouts"][0]["tx_reference"] == "hash123" and me["payout_address"] == TRON

    def test_nothing_below_the_threshold(self, world, earner):
        world.set_rates("18.01", **{"30d": "100"})
        r = world.ask_payout(earner)
        assert r.status_code == 409 and "18.01" in r.json()["detail"]
        world.set_rates("18", **{"30d": "100"})
        assert world.ask_payout(earner).status_code == 201

    def test_one_open_request_at_a_time(self, world, earner):
        assert world.ask_payout(earner).status_code == 201
        for _ in range(3):
            world.buy(BUYER)
        assert world.ask_payout(earner).status_code == 409

    def test_rejecting_gives_the_balance_back_with_a_reason(self, world, earner):
        world.ask_payout(earner)
        [p] = world.c.get(f"{ADMIN}/payouts").json()
        assert world.c.post(f"{ADMIN}/payouts/{p['id']}/reject", json={"reason": ""}).status_code == 422
        world.c.post(f"{ADMIN}/payouts/{p['id']}/reject", json={"reason": "wrong network"})
        me = world.partner(earner["key"]).json()
        assert me["stats"]["balance"] == 18 and me["payouts"][0]["note"] == "wrong network"

    def test_a_removed_transaction_takes_its_commission_back(self, world, earner):
        world.void(earner["txs"][0])
        assert world.stats(earner)["balance"] == 12
        assert world.detail(earner)["sales"][-1]["counted"] is False
        world.void(earner["txs"][0], "restore")
        assert world.stats(earner)["balance"] == 18

    def test_a_request_is_not_payable_once_its_sales_are_gone(self, world, earner):
        world.ask_payout(earner)
        world.void(earner["txs"][0])
        [p] = world.c.get(f"{ADMIN}/payouts").json()
        r = world.c.post(f"{ADMIN}/payouts/{p['id']}/pay", json={"tx_reference": "hash"})
        assert r.status_code == 409 and "Reject it" in r.json()["detail"]
        assert world.c.post(f"{ADMIN}/payouts/{p['id']}/reject", json={"reason": "refunded"}).status_code == 200
        assert world.stats(earner)["balance"] == 12

    def test_a_sale_removed_after_payout_is_owed_back(self, world, earner):
        world.ask_payout(earner)
        [p] = world.c.get(f"{ADMIN}/payouts").json()
        world.c.post(f"{ADMIN}/payouts/{p['id']}/pay", json={"tx_reference": "hash"})
        world.void(earner["txs"][0])
        assert world.stats(earner)["balance"] == -6
        assert world.c.get(ADMIN).json()["owed"] == 0

    def test_a_new_address_is_pointed_out(self, world, earner):
        world.ask_payout(earner)
        [p] = world.c.get(f"{ADMIN}/payouts").json()
        world.c.post(f"{ADMIN}/payouts/{p['id']}/pay", json={"tx_reference": "hash"})
        for _ in range(3):
            world.buy(BUYER)
        world.ask_payout(earner, LTC, "LTC")
        assert world.c.get(f"{ADMIN}/payouts").json()[0]["address_changed"] is True

    def test_an_admin_can_open_one_under_the_same_rules(self, world, earner):
        url = f"{ADMIN}/{earner['id']}/payouts"
        assert world.c.post(url, json={"method": "TRX", "address": TRON[:-1] + "u"}).status_code == 400
        assert world.c.post(url, json={"method": "TRX", "address": TRON}).status_code == 201
        assert world.c.post(url, json={"method": "TRX", "address": TRON}).status_code == 409
        assert world.c.get(f"{ADMIN}/payouts").json()[0]["requested_by"] == ADMIN_EMAIL

    def test_a_paused_reseller_can_still_be_paid(self, world, earner):
        world.c.patch(f"{ADMIN}/{earner['id']}", json={"status": "paused"})
        assert world.ask_payout(earner).status_code == 201


@pytest.mark.parametrize(
    ("method", "address", "ok"),
    [
        ("TRX", TRON, True),
        ("TRX", TRON.replace("8q8", "8q9"), False),  # one character wrong
        ("TRX", LTC, False),
        ("TRX", "0xdAC17F958D2ee523a2206206994597C13D831ec7", False),
        ("LTC", LTC, True),
        ("LTC", "ltc1qw508d6qejxtdg4y5r3zarvary0c5xw7kgmn4n9", True),
        ("LTC", "ltc1qw508d6qejxtdg4y5r3zarvary0c5xw7kgmn4n8", False),
        ("LTC", "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4", False),
        ("LTC", TRON, False),
        ("BINANCE_PAY", "123456789", True),
        ("BINANCE_PAY", "me@example.com", False),
        ("TRX", "", False),
    ],
)
def test_addresses_are_checked_against_their_checksum(method, address, ok):
    assert valid_address(method, address) is ok


# --- corrections ------------------------------------------------------------


class TestByHand:
    def test_moving_a_customer_changes_future_sales_only(self, world):
        world.set_rates()
        a, b = world.reseller("Alice"), world.reseller("Bob")
        world.buy(BUYER, ref=a["code"])
        r = world.c.post(f"{ADMIN}/{b['id']}/referrals", json={"discord_id": BUYER})
        assert r.status_code == 200 and r.json()["referrals"][0]["source"] == "manual"
        world.buy(BUYER)
        assert (world.stats(a)["sales"], world.stats(b)["sales"]) == (1, 1)
        assert world.c.post(f"{ADMIN}/{b['id']}/referrals", json={"discord_id": BUYER}).status_code == 409
        assert world.c.post(f"{ADMIN}/{b['id']}/referrals", json={"discord_id": "bob"}).status_code == 422

    def test_crediting_a_missed_sale_once_and_undoing_it(self, world):
        world.set_rates()
        a, b = world.reseller("Alice"), world.reseller("Bob")
        tx = world.buy(None)
        assert world.c.post(f"{ADMIN}/{a['id']}/sales", json={"reference_id": "nope"}).status_code == 404
        r = world.c.post(f"{ADMIN}/{a['id']}/sales", json={"reference_id": tx})
        assert r.status_code == 200 and r.json()["reseller"]["stats"]["earned"] == 1.2
        assert world.c.post(f"{ADMIN}/{b['id']}/sales", json={"reference_id": tx}).status_code == 409

        sale = r.json()["sales"][0]["id"]
        assert world.c.delete(f"{ADMIN}/{b['id']}/sales/{sale}").status_code == 404
        assert world.c.delete(f"{ADMIN}/{a['id']}/sales/{sale}").status_code == 200
        assert world.c.post(f"{ADMIN}/{b['id']}/sales", json={"reference_id": tx}).status_code == 200

    def test_changes_are_audited(self, world, earner):
        world.ask_payout(earner)
        [p] = world.c.get(f"{ADMIN}/payouts").json()
        world.c.post(f"{ADMIN}/payouts/{p['id']}/pay", json={"tx_reference": "hash"})
        items = world.c.get("/api/admin/audit", params={"action": "reseller."}).json()["items"]
        actions = {i["action"] for i in items}
        assert {
            "reseller.create",
            "reseller.invite.create",
            "reseller.program.update",
            "reseller.payout.request",
            "reseller.payout.paid",
        } <= actions
        assert earner["key"] not in json.dumps(items)


# --- the partner's page -----------------------------------------------------


class TestPartnerPage:
    def test_it_shows_their_numbers_and_no_customer_identities(self, world, earner):
        r = world.partner(earner["key"])
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        assert r.json()["stats"]["balance"] == 18 and len(r.json()["sales"]) == 3
        assert BUYER not in r.text and earner["txs"][0] not in r.text

    def test_only_the_right_key_opens_it(self, world, earner):
        assert world.c.get(f"{PARTNER}/me").status_code == 401
        for bad in ("", "nope", earner["id"], earner["code"]):
            assert world.partner(bad).status_code == 401
        [(stored,)] = sql(world.db, "SELECT portal_key_hash FROM resellers")
        assert stored != earner["key"] and world.partner(stored).status_code == 401

    def test_a_new_link_kills_the_old_one(self, world, earner):
        url = world.c.post(f"{ADMIN}/{earner['id']}/portal-key").json()["portal_url"]
        assert url.startswith("https://site.test/partner/#key=")
        assert world.partner(earner["key"]).status_code == 401
        assert world.partner(url.split("#key=")[1]).status_code == 200

    def test_the_key_gives_no_admin_access(self, world, earner):
        world.c.cookies.clear()
        r = world.c.get(ADMIN, headers={"Authorization": f"Bearer {earner['key']}"})
        assert r.status_code == 401


# --- the Discord client -----------------------------------------------------


async def test_the_discord_client_waits_out_one_rate_limit():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, json={"retry_after": 0.1})
        return httpx.Response(200, json={"roles": ["1"]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    guild = DiscordGuild(Settings(_env_file=None, discord_bot_token="t", discord_guild_id="7"), http)
    assert await guild.member_role_ids(BUYER) == {"1"}


async def test_a_server_without_a_system_channel_asks_for_a_setting():
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"id": "7"})))
    guild = DiscordGuild(Settings(_env_file=None, discord_bot_token="t", discord_guild_id="7"), http)
    with pytest.raises(DiscordError, match="DISCORD_INVITE_CHANNEL_ID"):
        await guild.create_invite("1")

"""Transaction management: list/filter, manual add, remove (void), export, audit."""

from __future__ import annotations

import csv
import io

import pytest

from app.tests.conftest import sql

BASE = "/api/admin/transactions"


def _insert(
    db_path,
    ref,
    *,
    amount=6,
    coin="USDT",
    network="TRX",
    key="K",
    status="completed",
    at="2026-12-10 10:00:00",
    source="auto",
):
    sql(
        db_path,
        "INSERT INTO verified_payments (reference_id, transaction_id, amount, coin, network, key, status, source, verified_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (ref, ref, amount, coin, network, key, status, source, at),
    )


@pytest.fixture
def seeded(admin_client, db_path):
    _insert(db_path, "tx-a", amount=1, key="WEEK-KEY", at="2026-12-01 09:00:00")
    _insert(db_path, "tx-b", amount=6, coin="LTC", network="LTC", key="MONTH-KEY", at="2026-12-05 09:00:00")
    _insert(db_path, "tx-c", amount=25, key="LIFE-KEY", at="2026-11-20 09:00:00")
    _insert(db_path, "tx-gone", amount=3, status="voided", at="2026-12-02 09:00:00")
    _insert(db_path, "tx-pend", amount=3, status="pending", key="", at="2026-12-03 09:00:00")
    return admin_client


class TestList:
    def test_defaults_hide_removed_and_sort_newest_first(self, seeded):
        r = seeded.get(BASE)
        assert r.status_code == 200
        body = r.json()
        refs = [i["reference_id"] for i in body["items"]]
        assert "tx-gone" not in refs
        assert refs == ["tx-b", "tx-pend", "tx-a", "tx-c"]
        assert body["total"] == 4

    def test_summary_counts_only_completed_revenue(self, seeded):
        s = seeded.get(BASE).json()["summary"]
        assert s == {"count": 3, "revenue": 32.0}  # 1 + 6 + 25; pending/voided excluded

    def test_status_filter(self, seeded):
        assert [i["reference_id"] for i in seeded.get(BASE, params={"status": "voided"}).json()["items"]] == ["tx-gone"]
        assert seeded.get(BASE, params={"status": "all"}).json()["total"] == 5
        assert [i["reference_id"] for i in seeded.get(BASE, params={"status": "pending"}).json()["items"]] == [
            "tx-pend"
        ]

    def test_search_matches_reference_and_license_key(self, seeded):
        assert [i["reference_id"] for i in seeded.get(BASE, params={"q": "month-key"}).json()["items"]] == ["tx-b"]
        assert [i["reference_id"] for i in seeded.get(BASE, params={"q": "tx-c"}).json()["items"]] == ["tx-c"]

    def test_search_treats_like_wildcards_literally(self, seeded):
        assert seeded.get(BASE, params={"q": "%"}).json()["total"] == 0
        assert seeded.get(BASE, params={"q": "tx_a"}).json()["total"] == 0

    def test_filters_combine(self, seeded):
        r = seeded.get(BASE, params={"coin": "LTC"}).json()
        assert [i["reference_id"] for i in r["items"]] == ["tx-b"]
        r = seeded.get(BASE, params={"min_amount": 5, "max_amount": 10}).json()
        assert [i["reference_id"] for i in r["items"]] == ["tx-b"]
        r = seeded.get(BASE, params={"date_from": "2026-12-01", "date_to": "2026-12-01"}).json()
        assert [i["reference_id"] for i in r["items"]] == ["tx-a"]

    def test_pagination_and_sort(self, seeded):
        page1 = seeded.get(BASE, params={"page_size": 2, "sort": "amount", "dir": "desc"}).json()
        assert [i["reference_id"] for i in page1["items"]] == ["tx-c", "tx-b"]
        assert page1["total"] == 4
        page2 = seeded.get(BASE, params={"page_size": 2, "page": 2, "sort": "amount", "dir": "desc"}).json()
        assert [i["reference_id"] for i in page2["items"]] == ["tx-pend", "tx-a"]

    def test_rejects_unknown_sort_and_oversized_pages(self, seeded):
        assert seeded.get(BASE, params={"sort": "key; drop table"}).status_code == 422
        assert seeded.get(BASE, params={"page_size": 5000}).status_code == 422

    def test_items_carry_the_plan_label(self, seeded):
        items = {i["reference_id"]: i for i in seeded.get(BASE).json()["items"]}
        assert items["tx-b"]["plan"] == "Monthly" and items["tx-c"]["plan"] == "Lifetime"

    def test_detail_and_404(self, seeded):
        tid = seeded.get(BASE, params={"q": "tx-a"}).json()["items"][0]["id"]
        assert seeded.get(f"{BASE}/{tid}").json()["reference_id"] == "tx-a"
        assert seeded.get(f"{BASE}/99999").status_code == 404


class TestManualAdd:
    BODY = {
        "reference_id": "manual-1",
        "amount": "8",
        "coin": "usdt",
        "network": "TRX",
        "key": "LIC-1",
        "note": "paid on discord",
    }

    def test_adds_a_manual_transaction(self, admin_client, db_path):
        r = admin_client.post(BASE, json=self.BODY)
        assert r.status_code == 201
        out = r.json()
        assert out["source"] == "manual" and out["status"] == "completed"
        assert out["coin"] == "USDT" and out["amount"] == 8 and out["plan"] == "Monthly"
        assert out["created_by"] == "admin@example.com"  # a person, not a UUID
        assert sql(db_path, "SELECT reference_id, source FROM verified_payments") == [("manual-1", "manual")]

    def test_duplicate_reference_is_a_409(self, admin_client):
        assert admin_client.post(BASE, json=self.BODY).status_code == 201
        r = admin_client.post(BASE, json=self.BODY)
        assert r.status_code == 409 and "already exists" in r.json()["detail"]

    def test_a_removed_reference_stays_reserved(self, admin_client):
        tid = admin_client.post(BASE, json=self.BODY).json()["id"]
        admin_client.post(f"{BASE}/{tid}/void", json={"reason": "mistake entry"})
        r = admin_client.post(BASE, json=self.BODY)
        assert r.status_code == 409 and "removed" in r.json()["detail"]

    @pytest.mark.parametrize(
        "patch",
        [
            {"amount": "0"},
            {"amount": "-5"},
            {"coin": "DOGE"},
            {"reference_id": "   "},
            {"network": ""},
            {"network": "BANK_TRANSFER"},
            {"network": "Ethereum"},
        ],
    )
    def test_validation(self, admin_client, patch):
        assert admin_client.post(BASE, json={**self.BODY, **patch}).status_code == 422

    @pytest.mark.parametrize("method", ["TRX", "LTC", "BINANCE_PAY", "REDEEM", "OTHER", " trx ", "binance_pay"])
    def test_accepts_only_the_websites_payment_methods(self, admin_client, method, db_path):
        r = admin_client.post(BASE, json={**self.BODY, "network": method})
        assert r.status_code == 201
        assert r.json()["network"] == method.strip().upper()

    def test_is_audited(self, admin_client):
        tid = admin_client.post(BASE, json=self.BODY).json()["id"]
        entry = admin_client.get("/api/admin/audit", params={"action": "transaction."}).json()["items"][0]
        assert entry["action"] == "transaction.manual_add"
        assert entry["entity_id"] == str(tid)
        assert entry["actor_email"] == "admin@example.com"
        assert entry["after"]["reference_id"] == "manual-1"


class TestRemove:
    def _add(self, c):
        return c.post(BASE, json={"reference_id": "to-remove", "amount": "6", "network": "TRX"}).json()["id"]

    def test_remove_voids_but_never_deletes(self, admin_client, db_path):
        tid = self._add(admin_client)
        r = admin_client.post(f"{BASE}/{tid}/void", json={"reason": "duplicate of #12"})
        assert r.status_code == 200
        out = r.json()
        assert out["status"] == "voided" and out["void_reason"] == "duplicate of #12" and out["voided_at"]
        assert sql(db_path, "SELECT status FROM verified_payments WHERE reference_id='to-remove'") == [("voided",)]

    def test_removed_rows_leave_the_default_list_and_revenue(self, admin_client):
        tid = self._add(admin_client)
        assert admin_client.get(BASE).json()["summary"]["revenue"] == 6
        admin_client.post(f"{BASE}/{tid}/void", json={"reason": "bad entry"})
        listing = admin_client.get(BASE).json()
        assert listing["total"] == 0 and listing["summary"]["revenue"] == 0

    def test_a_reason_is_required(self, admin_client):
        tid = self._add(admin_client)
        assert admin_client.post(f"{BASE}/{tid}/void", json={}).status_code == 422
        assert admin_client.post(f"{BASE}/{tid}/void", json={"reason": " x "}).status_code == 422

    def test_removing_twice_is_a_409_and_unknown_is_404(self, admin_client):
        tid = self._add(admin_client)
        admin_client.post(f"{BASE}/{tid}/void", json={"reason": "first removal"})
        assert admin_client.post(f"{BASE}/{tid}/void", json={"reason": "second removal"}).status_code == 409
        assert admin_client.post(f"{BASE}/9999/void", json={"reason": "no such row"}).status_code == 404

    def test_a_removed_payment_cannot_be_replayed_for_another_license(self, admin_client, db_path, app_env):
        """The reason removal is a void, not a DELETE."""
        import asyncio
        from decimal import Decimal

        from app.core.config import get_settings
        from app.db.session import create_engine, create_sessionmaker
        from app.modules.payments import repo

        tid = self._add(admin_client)
        admin_client.post(f"{BASE}/{tid}/void", json={"reason": "refunded off-platform"})

        async def replay():
            engine = create_engine(get_settings())
            try:
                sm = create_sessionmaker(engine)
                assert await repo.exists(sm, "to-remove") is True
                return await repo.claim(sm, [repo.Claim("to-remove", Decimal(6), "USDT", "TRX")])
            finally:
                await engine.dispose()

        assert asyncio.run(replay()) is False

    def test_restore(self, admin_client):
        tid = self._add(admin_client)
        admin_client.post(f"{BASE}/{tid}/void", json={"reason": "oops removed"})
        r = admin_client.post(f"{BASE}/{tid}/restore", json={"reason": "it was valid"})
        assert r.status_code == 200 and r.json()["status"] == "completed" and r.json()["void_reason"] is None
        assert admin_client.post(f"{BASE}/{tid}/restore", json={"reason": "again again"}).status_code == 409

    def test_every_removal_is_audited_with_before_and_after(self, admin_client):
        tid = self._add(admin_client)
        admin_client.post(f"{BASE}/{tid}/void", json={"reason": "duplicate of #12"})
        items = admin_client.get("/api/admin/audit", params={"entity_id": str(tid)}).json()["items"]
        void = next(i for i in items if i["action"] == "transaction.void")
        assert void["reason"] == "duplicate of #12"
        assert void["before"]["status"] == "completed" and void["after"]["status"] == "voided"


class TestExport:
    def test_exports_the_filtered_set_as_csv(self, seeded):
        r = seeded.get(f"{BASE}/export.csv", params={"coin": "USDT"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
        assert "attachment" in r.headers["content-disposition"]
        rows = list(csv.DictReader(io.StringIO(r.text)))
        assert {x["reference_id"] for x in rows} == {"tx-a", "tx-c", "tx-pend"}
        assert r.headers["x-row-count"] == "3"

    def test_neutralises_spreadsheet_formulas(self, seeded, db_path):
        _insert(db_path, '=HYPERLINK("http://evil")', key="+cmd|' /C calc'!A0")
        text = seeded.get(f"{BASE}/export.csv").text
        rows = list(csv.DictReader(io.StringIO(text)))
        evil = next(r for r in rows if "HYPERLINK" in r["reference_id"])
        assert evil["reference_id"].startswith("'=") and evil["key"].startswith("'+")

    def test_exports_are_audited(self, seeded):
        seeded.get(f"{BASE}/export.csv")
        entry = seeded.get("/api/admin/audit", params={"action": "transactions.export"}).json()["items"][0]
        assert entry["after"]["rows"] == 4


class TestAccess:
    @pytest.mark.parametrize(
        "method,path,body",
        [
            ("get", BASE, None),
            ("get", f"{BASE}/1", None),
            ("get", f"{BASE}/export.csv", None),
            ("post", BASE, {"reference_id": "x", "amount": "1", "network": "TRX"}),
            ("post", f"{BASE}/1/void", {"reason": "nope nope"}),
            ("get", "/api/admin/overview", None),
            ("get", "/api/admin/audit", None),
        ],
    )
    def test_everything_needs_a_session(self, client, method, path, body):
        r = getattr(client, method)(path, json=body) if body else getattr(client, method)(path)
        assert r.status_code == 401

    def test_mutations_need_csrf(self, admin_client):
        del admin_client.headers["X-CSRF-Token"]
        assert admin_client.post(BASE, json={"reference_id": "x", "amount": "1", "network": "TRX"}).status_code == 403
        assert admin_client.post(f"{BASE}/1/void", json={"reason": "no token"}).status_code == 403


class TestOverview:
    def test_totals_series_and_breakdowns(self, seeded, db_path):
        from datetime import datetime, timezone

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d 12:00:00")
        _insert(db_path, "today-1", amount=6, coin="USDT", network="REDEEM", at=today)
        _insert(db_path, "today-2", amount=25, coin="LTC", network="LTC", at=today)

        r = seeded.get("/api/admin/overview", params={"period": "week"})
        assert r.status_code == 200
        o = r.json()
        assert o["granularity"] == "day" and len(o["series"]) == 7
        assert o["series"][-1]["revenue"] == 31 and o["series"][-1]["count"] == 2
        assert {b["label"]: b["revenue"] for b in o["by_plan"]} == {"Monthly": 6, "Lifetime": 25}
        assert o["totals"]["count"] >= 5
        # Pending and removed payments never count as revenue.
        life = seeded.get("/api/admin/overview", params={"period": "lifetime"}).json()
        assert life["totals"]["revenue"] == 1 + 6 + 25 + 6 + 25

    def test_payment_methods_are_grouped_into_the_websites_four_plus_other(self, admin_client, db_path):
        from datetime import datetime, timezone

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d 12:00:00")
        for i, (network, amount) in enumerate(
            [
                ("TRX", 6),
                ("Tron", 6),  # old free-text spellings fold into the real method
                ("BINANCE PAY", 3),
                ("Binance pay", 3),
                ("REDEEM", 1),
                ("GIFT CARD", 1),
                ("LTC", 25),
                ("Ethereum", 3),
                ("BANK_TRANSFER", 3),
                ("KEYAUTH_EXTEND", 1),
                (None, 1),
            ]
        ):
            _insert(db_path, f"m-{i}", amount=amount, network=network, at=today)
        by = {
            b["label"]: (b["count"], b["revenue"])
            for b in admin_client.get("/api/admin/overview", params={"period": "week"}).json()["by_network"]
        }
        assert by == {"TRX": (2, 12), "BINANCE_PAY": (2, 6), "REDEEM": (2, 2), "LTC": (1, 25), "OTHER": (4, 8)}
        labels = [
            b["label"] for b in admin_client.get("/api/admin/overview", params={"period": "week"}).json()["by_network"]
        ]
        assert labels[-1] == "OTHER"  # the catch-all is always last, whatever it earned

    def test_each_period_returns_a_filled_series(self, seeded):
        sizes = {
            p: len(seeded.get("/api/admin/overview", params={"period": p}).json()["series"])
            for p in ("week", "1m", "1yr")
        }
        assert sizes == {"week": 7, "1m": 30, "1yr": 12}

    def test_empty_database(self, admin_client):
        o = admin_client.get("/api/admin/overview").json()
        assert o["totals"]["revenue"] == 0 and o["totals"]["month_change_pct"] is None
        assert o["totals"]["top_plan"] is None

    def test_top_plan_is_the_most_sold_plan_over_all_time(self, admin_client, db_path):
        # Three Weekly, two Monthly, one Lifetime. The $4 payments match no plan, so even
        # though there are four of them they cannot be "the most sold plan".
        for i, amount in enumerate([1, 1, 1, 6, 6, 25, 4, 4, 4, 4]):
            _insert(db_path, f"p-{i}", amount=amount, at=f"2026-0{1 + i % 9}-10 10:00:00")
        _insert(db_path, "p-void", amount=6, status="voided")  # removed sales do not count
        _insert(db_path, "p-void2", amount=6, status="voided")
        _insert(db_path, "p-void3", amount=6, status="voided")
        top = admin_client.get("/api/admin/overview", params={"period": "week"}).json()["totals"]["top_plan"]
        assert top == {"label": "Weekly", "count": 3, "share_pct": 30.0}

    def test_top_plan_ties_go_to_the_one_that_earned_more(self, admin_client, db_path):
        for i, amount in enumerate([1, 1, 6, 6]):
            _insert(db_path, f"t-{i}", amount=amount)
        top = admin_client.get("/api/admin/overview").json()["totals"]["top_plan"]
        assert top["label"] == "Monthly" and top["count"] == 2


class TestAuditLog:
    def test_logins_are_recorded_and_the_log_is_paginated_newest_first(self, admin_client):
        for i in range(3):
            admin_client.post(BASE, json={"reference_id": f"m{i}", "amount": "1", "network": "TRX"})
        body = admin_client.get("/api/admin/audit", params={"page_size": 2}).json()
        assert body["total"] >= 4 and len(body["items"]) == 2
        assert body["items"][0]["created_at"] >= body["items"][1]["created_at"]
        actions = {i["action"] for i in admin_client.get("/api/admin/audit", params={"page_size": 50}).json()["items"]}
        assert {"auth.login", "transaction.manual_add"} <= actions

"""Supabase (PostgREST) access for the payment gateway.

Every method here is synchronous, so callers must reach them through
run_blocking() rather than awaiting them directly.
"""
from datetime import datetime, timezone
from typing import Any, Optional

from supabase import Client

class DataBase:
    def __init__(self, supabase: Client):
        self.supabase = supabase

    @staticmethod
    def _has_rows(result: Any) -> bool:
        return bool(getattr(result, "data", None))

    def upsert_discord_user(self, discord_id: str, username: Optional[str] = None) -> None:
        row = {"discord_id": discord_id}
        if username is not None:
            row["username"] = username
        self.supabase.table("discord_users").upsert(row).execute()

    def discord_user_exists(self, discord_id: str) -> bool:
        res = (
            self.supabase.table("discord_users")
            .select("discord_id")
            .eq("discord_id", discord_id)
            .limit(1)
            .execute()
        )
        return self._has_rows(res)

    def mark_discord_user_paid(self, discord_id: str) -> None:
        self.supabase.table("discord_users").update(
            {
                "paid": True,
                "paid_at": datetime.now(timezone.utc).isoformat(),
            }
        ).eq("discord_id", discord_id).execute()

    # Unified verification storage in one table.
    def is_payment_verified(self, reference_id: str) -> bool:
        """Check if a payment reference has already been verified."""
        res = (
            self.supabase.table("verified_payments")
            .select("id")
            .eq("reference_id", reference_id)
            .limit(1)
            .execute()
        )
        return self._has_rows(res)

    def mark_payment_verified(
        self,
        reference_id: str,
        amount: str,
        coin: str,
        key: str,
        network: Optional[str] = None,
        order_id: Optional[str] = None,
        transaction_id: Optional[str] = None,
    ) -> None:
        """Store a verified payment and generated key in one table."""
        row = {
            "reference_id": reference_id,
            "order_id": order_id,
            "transaction_id": transaction_id,
            "amount": amount,
            "coin": coin,
            "network": network,
            "key": key,
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }
        self.supabase.table("verified_payments").insert(row).execute()

    # Backward-compatible wrappers
    def is_transaction_verified(self, transaction_id: str) -> bool:
        return self.is_payment_verified(transaction_id)

    def mark_transaction_verified(
        self,
        transaction_id: str,
        amount: str,
        coin: str,
        network: Optional[str] = None,
        key: Optional[str] = None,
    ) -> None:
        self.mark_payment_verified(
            reference_id=transaction_id,
            amount=amount,
            coin=coin,
            key=key or "",
            network=network,
            transaction_id=transaction_id,
        )

    def is_order_verified(self, order_id: str) -> bool:
        return self.is_payment_verified(order_id)

    def mark_order_verified(self, order_id: str, amount: str, key: Optional[str] = None) -> None:
        self.mark_payment_verified(
            reference_id=order_id,
            amount=amount,
            coin="USDT",
            key=key or "",
            network="BINANCE_PAY",
            order_id=order_id,
        )
    
    def get_verified_payment(self, reference_id: str) -> Optional[dict]:
        """Fetch a single verified payment by reference.

        Scoped deliberately: this is the only read reachable from the support
        bot, and it requires the caller to already know a reference. The
        unbounded fetch_all_verified_payments() below must never be exposed
        to an LLM.
        """
        res = (
            self.supabase.table("verified_payments")
            .select("*")
            .eq("reference_id", reference_id)
            .limit(1)
            .execute()
        )
        rows = getattr(res, "data", None) or []
        return rows[0] if rows else None

    def fetch_all_verified_payments(self) -> list[dict]:
        """Fetch latest verified payments from the Database."""
        res = (
            self.supabase.table("verified_payments")
            .select("*")
            .order("verified_at", desc=True)
            .execute()
        )
        return res.data if self._has_rows(res) else []

    def add_manual_transaction(
        self,
        transaction_id: str,
        amount: str,
        coin: str,
        network: str,
        key: Optional[str] = None,
    ) -> None:
        """Manually add a transaction to verified_payments with optional key."""
        row = {
            "reference_id": transaction_id,
            "transaction_id": transaction_id,
            "amount": amount,
            "coin": coin,
            "network": network,
            "key": key or "",  # Optional key for manually added transactions
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }
        self.supabase.table("verified_payments").insert(row).execute()

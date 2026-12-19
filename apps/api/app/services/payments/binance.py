"""Binance deposit / Pay / gift-card verification.

Extracted from payment_service.py. The verification logic is unchanged; what
changed is ownership:

* Credentials arrive from Settings instead of a second load_dotenv() call, so
  importing this module has no side effects.
* One pooled httpx.Client replaces the fresh client every signed request used
  to open. That handshake was paid on every deposit lookup, price fetch and
  redeem — the largest avoidable latency in a verify.
* The CoinMarketCap key comes from config rather than a literal in source.
* USED_TX / USED_CODES are instance state rather than module globals.
"""
from __future__ import annotations

import hashlib
import hmac
import threading
import time
import urllib.parse
from decimal import Decimal
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.services.payments.errors import PaymentVerificationError
from app.services.payments.paypal_imap import PayPalMailbox
from app.services.payments.plans import adjust_amount

log = get_logger(__name__)

JsonObject = dict[str, Any]

BINANCE_BASE = "https://api.binance.com"
CMC_QUOTES_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/quotes/latest"


def _extract_tx_list(response: JsonObject | list[JsonObject]) -> list[JsonObject]:
    """Binance Pay returns {data: [...]} or {data: {transactionList: [...]}}
    depending on endpoint and account type."""
    if isinstance(response, list):
        return response

    data = response.get("data") if isinstance(response, dict) else None
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("transactionList"), list):
            return data.get("transactionList") or []
        if isinstance(data.get("rows"), list):
            return data.get("rows") or []

    if isinstance(response, dict):
        if isinstance(response.get("transactionList"), list):
            return response.get("transactionList") or []
        if isinstance(response.get("rows"), list):
            return response.get("rows") or []

    return []


def tx_id(tx: JsonObject) -> str:
    return str(tx.get("transactionId") or tx.get("orderId") or "")


class BinanceClient:
    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        paypal: PayPalMailbox | None = None,
    ):
        self._settings = settings
        self._api_key = settings.binance_api_key
        self._api_secret = settings.binance_api_secret
        # An injected client is owned by the caller (the lifespan's shared
        # pool); one we create here is ours to close.
        self._http = http or httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0))
        self._owns_http = http is None
        self._paypal = paypal

        self._used_tx: set[str] = set()
        self._used_codes: set[str] = set()
        self._used_lock = threading.Lock()

        self._price_cache: dict[str, tuple[Decimal, float]] = {}
        self._price_lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    # ---- used-transaction bookkeeping -----------------------------------
    # Per-process and lost on restart. The authoritative duplicate check is
    # the verified_payments table; this is only a fast local short-circuit.

    def mark_tx_used(self, transaction_id: str) -> None:
        with self._used_lock:
            self._used_tx.add(transaction_id)

    def is_tx_used(self, transaction_id: str) -> bool:
        with self._used_lock:
            return transaction_id in self._used_tx

    # ---- signed requests -------------------------------------------------

    def _sign(self, params: JsonObject) -> JsonObject:
        params = params.copy()
        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = 60000
        query = urllib.parse.urlencode(params)
        params["signature"] = hmac.new(
            self._api_secret.encode(), query.encode(), hashlib.sha256
        ).hexdigest()
        return params

    def signed_get(self, path: str, params: JsonObject) -> JsonObject | list[JsonObject]:
        if not self.configured:
            log.error("binance credentials missing")
            return []

        try:
            resp = self._http.get(
                BINANCE_BASE + path,
                params=self._sign(params),
                headers={"X-MBX-APIKEY": self._api_key},
            )
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as e:
            log.error("binance request failed", extra={"extra": {"path": path, "error": str(e)}})
            return []
        except ValueError:
            log.error("binance returned unparseable JSON", extra={"extra": {"path": path}})
            return []

    # ---- deposits / transactions ----------------------------------------

    def fetch_deposits(self, coin: str = "USDT", limit: int = 20) -> list[JsonObject]:
        result = self.signed_get(
            "/sapi/v1/capital/deposit/hisrec", {"coin": coin, "limit": limit}
        )
        return result if isinstance(result, list) else []

    def fetch_last_transactions(self, limit: int = 5) -> list[JsonObject]:
        resp = self.signed_get("/sapi/v1/pay/transactions", {"limit": limit})
        tx_list = _extract_tx_list(resp)
        tx_list.sort(key=lambda x: int(x.get("transactionTime") or 0), reverse=True)
        return tx_list

    # ---- pricing ---------------------------------------------------------

    def get_price(self, symbol: str = "LTCUSDT") -> Decimal:
        """Current LTC price in USD, cached.

        The cache TTL is long (24h by default) because CoinMarketCap's free
        tier is quota-limited, and a stale price only shifts the LTC amount
        quoted to a customer slightly.

        KNOWN INCONSISTENCY, preserved from the original: the 0.1 buffer is
        added to the returned value but the *unbuffered* price is cached, so
        the first call after expiry quotes 0.1 higher than every cached call
        that follows. Left as-is here so this extraction is behaviour-
        preserving; worth fixing deliberately, in its own change, once it is
        clear which of the two is the intended quote.
        """
        if symbol == "LTCUSDT":
            with self._price_lock:
                cached = self._price_cache.get(symbol)
                if cached and (time.time() - cached[1]) <= self._settings.cmc_price_ttl_seconds:
                    return cached[0]

        r = self._http.get(
            CMC_QUOTES_URL,
            headers={
                "X-CMC_PRO_API_KEY": self._settings.cmc_api_key,
                "Accept": "application/json",
            },
            params={"symbol": "LTC", "convert": "USD"},
        )
        r.raise_for_status()
        price = Decimal(str(r.json()["data"]["LTC"]["quote"]["USD"]["price"]))

        if symbol == "LTCUSDT":
            with self._price_lock:
                self._price_cache[symbol] = (price, time.time())

        return price + Decimal("0.1")  # small buffer against drift

    def ltc_for_usdt(self, usdt_amount: Decimal) -> Decimal:
        price = self.get_price("LTCUSDT")
        if price <= 0:
            log.error("ltc price unavailable")
            return Decimal("0")
        return round((usdt_amount / price) + Decimal("0.006"), 4)

    # ---- gift cards ------------------------------------------------------

    def redeem_gift_card(self, code: str) -> JsonObject:
        if not self.configured:
            log.error("binance credentials missing")
            return {}

        params = self._sign({"code": code.strip()})
        try:
            resp = self._http.post(
                BINANCE_BASE + "/sapi/v1/giftcard/redeemCode",
                data=params,
                headers={
                    "X-MBX-APIKEY": self._api_key,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            log.info("gift card redeemed")
            return data
        except httpx.HTTPStatusError as e:
            try:
                err = e.response.json()
            except Exception:  # noqa: BLE001
                err = e.response.text
            log.error("gift card redeem failed", extra={"extra": {"error": str(err)}})
            detail = err if isinstance(err, dict) else {"message": str(err)}
            return {
                "success": False,
                "status_code": e.response.status_code,
                "error": detail,
                "message": detail.get("msg") if isinstance(detail, dict) else str(err),
            }
        except Exception as e:  # noqa: BLE001
            log.error("gift card redeem error", extra={"extra": {"error": str(e)}})
            return {
                "success": False,
                "status_code": 502,
                "error": {"message": str(e)},
                "message": str(e),
            }

    def redeem_once(self, code: str) -> JsonObject:
        with self._used_lock:
            if code in self._used_codes:
                log.warning("gift card code already used in this process")
                return {}

        result = self.redeem_gift_card(code)

        if result and result.get("success", True):
            with self._used_lock:
                self._used_codes.add(code)

        return result

    def redeem_amount(self, code: str) -> Decimal:
        """Redeem one gift card and return its raw value in USDT (not snapped
        to a tier), so several cards can be summed before a tier is chosen.

        Redemption is irreversible. Raises PaymentVerificationError when
        Binance rejects the code; returns 0 when the code was already used by
        this process or the response carried no usable amount.
        """
        result = self.redeem_once(code.strip())
        if not result:
            return Decimal("0")

        if result.get("success") is False:
            raise PaymentVerificationError(
                detail=_redeem_error_detail(result.get("error")),
                status_code=_redeem_status(result),
            )

        data = result.get("data") or {}
        try:
            raw_amount = Decimal(str(data.get("amount") or "0"))
        except Exception:  # noqa: BLE001
            return Decimal("0")

        if str(data.get("token") or "").upper() == "LTC":
            raw_amount *= self.get_price("LTCUSDT")
        return raw_amount

    # ---- verification ----------------------------------------------------

    def verify_payment(
        self,
        transaction_id: str | None = None,
        coin: str = "USDT",
        limit: int = 20,
        paypal_trx_id: str | None = None,
        redeem_code: str | None = None,
    ) -> Decimal:
        """Verify a payment, in priority order: Binance TX, PayPal, gift card.

        Returns the tier amount in USDT, or 0 if nothing matched.
        """
        try:
            tx_id_clean = (transaction_id or "").strip()
            paypal_id_clean = (paypal_trx_id or "").strip()
            redeem_code_clean = (redeem_code or "").strip()

            # 1. Binance deposit
            if tx_id_clean:
                network = "LTC" if coin.upper() == "LTC" else "TRX"
                for tx in self.fetch_deposits(coin, limit) or []:
                    tx_identifier = str(tx.get("txId") or "")
                    if not tx_identifier or tx_identifier != tx_id_clean:
                        continue
                    if network and tx.get("network") != network:
                        continue

                    try:
                        amount = Decimal(str(tx.get("amount")))
                    except Exception:  # noqa: BLE001
                        continue

                    if coin.upper() == "LTC":
                        amount *= self.get_price("LTCUSDT")

                    amount = adjust_amount(amount)
                    if amount <= 0:
                        continue

                    log.info("binance deposit matched", extra={"extra": {"amount": str(amount)}})
                    return amount

            # 2. PayPal
            if paypal_id_clean and not self.is_tx_used(paypal_id_clean):
                paypal_amount = (
                    self._paypal.amount_for_transaction(paypal_id_clean)
                    if self._paypal
                    else None
                )
                if paypal_amount is not None:
                    amount = adjust_amount(Decimal(str(paypal_amount)))
                    if amount > 0:
                        self.mark_tx_used(paypal_id_clean)
                        log.info("paypal matched", extra={"extra": {"amount": str(amount)}})
                        return amount

            # 3. Gift card
            if redeem_code_clean:
                amount = adjust_amount(self.redeem_amount(redeem_code_clean))
                if amount > 0:
                    self.mark_tx_used(redeem_code_clean)
                    log.info("gift card matched", extra={"extra": {"amount": str(amount)}})
                    return amount

            return Decimal("0")

        except PaymentVerificationError:
            raise
        except Exception as e:  # noqa: BLE001
            log.error("verify_payment error", extra={"extra": {"error": str(e)}})
            return Decimal("0")

    def verify_payment_by_coin(
        self, coin: str = "USDT", limit: int = 20
    ) -> tuple[Decimal, str | None]:
        """Find the latest valid unused deposit for a coin."""
        try:
            deposits = self.fetch_deposits(coin, limit)
            if not deposits:
                log.info("no deposits found")
                return Decimal("0"), None

            network = "LTC" if coin.upper() == "LTC" else "TRX"

            for tx in deposits:
                tx_identifier = str(tx.get("txId") or "")
                try:
                    amount = Decimal(str(tx.get("amount")))
                except Exception:  # noqa: BLE001
                    continue

                if not tx_identifier or self.is_tx_used(tx_identifier):
                    continue
                if tx.get("status") != 1:
                    continue
                if network and tx.get("network") != network:
                    continue

                if coin.upper() == "LTC":
                    amount = amount * self.get_price("LTCUSDT")

                amount = adjust_amount(amount)
                if amount <= 0:
                    continue

                self.mark_tx_used(tx_identifier)
                log.info("crypto deposit matched", extra={"extra": {"amount": str(amount)}})
                return amount, tx_identifier

            return Decimal("0"), None
        except Exception as e:  # noqa: BLE001
            log.error("verify_payment_by_coin error", extra={"extra": {"error": str(e)}})
            return Decimal("0"), None

    def verify_payment_with_order_id(self, order_id: str) -> Decimal:
        """Check for a Binance Pay transaction with the given order id."""
        txs = self.fetch_last_transactions(limit=50)
        if not txs:
            log.info("no binance pay transactions found")
            return Decimal("0")

        wanted = str(order_id).strip()

        for tx in txs:
            if not tx_id(tx):
                continue

            # Field naming varies by account and product.
            candidate_ids = [
                str(tx.get("orderId") or ""),
                str(tx.get("merchantTradeNo") or ""),
                str(tx.get("prepayId") or ""),
                str(tx.get("transactionId") or ""),
            ]
            if wanted not in candidate_ids:
                continue

            raw_amount = tx.get("orderAmount")
            if raw_amount is None:
                raw_amount = tx.get("amount")
            try:
                amount = Decimal(str(raw_amount or "0"))
            except Exception:  # noqa: BLE001
                amount = Decimal("0")

            log.info("binance pay order matched", extra={"extra": {"amount": str(amount)}})
            return amount

        log.info("no binance pay match for order id")
        return Decimal("0")


def _redeem_error_detail(err: object) -> str:
    if isinstance(err, dict):
        code = err.get("code")
        msg = err.get("msg") or err.get("message")
        if code is not None and msg:
            return f"Redeem failed ({code}): {msg}"
        if msg:
            return f"Redeem failed: {msg}"
        return f"Redeem failed: {err}"
    return f"Redeem failed: {err or 'unknown error'}"


def _redeem_status(result: JsonObject) -> int:
    status_code = int(result.get("status_code") or 400)
    return 400 if 400 <= status_code < 500 else 502

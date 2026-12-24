"""Payout destinations: which are offered, and whether an address is well formed.

A crypto transfer cannot be called back, so an address is checked against its
built-in checksum, not just its shape: a single mistyped character is caught here
rather than after the money has gone.
"""

from __future__ import annotations

import hashlib
import re
from typing import Literal

PayoutMethod = Literal["TRX", "LTC", "BINANCE_PAY"]

METHOD_LABELS: dict[str, str] = {"TRX": "USDT (TRON)", "LTC": "Litecoin", "BINANCE_PAY": "Binance Pay ID"}

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def valid_address(method: str, address: str) -> bool:
    if method == "TRX":
        return _base58_version(address) == 0x41
    if method == "LTC":
        # L..., M... and the older 3... addresses; or native segwit/taproot (ltc1...).
        return _base58_version(address) in (0x30, 0x32, 0x05) or _valid_ltc_bech32(address)
    if method == "BINANCE_PAY":
        return re.fullmatch(r"[0-9]{6,12}", address) is not None
    return False


def _base58_version(address: str) -> int | None:
    """The version byte of a valid Base58Check address, else None."""
    if not 26 <= len(address) <= 35 or any(c not in _B58 for c in address):
        return None
    number = 0
    for char in address:
        number = number * 58 + _B58.index(char)
    try:
        raw = number.to_bytes(25, "big")
    except OverflowError:
        return None
    checksum = hashlib.sha256(hashlib.sha256(raw[:21]).digest()).digest()[:4]
    return raw[0] if raw[21:] == checksum else None


def _valid_ltc_bech32(address: str) -> bool:
    text = address.lower()
    if address not in (text, address.upper()) or not text.startswith("ltc1") or not 40 <= len(text) <= 90:
        return False
    data = text[4:]
    if any(c not in _BECH32 for c in data):
        return False
    values = [ord(c) >> 5 for c in "ltc"] + [0] + [ord(c) & 31 for c in "ltc"] + [_BECH32.index(c) for c in data]
    check = 1
    for value in values:
        top = check >> 25
        check = (check & 0x1FFFFFF) << 5 ^ value
        for bit, generator in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)):
            check ^= generator if (top >> bit) & 1 else 0
    # Witness version 0 uses bech32; later versions use bech32m.
    return check == (1 if data[0] == "q" else 0x2BC830A3)

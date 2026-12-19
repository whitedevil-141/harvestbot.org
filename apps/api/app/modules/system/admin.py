"""Operator diagnostics, behind admin auth."""

from __future__ import annotations

import time

import httpx
from fastapi import APIRouter, Depends

from app.integrations.binance import BINANCE_BASE
from app.modules.auth.deps import require_admin

router = APIRouter(prefix="/system", tags=["admin:system"], dependencies=[Depends(require_admin)])


@router.get("/binance")
async def binance_reachability() -> dict:
    """Can this host reach Binance at all?

    Payment verification fails identically whether credentials are wrong or the
    request never arrives, and the second is the common cause on a new host
    (Binance geo-blocks regions and cloud ranges with a 451 from the edge).
    /api/v3/time is public and unsigned, so it separates the two.

    Always a 200; the error is the payload, because the app's catch-all would
    otherwise hide the one detail this exists to report.
    """
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
            r = await client.get(f"{BINANCE_BASE}/api/v3/time")
        return {
            "reachable": True,
            "status": r.status_code,
            "text": r.text[:500],
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001
        # The class name is the diagnosis: ConnectTimeout = blocked/firewalled,
        # ConnectError = DNS/no route, ReadTimeout = reachable but slow. httpx
        # raises several with an empty message, so fall back to repr.
        return {
            "reachable": False,
            "error": type(exc).__name__,
            "detail": (str(exc) or repr(exc))[:500],
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
        }

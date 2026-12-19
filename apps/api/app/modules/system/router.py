"""Process liveness, mounted at /api.

Owned by neither product surface on purpose. A liveness probe describes the
process, not a route group: mounting it under /api/website would imply the
service is down whenever that group is, which is not what it measures.
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["system"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Unauthenticated so load balancers and uptime monitors can probe it.

    Deliberately says nothing beyond "the process is up".
    """
    return {"status": "ok"}

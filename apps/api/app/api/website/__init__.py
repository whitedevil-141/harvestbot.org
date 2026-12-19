"""Website API surface, mounted at /api/website."""
from app.api.website.router import MOUNTS, website_router

__all__ = ["MOUNTS", "website_router"]

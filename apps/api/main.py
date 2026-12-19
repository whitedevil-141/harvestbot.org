"""Deprecated entry point — kept so `uvicorn main:app` keeps working.

The application now lives in the `app` package. Use `uvicorn app.main:app`;
this shim exists so the deploy unit does not have to change in the same window
as the code, and should be deleted once it has.
"""

from app.main import app  # noqa: F401

# Single stage: this service is API-only and has no frontend build step. The
# admin UI is a separate application that talks to /api/chatbot/admin.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Build toolchain for any chromadb transitive wheels that need compiling,
# removed in the same layer so it does not ship in the image.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl && rm -rf /var/lib/apt/lists/*

# The lock file, not requirements.txt: this image carries chromadb, supabase
# and openai together, a combination that does not survive an unpinned
# install for long.
COPY requirements.lock.txt .
RUN pip install --no-cache-dir -r requirements.lock.txt

COPY app ./app

# Runtime state (admin.db + Chroma) lives on a volume; create it up front so
# the directory is owned by the unprivileged user rather than root.
RUN mkdir -p /app/data && \
    useradd --create-home --uid 10001 appuser && \
    chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS http://localhost:8000/api/v1/health || exit 1

# Single worker, deliberately, and now for more reasons than when this was
# only the AI service:
#   - the default session store is a per-process dict, so a second worker
#     would hold a divergent copy of every conversation;
#   - rate-limit buckets are per-process, so limits would apply inconsistently;
#   - BinanceClient's used-transaction set is per-process, so its duplicate
#     guard would be bypassed roughly half the time;
#   - the KeyAuth stats cache would be refreshed once per worker.
#
# To scale out: set SESSION_BACKEND=redis, move rate limiting to a shared
# store, and confirm the Supabase verified_payments check is the authoritative
# duplicate guard — only then raise --workers.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

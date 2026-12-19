FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# The lock file, not requirements.txt: a reproducible runtime set.
COPY requirements.lock.txt .
RUN pip install --no-cache-dir -r requirements.lock.txt

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini .

RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS http://localhost:8000/api/health || exit 1

# Migrations are NOT run on boot: applying schema changes to the production
# database should be a deliberate step (`docker compose run --rm api alembic
# upgrade head`), never a side effect of a restart.
#
# One worker, deliberately:
#   - rate-limit buckets are per-process, so a second worker would give every
#     client double the allowance;
#   - BinanceClient's used-transaction set is per-process (the database's
#     unique constraint is the real guard, this is a fast-path);
#   - the KeyAuth stats cache would be refreshed once per worker.
# Client IPs: uvicorn only honours X-Forwarded-For when the TCP peer is listed in
# FORWARDED_ALLOW_IPS (default 127.0.0.1). Set it to your reverse proxy's address
# in the host's environment; never "*", which lets any client spoof its address.
# Sessions and login throttling live in the database, so they already work with
# more workers. To scale out, move rate limiting to a shared store first.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]

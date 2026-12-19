# harvestbot.org

Monorepo for the HarvestBot site, its payment API and the admin dashboard.

| Path | What | Stack |
|---|---|---|
| `apps/web` | Marketing site, checkout and the `/admin` dashboard. Static export on GitHub Pages at harvestbot.org. | Next.js 16, React 19, Tailwind 4 |
| `apps/api` | Payment gateway and admin API, served at api.harvestbot.org. | FastAPI, async SQLAlchemy, Postgres (Supabase), Alembic |

Each app has its own README and tests. See [`apps/api/README.md`](apps/api/README.md) for the API.

## Run it locally

```bash
# 1. API  (http://localhost:8000, docs at /docs)
cd apps/api
python -m venv .venv && .venv/Scripts/activate      # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                                  # set DATABASE_URL=sqlite+aiosqlite:///./dev.db for a zero-setup DB
python -m app.cli create-admin you@example.com        # prompts for a password
uvicorn app.main:app --reload

# 2. Web  (http://localhost:3000)
cd apps/web
npm ci
npm run dev
```

Open the site as **`localhost`** (not `127.0.0.1`). The admin session is a cookie,
and the browser only shares it between pages on the same hostname. The web app
finds the API on the same hostname, port 8000.

The dashboard is at `/admin`.

## Checks

```bash
cd apps/api && pytest && ruff check app alembic
cd apps/web && npm run lint && npm run typecheck && npm run build
```

When the API's routes or schemas change:

```bash
cd apps/api && python scripts/generate_openapi.py    # refresh docs/openapi.json
cd apps/web && npm run gen:api                       # refresh the typed client
```

CI fails if either generated file is stale.

## Deploying

- **Web**: merging to `main` publishes `apps/web` to GitHub Pages
  (`.github/workflows/web-deploy.yml`).
- **API**: build `apps/api/Dockerfile` (build context `apps/api`). Set the
  variables from `apps/api/.env.example`, then run `alembic upgrade head` as a
  deliberate step. Migrations never run on boot. Set `FORWARDED_ALLOW_IPS` to your
  reverse proxy so client IPs (and therefore login throttling) are accurate.

## Secrets

`.env` files are git-ignored; only `.env.example` files are tracked. Never paste
real credentials into an example file.

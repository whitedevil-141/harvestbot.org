# HarvestBot API

FastAPI service behind harvestbot.org. It does two jobs:

- **Payment gateway.** Verifies Binance deposits, Binance Pay orders and gift-card
  redeems, issues the KeyAuth license, and links the buyer's Discord account.
- **Admin API.** Session-authenticated endpoints behind the dashboard in
  `apps/web`: transactions (list, add manually, remove), overview analytics, an
  audit log, and account security (password, 2FA, sessions).

Data lives in Postgres (Supabase) via async SQLAlchemy; schema changes go through Alembic.

## Run it locally

```bash
cd apps/api
python -m venv .venv && .venv/Scripts/activate        # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                                   # then fill it in

# Easiest database for local work: a SQLite file, created on first start.
#   DATABASE_URL=sqlite+aiosqlite:///./dev.db
# Postgres: `docker compose --profile dev up db`, then
#   DATABASE_URL=postgresql://postgres:postgres@localhost:5432/harvestbot
#   alembic upgrade head

python -m app.cli create-admin you@example.com         # prompts for a password
uvicorn app.main:app --reload                          # http://localhost:8000/docs
```

Run the web app on `http://localhost:3000` and open it as **localhost**, not
`127.0.0.1`: the admin session is a cookie, and the browser only shares it between
pages on the same hostname.

## Tests

```bash
pytest                      # unit + API tests on in-memory SQLite, no network, no credentials
ruff check app alembic

# Migration and race tests against a real Postgres:
TEST_POSTGRES_URL=postgresql://postgres:postgres@localhost:5432/postgres pytest app/tests/test_postgres.py
```

The suite refuses to touch the network (`conftest.py` installs a tripwire), so a
test that would call Binance or KeyAuth fails loudly instead of spending money.

## Layout

```
app/
  main.py            app factory, lifespan, CORS, middleware
  routing.py         mounts every router, plus the legacy /api/v1 and /api aliases
  container.py       the payment services, built once at startup
  cli.py             create-admin / reset-password / revoke-sessions / list-admins
  core/              config, logging, rate limiting, client IP
  db/                engine + sessions, models, base
  modules/
    auth/            login, sessions, CSRF, throttling, TOTP
    transactions/    admin list / add / void / restore / export / overview
    audit/           append-only audit log
    payments/        verify flow, plans, repository (atomic claim)
    discord/         OAuth login/callback, role webhook
    stats/           public stats, /vars/resources
    system/          health, admin diagnostics
  integrations/      Binance, KeyAuth, notifications
alembic/             migrations
docs/openapi.json    committed API spec (the web app generates its types from it)
docs/rls.sql         manual Row Level Security step, see below
```

## Admin authentication

- Admins are rows in `admin_users`. There is no default account: create the first
  with `python -m app.cli create-admin`.
- Login sets an opaque 256-bit token in an `HttpOnly` cookie (`hb_session`). Only
  its SHA-256 is stored, so a database leak cannot be replayed. Sessions idle out
  after 12 h and live at most 7 days; logging out or changing the password revokes
  them server side.
- State-changing requests need an `X-CSRF-Token` header (returned by `/login` and
  `/me`) and an `Origin` on the allow-list.
- Failed logins are counted in the database (so a restart does not reset them):
  5 per address+account, 20 per address, and 20 per account from any address.
- Optional TOTP two-factor, enrolled from the dashboard.
- The per-account cap means anyone who knows an admin's email can lock that
  account by guessing wrongly. The owner unlocks it with
  `python -m app.cli clear-throttle you@example.com`.

In production set `SESSION_COOKIE_DOMAIN=.harvestbot.org` so the cookie set by
`api.harvestbot.org` is also sent for pages on `harvestbot.org`.

**Client IPs.** The limiters use the TCP peer address and ignore `X-Forwarded-For`,
which a client can forge. Behind a reverse proxy, set `FORWARDED_ALLOW_IPS` to the
proxy's address so uvicorn rewrites the peer from the header, and only for that peer.

## Transactions: "remove" is a void

A payment row is never deleted. Removing one marks it `voided` and records who,
when and why. The reference stays in the table, so the same Binance transaction or
gift-card code cannot be replayed to mint another license. A voided row can be
restored. Every change is written to the audit log in the same transaction.

## Pricing mode

Which price list checkout accepts (`promo` 1/3/6/25, `regular` 2/5/8/35, or `both`)
is controlled from the dashboard's **Pricing** page, or directly:

- `GET /api/admin/settings/pricing` — the mode in force, where it came from, the options.
- `PUT /api/admin/settings/pricing` `{"mode": "regular", "reason": "..."}` — takes effect
  for checkout immediately, is written to the audit log and announced in Discord.
- `GET /api/website/pricing` — public; what the website reads to show matching prices.

The choice is stored in the `app_settings` table and wins over the `PRICING_MODE`
environment variable, which is only the default for a database nobody has changed.
Other running instances pick a change up within 10 seconds. If the table is missing
(migration 0002 not applied yet) the API keeps using `PRICING_MODE`.

## Database changes

`alembic upgrade head` is additive: it adds columns to `verified_payments` and
creates the admin tables and `app_settings`, without changing existing rows. Existing rows become
`status='completed'`, `source='auto'`. The Discord bot shares these tables, so
nothing is renamed or dropped. Migrations are never run on boot; run them yourself.

`docs/rls.sql` enables Row Level Security on the older tables. It is **not** part
of the migration: if the Discord bot reads them with Supabase's anon key it would
stop working. Read the comments in that file before running it.

## Configuration

Everything is environment variables; `.env.example` lists them with comments.
Deployment notes (workers, proxies, migrations) are in the `Dockerfile`.

The shim `main.py` keeps `uvicorn main:app` working for hosts configured with the
old start command. Prefer `uvicorn app.main:app`.

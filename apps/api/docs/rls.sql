-- Row Level Security for the tables that predate the admin rebuild.
--
-- NOT applied by `alembic upgrade head`, on purpose. The Discord bot shares this
-- database. If it talks to Supabase with the *anon* key (PostgREST), enabling RLS
-- on a table makes that table return nothing to it, and the bot breaks. Confirm
-- how the bot connects first:
--   * service-role key or a direct Postgres connection  -> bypasses RLS, safe.
--   * anon / publishable key                             -> switch the bot to the
--     service-role key (or add explicit policies) BEFORE running this.
--
-- Why it matters: Supabase serves `public` over a REST API with a key that ships
-- in client code. While RLS is off, anyone holding that key can read and change
-- these tables, including every license key in verified_payments.
--
-- The API in this repo connects with DATABASE_URL as the table owner, which
-- bypasses RLS, so it is unaffected either way.
--
-- Run it in the Supabase SQL editor, one statement at a time, and check the bot
-- after each. To undo a table: ALTER TABLE <name> DISABLE ROW LEVEL SECURITY;

ALTER TABLE public.verified_payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.payment_sessions  ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.discord_users     ENABLE ROW LEVEL SECURITY;

-- With RLS on and no policy, anon/authenticated are denied everything: that is the
-- intent for all three tables (only the backend and the bot's privileged key
-- should touch them). Belt and braces, also drop the table grants:
REVOKE ALL ON public.verified_payments FROM anon, authenticated;
REVOKE ALL ON public.payment_sessions  FROM anon, authenticated;
REVOKE ALL ON public.discord_users     FROM anon, authenticated;

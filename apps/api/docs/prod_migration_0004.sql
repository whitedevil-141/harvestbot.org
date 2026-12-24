-- Plain SQL equivalent of alembic/versions/0004_reseller_codes.py.
-- Additive and idempotent: safe to run more than once.
-- STATUS: APPLIED to production on 2026-12-24 via the Supabase connector (migration harvestbot_0004_reseller_codes).

ALTER TABLE resellers ADD COLUMN IF NOT EXISTS old_codes json;

-- Resellers made before this had a code of their own; it becomes an old code.
UPDATE resellers SET old_codes = json_build_array(code), code = discord_invite_code
WHERE discord_invite_code IS NOT NULL AND discord_invite_code <> code AND old_codes IS NULL;

-- Move Alembic from 0003 to 0004.
UPDATE alembic_version SET version_num = '0004' WHERE version_num = '0003';

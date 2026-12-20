-- Plain SQL equivalent of alembic/versions/0002_app_settings.py.
-- Additive and idempotent: safe to run more than once.
-- STATUS: APPLIED to production on 2026-12-20 via the Supabase connector (migration harvestbot_0002_app_settings).

CREATE TABLE IF NOT EXISTS app_settings (
    key         varchar(64)  NOT NULL,
    value       text         NOT NULL,
    updated_at  timestamptz  NOT NULL,
    updated_by  varchar(320),
    CONSTRAINT pk_app_settings PRIMARY KEY (key)
);

ALTER TABLE app_settings ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('REVOKE ALL ON app_settings FROM %I', r);
        END IF;
    END LOOP;
END $$;

-- Move Alembic from 0001 to 0002.
UPDATE alembic_version SET version_num = '0002' WHERE version_num = '0001';

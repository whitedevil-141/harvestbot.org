-- Plain SQL equivalent of alembic/versions/0005_reseller_clicks.py.
-- Additive and idempotent: safe to run more than once.
-- STATUS: APPLIED to production on 2026-12-25 via the Supabase connector (migration harvestbot_0005_reseller_clicks).

CREATE TABLE IF NOT EXISTS reseller_clicks (
    reseller_id  varchar(36)  NOT NULL,
    day          date         NOT NULL,
    link         varchar(16)  NOT NULL,
    clicks       bigint       NOT NULL,
    visitors     bigint       NOT NULL,
    CONSTRAINT pk_reseller_clicks PRIMARY KEY (reseller_id, day, link),
    CONSTRAINT fk_reseller_clicks_reseller_id_resellers FOREIGN KEY (reseller_id) REFERENCES resellers (id),
    CONSTRAINT ck_reseller_clicks_link_valid CHECK (link IN ('website','discord'))
);

ALTER TABLE reseller_clicks ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('REVOKE ALL ON reseller_clicks FROM %I', r);
        END IF;
    END LOOP;
END $$;

-- Move Alembic from 0004 to 0005.
UPDATE alembic_version SET version_num = '0005' WHERE version_num = '0004';

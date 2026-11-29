-- Least privilege. setuhaul_app is what the API connects as.
--  * no access to source.* (the evidence copy, which also holds driver names/phones/licences)
--  * SELECT/INSERT/UPDATE on ops.*; no DELETE/TRUNCATE except the test barrier
--  * fixture rebuilds, migrations and imports run as the owner, never as the app
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'setuhaul_app') THEN
    CREATE ROLE setuhaul_app LOGIN PASSWORD 'local-dev-only';
  END IF;
END $$;

REVOKE ALL ON SCHEMA source FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA source FROM setuhaul_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA ops TO setuhaul_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA ops TO setuhaul_app;
GRANT DELETE ON ops.race_barrier TO setuhaul_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ops TO setuhaul_app;

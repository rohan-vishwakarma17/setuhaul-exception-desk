-- Open replacement requests (from driver exceptions knowable at the clock, or created at runtime).
CREATE TABLE ops.requests (
    request_id text PRIMARY KEY,
    shipment_id text NOT NULL REFERENCES ops.shipments,
    facility_id text NOT NULL REFERENCES ops.facilities,
    requested_at timestamptz NOT NULL,
    earliest_start timestamptz,
    latest_finish timestamptz,
    latest_meaning text NOT NULL DEFAULT 'UNKNOWN',
    kind text NOT NULL,
    state text NOT NULL DEFAULT 'OPEN' CHECK (state IN ('OPEN','RESOLVED','ESCALATED','DUPLICATE')),
    source_ref text NOT NULL,
    provenance text NOT NULL
);
-- the role is created in 020; on a brand-new server (e.g. hosted) it does not exist yet at this point
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'setuhaul_app') THEN CREATE ROLE setuhaul_app LOGIN PASSWORD 'local-dev-only'; END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON ops.requests TO setuhaul_app;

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
GRANT SELECT, INSERT, UPDATE ON ops.requests TO setuhaul_app;

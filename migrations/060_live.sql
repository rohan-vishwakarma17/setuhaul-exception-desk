-- Live operation (product decision 2026-11-29): real time in Asia/Kolkata; the 4 Aug 2026 seed is base data moved onto
-- the current day; coordinators/admins add drivers, vehicles, shipments, docks, hours and outages.

-- Clock: SCENARIO = injected clock (tests, evidence replays); LIVE = now(). day_offset = days the seed was moved forward.
ALTER TABLE ops.clock ADD COLUMN IF NOT EXISTS mode text NOT NULL DEFAULT 'SCENARIO' CHECK (mode IN ('SCENARIO', 'LIVE'));
ALTER TABLE ops.clock ADD COLUMN IF NOT EXISTS base_day date;
ALTER TABLE ops.clock ADD COLUMN IF NOT EXISTS day_offset integer;
-- LIVE story clock: clock = now() - live_lag. Set at base load so the snapshot's 09:36 is the moment of loading.
ALTER TABLE ops.clock ADD COLUMN IF NOT EXISTS live_lag interval NOT NULL DEFAULT '0';

-- Drivers added at runtime carry a display name and contact details (PII: masked before any model call).
-- owner-operators have no carrier
ALTER TABLE ops.drivers ALTER COLUMN carrier_id DROP NOT NULL;
ALTER TABLE ops.drivers ADD COLUMN IF NOT EXISTS display_name text;
ALTER TABLE ops.drivers ADD COLUMN IF NOT EXISTS phone text;
ALTER TABLE ops.drivers ADD COLUMN IF NOT EXISTS email text;
ALTER TABLE ops.drivers ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT true;
ALTER TABLE ops.drivers ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();

-- Vehicles: not rebuilt by fixtures (master data), seed rows upserted by the live loader.
CREATE TABLE IF NOT EXISTS ops.vehicles (
    vehicle_id text PRIMARY KEY,
    carrier_id text,
    registration text NOT NULL,
    vehicle_type text NOT NULL,
    max_gvw_kg integer CHECK (max_gvw_kg IS NULL OR max_gvw_kg > 0),
    refrigerated boolean NOT NULL DEFAULT false,
    active boolean NOT NULL DEFAULT true,
    provenance text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Slot generation per facility (seed: JAI 08:00-21:00, GGN 09:00-17:00, 60 min). Editable by the facility coordinator.
ALTER TABLE ops.facilities ADD COLUMN IF NOT EXISTS first_slot time;
ALTER TABLE ops.facilities ADD COLUMN IF NOT EXISTS last_slot_start time;
ALTER TABLE ops.facilities ADD COLUMN IF NOT EXISTS slot_minutes integer CHECK (slot_minutes IS NULL OR slot_minutes BETWEEN 15 AND 240);

-- Seed events still to happen today, applied by the worker at their (moved) time through the same service paths
-- that new entries use. One row per source event; applied_at makes it idempotent.
CREATE TABLE IF NOT EXISTS ops.seed_feed (
    feed_id text PRIMARY KEY,                 -- e.g. 'ETA:ETA006', 'GATE_IN:SHP1004', 'OUTAGE:DEVT002'
    kind text NOT NULL,
    due_at timestamptz NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}',
    applied_at timestamptz,
    result text
);
CREATE INDEX IF NOT EXISTS seed_feed_due ON ops.seed_feed (due_at) WHERE applied_at IS NULL;

GRANT SELECT, INSERT, UPDATE ON ops.vehicles, ops.seed_feed TO setuhaul_app;
GRANT DELETE ON ops.slots TO setuhaul_app;
-- Coordinators onboard drivers: a verified email is linked to that driver's principal (driver roles only; enforced in app.admin).
GRANT INSERT, UPDATE ON meta.auth_links TO setuhaul_app;

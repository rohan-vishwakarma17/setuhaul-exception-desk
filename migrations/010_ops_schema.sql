-- Runtime schema. Built from source.* by app/fixture.py "as of" an injected clock, plus
-- tagged synthetic additions. Every row carries provenance: SEED | SEED_DERIVED | SYNTHETIC:<tag> | RUNTIME.
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE SCHEMA IF NOT EXISTS ops;
SET search_path = ops;

CREATE TABLE clock (
    id integer PRIMARY KEY CHECK (id = 1),
    scenario_now timestamptz NOT NULL,
    fixture text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE fixture_log (
    id bigserial PRIMARY KEY,
    fixture text NOT NULL,
    clock timestamptz NOT NULL,
    kind text NOT NULL,               -- EXCLUDED_LATER | DERIVED_STATE | QUARANTINED | FLAG | SYNTHETIC
    entity text NOT NULL,
    entity_id text NOT NULL,
    detail text NOT NULL,
    built_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE facilities (
    facility_id text PRIMARY KEY,
    facility_name text NOT NULL,
    timezone text NOT NULL,
    open_time time NOT NULL,
    close_time time NOT NULL,
    provenance text NOT NULL
);

CREATE TABLE facility_policy (
    facility_id text PRIMARY KEY REFERENCES facilities,
    authority text NOT NULL CHECK (authority IN ('COMPANY_OPERATED','THIRD_PARTY','UNKNOWN')),
    gate_to_dock_min integer NOT NULL CHECK (gate_to_dock_min >= 0),
    exit_allowance_min integer NOT NULL CHECK (exit_allowance_min >= 0),
    hold_ttl_min integer NOT NULL CHECK (hold_ttl_min > 0),
    warehouse_window_min integer NOT NULL CHECK (warehouse_window_min > 0),
    last_new_start time,               -- facility-local; NULL = no rule (Gurugram)
    last_start_inclusive boolean NOT NULL DEFAULT true,
    in_progress_buffer_min integer NOT NULL DEFAULT 10,
    exact_dock_type boolean NOT NULL DEFAULT true,
    heavy_threshold_kg integer,        -- RULE004 (Jaipur only)
    provenance text NOT NULL
);

CREATE TABLE facility_version (
    facility_id text PRIMARY KEY REFERENCES facilities,
    version bigint NOT NULL DEFAULT 1
);

CREATE TABLE docks (
    dock_id text PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities,
    dock_code text NOT NULL,
    dock_type text NOT NULL CHECK (dock_type IN ('STANDARD','REEFER','HEAVY')),
    supports_refrigerated boolean NOT NULL,
    max_vehicle_weight_kg integer NOT NULL,
    provenance text NOT NULL,
    UNIQUE (facility_id, dock_code)
);

CREATE TABLE slots (
    slot_id text PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities,
    dock_id text NOT NULL REFERENCES docks,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL CHECK (ends_at > starts_at),
    slot_status text NOT NULL CHECK (slot_status IN ('OPEN','BLOCKED','CLOSED')),
    block_reason text,
    provenance text NOT NULL
);

CREATE TABLE drivers (
    driver_id text PRIMARY KEY,
    carrier_id text NOT NULL,
    provenance text NOT NULL          -- no names, phones or licences: they stay in source.*
);

CREATE TABLE shipments (
    shipment_id text PRIMARY KEY,
    order_reference text NOT NULL UNIQUE,
    driver_id text NOT NULL REFERENCES drivers,
    vehicle_id text NOT NULL,
    destination_facility_id text NOT NULL REFERENCES facilities,
    load_weight_kg integer NOT NULL,
    required_dock_type text NOT NULL,
    temperature_control_required boolean NOT NULL,
    priority_code text NOT NULL,
    priority_rank integer NOT NULL,
    expected_unload_min integer NOT NULL,
    current_status text NOT NULL,
    original_eta_ts timestamptz NOT NULL,
    verified_gvw_kg integer,           -- NULL = gross vehicle weight not verified
    gvw_provenance text,
    provenance text NOT NULL
);

CREATE TABLE checkins (
    shipment_id text PRIMARY KEY REFERENCES shipments,
    facility_id text NOT NULL REFERENCES facilities,
    gate_in_ts timestamptz,
    dock_in_ts timestamptz,
    unload_start_ts timestamptz,
    unload_end_ts timestamptz,
    gate_out_ts timestamptz,
    queue_state text,
    actual_dock_id text REFERENCES docks,
    provenance text NOT NULL
);

CREATE TABLE eta_events (
    eta_event_id text PRIMARY KEY,
    shipment_id text NOT NULL REFERENCES shipments,
    source_kind text NOT NULL CHECK (source_kind IN
        ('PLAN','DRIVER_DECLARED','WAREHOUSE_ESTIMATE','OPERATIONS_OVERRIDE','UNRECORDED_FIELD')),
    precision text NOT NULL CHECK (precision IN ('POINT','RANGE','DELAY_ONLY')),
    eta_start timestamptz,
    eta_end timestamptz,
    confidence text NOT NULL CHECK (confidence IN ('LOW','MEDIUM','HIGH','UNKNOWN')),
    event_ts timestamptz,              -- when the driver said it / the fact occurred (NULL = unknown)
    observed_ts timestamptz,           -- when SetuHaul received it
    recorded_ts timestamptz NOT NULL,  -- when it was written
    source_ref text,
    note text,
    provenance text NOT NULL,
    CHECK (precision <> 'RANGE' OR (eta_start IS NOT NULL AND eta_end IS NOT NULL AND eta_end >= eta_start))
);

CREATE TABLE outages (
    outage_id text PRIMARY KEY,
    dock_id text NOT NULL REFERENCES docks,
    kind text NOT NULL,
    during tstzrange NOT NULL,
    reason text NOT NULL,
    recorded_ts timestamptz NOT NULL,
    provenance text NOT NULL
);

CREATE TABLE appointments (
    appointment_id text PRIMARY KEY,
    shipment_id text NOT NULL REFERENCES shipments,
    facility_id text NOT NULL REFERENCES facilities,
    dock_id text NOT NULL REFERENCES docks,
    slot_id text REFERENCES slots,
    service tstzrange NOT NULL,
    status text NOT NULL CHECK (status IN
        ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS','COMPLETED','CANCELLED','NO_SHOW','REJECTED')),
    is_current boolean NOT NULL,
    booking_source text NOT NULL,
    booked_at timestamptz NOT NULL,
    confirmed_at timestamptz,
    cancelled_at timestamptz,
    cancellation_reason text,
    replaced_appointment_id text REFERENCES appointments,
    superseded_by text REFERENCES appointments,
    at_risk_reason text,
    quarantine_reason text,
    provenance text NOT NULL,
    -- closes the seed gap (audit A22): an active booking can never hide behind is_current = false
    CONSTRAINT active_implies_current CHECK
        (status NOT IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') OR is_current)
);
CREATE UNIQUE INDEX ux_ops_one_current_active_appointment ON appointments (shipment_id)
    WHERE is_current AND status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS');

CREATE TABLE quotes (
    quote_id text PRIMARY KEY,
    shipment_id text NOT NULL REFERENCES shipments,
    facility_id text NOT NULL REFERENCES facilities,
    dock_id text NOT NULL REFERENCES docks,
    slot_id text REFERENCES slots,
    service tstzrange NOT NULL,
    checked_at timestamptz NOT NULL,   -- scenario clock when the option was computed
    facility_version bigint NOT NULL,
    constraints jsonb NOT NULL,
    rules jsonb NOT NULL,
    principal_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE holds (
    hold_id text PRIMARY KEY,
    shipment_id text NOT NULL REFERENCES shipments,
    facility_id text NOT NULL REFERENCES facilities,
    dock_id text NOT NULL REFERENCES docks,
    slot_id text REFERENCES slots,
    service tstzrange NOT NULL,
    state text NOT NULL CHECK (state IN
        ('HELD','AWAITING_WAREHOUSE','CONFIRMED','EXPIRED','REJECTED','RELEASED','STALE')),
    quote_id text REFERENCES quotes,
    created_scenario timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,   -- authoritative; enforced at read/commit time
    replaces_appointment_id text REFERENCES appointments,
    result_appointment_id text REFERENCES appointments,
    decided_by text,
    decided_at timestamptz,
    decision_note text,
    principal_id text NOT NULL,
    provenance text NOT NULL DEFAULT 'RUNTIME'
);
CREATE UNIQUE INDEX ux_one_live_hold_per_shipment ON holds (shipment_id) WHERE state IN ('HELD','AWAITING_WAREHOUSE');

-- The single authoritative occupancy table. Legacy bookings, in-progress work, holds and new
-- appointments all contend here. Half-open [start, end) ranges; no two ACTIVE claims may overlap on a dock.
CREATE TABLE claims (
    claim_id bigserial PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities,
    dock_id text NOT NULL REFERENCES docks,
    during tstzrange NOT NULL CHECK (lower_inc(during) AND NOT upper_inc(during) AND NOT isempty(during)),
    kind text NOT NULL CHECK (kind IN ('APPOINTMENT','HOLD','IN_PROGRESS')),
    state text NOT NULL CHECK (state IN ('ACTIVE','RELEASED','QUARANTINED')),
    shipment_id text REFERENCES shipments,
    appointment_id text REFERENCES appointments,
    hold_id text REFERENCES holds,
    note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    released_at timestamptz,
    CONSTRAINT no_overlapping_active_claims EXCLUDE USING gist (dock_id WITH =, during WITH &&) WHERE (state = 'ACTIVE')
);
CREATE INDEX ix_claims_shipment ON claims (shipment_id) WHERE state = 'ACTIVE';

CREATE TABLE idempotency (
    principal_id text NOT NULL,
    idem_key text NOT NULL,
    request_hash text NOT NULL,
    http_status integer NOT NULL,
    response jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (principal_id, idem_key)
);

CREATE TABLE outbox (
    outbox_id bigserial PRIMARY KEY,
    kind text NOT NULL,
    facility_id text,
    shipment_id text,
    recipient_kind text NOT NULL,      -- DRIVER | WAREHOUSE_SANDBOX | COORDINATOR
    payload jsonb NOT NULL,
    dedupe_key text NOT NULL UNIQUE,
    state text NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','SENT','DELIVERED','FAILED','CANCELLED')),
    attempts integer NOT NULL DEFAULT 0,
    created_scenario timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
    audit_id bigserial PRIMARY KEY,
    scenario_ts timestamptz NOT NULL,
    wall_ts timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor text NOT NULL,
    action text NOT NULL,
    entity text NOT NULL,
    entity_id text NOT NULL,
    outcome text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}',
    correlation_id text
);

CREATE TABLE principals (
    principal_id text PRIMARY KEY,     -- auth subject (Supabase user id in hosted mode)
    role text NOT NULL CHECK (role IN ('DRIVER','COORDINATOR','WAREHOUSE','DEMO_ADMIN')),
    driver_id text REFERENCES drivers,
    facility_id text REFERENCES facilities,
    label text NOT NULL,
    provenance text NOT NULL,
    CHECK ((role = 'DRIVER') = (driver_id IS NOT NULL)),
    CHECK (role NOT IN ('COORDINATOR','WAREHOUSE') OR facility_id IS NOT NULL)
);

-- Test-only rendezvous so concurrent clients meet at the claim boundary (enabled by SETUHAUL_RACE_BARRIER=1).
CREATE TABLE race_barrier (
    run_id text NOT NULL,
    client text NOT NULL,
    arrived_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, client)
);

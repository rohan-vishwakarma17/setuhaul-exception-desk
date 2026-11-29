-- Milestone 3: conversations, coordinator cases, durable jobs, facility batches, contacts, masking dictionary.
SET search_path = ops;

CREATE TABLE conversations (
    conversation_id text PRIMARY KEY,
    principal_id text NOT NULL REFERENCES principals,
    driver_id text NOT NULL REFERENCES drivers,
    shipment_id text REFERENCES shipments,          -- NULL until the trip is resolved
    status text NOT NULL CHECK (status IN ('ACTIVE','HANDED_OFF','CLOSED')),
    state jsonb NOT NULL DEFAULT '{}',              -- structured turn state: enough to resume without the model
    turn_count integer NOT NULL DEFAULT 0,
    model_calls integer NOT NULL DEFAULT 0,
    tool_calls integer NOT NULL DEFAULT 0,
    created_scenario timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX ux_one_active_conversation ON conversations (principal_id, COALESCE(shipment_id, '-')) WHERE status = 'ACTIVE';

CREATE TABLE chat_turns (
    turn_id bigserial PRIMARY KEY,
    conversation_id text NOT NULL REFERENCES conversations,
    role text NOT NULL CHECK (role IN ('DRIVER','ASSISTANT','OPERATIONS','SYSTEM')),
    text_raw text NOT NULL,                         -- shown only to the conversation's driver and the facility coordinator
    text_redacted text NOT NULL,                    -- what the model and exports see
    mode text NOT NULL CHECK (mode IN ('LIVE','REPLAY','DEGRADED','TEMPLATE','HUMAN','DRIVER')),
    provider text,
    model text,
    cards jsonb NOT NULL DEFAULT '[]',              -- structured UI from tool output (options, confirmation, case)
    tool_trace jsonb NOT NULL DEFAULT '[]',
    guard text,                                     -- e.g. TIMES_NOT_FROM_TOOLS -> reply replaced by template
    correlation_id text,
    idem_key text,
    scenario_ts timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX ux_turn_idem ON chat_turns (conversation_id, idem_key) WHERE idem_key IS NOT NULL;

CREATE TABLE contacts (
    contact_id text PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities,
    contact_role text NOT NULL,
    has_email boolean NOT NULL,
    escalation_order integer NOT NULL,
    provenance text NOT NULL                        -- names/emails/phones stay in source.*
);

CREATE TABLE cases (
    case_id text PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities,
    shipment_id text NOT NULL REFERENCES shipments,
    conversation_id text REFERENCES conversations,
    trigger text NOT NULL,
    reason text NOT NULL,
    owner_role text NOT NULL,
    owner_principal text REFERENCES principals,
    status text NOT NULL CHECK (status IN ('OPEN','IN_PROGRESS','RESOLVED')),
    due_at timestamptz NOT NULL,
    next_action text NOT NULL,
    context jsonb NOT NULL DEFAULT '{}',
    notification_status text NOT NULL DEFAULT 'PENDING',
    driver_followups integer NOT NULL DEFAULT 0 CHECK (driver_followups <= 2),
    outcome text,
    created_scenario timestamptz NOT NULL,
    updated_scenario timestamptz NOT NULL
);
CREATE UNIQUE INDEX ux_one_open_case_per_shipment ON cases (shipment_id) WHERE status <> 'RESOLVED';

CREATE TABLE jobs (
    job_id bigserial PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('FACILITY_BATCH','DELIVER_OUTBOX','CASE_FOLLOWUP')),
    facility_id text,
    run_at timestamptz NOT NULL,                    -- scenario time
    state text NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','DONE','FAILED')),
    attempts integer NOT NULL DEFAULT 0,
    last_error text,
    payload jsonb NOT NULL DEFAULT '{}',
    dedupe_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);

CREATE TABLE batch_runs (
    batch_id bigserial PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities,
    window_start timestamptz NOT NULL,
    ran_at_scenario timestamptz NOT NULL,
    ran_at_wall timestamptz NOT NULL DEFAULT now(),
    trigger_events integer NOT NULL,
    result jsonb NOT NULL,
    UNIQUE (facility_id, window_start)
);

-- Exact strings to mask before any model call or export (names of drivers and contacts).
-- It is itself sensitive: readable by the app role only for masking; never returned by the API.
CREATE TABLE pii_terms (
    term text PRIMARY KEY,
    kind text NOT NULL
);

ALTER TABLE outbox ADD COLUMN delivered_at timestamptz, ADD COLUMN last_error text, ADD COLUMN recipient_ref text;

GRANT SELECT, INSERT, UPDATE ON conversations, chat_turns, contacts, cases, jobs, batch_runs, pii_terms TO setuhaul_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ops TO setuhaul_app;

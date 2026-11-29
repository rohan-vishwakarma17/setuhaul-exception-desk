# 4 · Architecture sketch (Milestone 1, proposed)

One container serves the built React app and the FastAPI API. One Postgres database (local: Homebrew PostgreSQL 16; hosted: Supabase Free). SQLite stays the reproducible source; an idempotent importer copies it into a read-only `source` schema and builds runtime tables in `ops`.

```mermaid
flowchart LR
  subgraph Clients
    D[Driver chat<br/>React, mobile]
    C[Coordinator workbench<br/>React]
    W[Sandbox warehouse inbox<br/>simulated, labelled]
  end
  subgraph App["FastAPI (one container)"]
    AUTH[Auth: verify Supabase JWT<br/>role + driver/facility scope]
    CONV[Conversation service<br/>turn state, limits, PII mask]
    GW[Model gateway<br/>Gemini free tier · replay adapter]
    TOOLS[Typed tools<br/>resolve_trip · get_context · record_eta<br/>get_options · select_option · get_status · hand_off]
    FEAS[check_feasibility<br/>one function, per-rule results]
    BOOK[Booking service<br/>quote → hold → confirm/await → supersede]
    SCHED[Facility scheduler<br/>FCFS baseline · priority+ageing]
    JOBS[Job runner<br/>batch · expiry · outbox · on-wake]
    CLK[Injectable clock]
  end
  subgraph PG["Postgres"]
    SRC[(source.*<br/>imported seed, read-only)]
    OPS[(ops.*<br/>dock_claims EXCLUDE gist<br/>appointments · holds · cases<br/>eta_events · idempotency · audit)]
    Q[(jobs · outbox)]
  end
  D --> AUTH --> CONV --> GW
  CONV --> TOOLS
  C --> AUTH
  W --> AUTH
  TOOLS --> FEAS & BOOK
  SCHED --> FEAS
  BOOK --> FEAS
  BOOK --> OPS
  FEAS --> OPS & SRC
  JOBS --> Q & BOOK & SCHED
  CLK -.-> FEAS & BOOK & JOBS
```

## Occupancy representation (the core integrity choice)

`ops.dock_claims(claim_id, facility_id, dock_id, during tstzrange '[)', kind, state, shipment_id, appointment_id?, hold_id?, source)`

- **kind:** `LEGACY_APPOINTMENT` (imported, conservative interval = max(slot, slot_start + unload)), `IN_PROGRESS` (conservative end), `HOLD`, `APPOINTMENT`, `OUTAGE`.
- **Constraint:** `EXCLUDE USING gist (dock_id WITH =, during WITH &&) WHERE (state = 'ACTIVE')`.
- A shipment may own one `APPOINTMENT` claim (current) **and** one `HOLD` claim for a replacement at the same time; both contend for dock time through the same constraint. The per-shipment rule ("one current active appointment") stays a separate unique index on `ops.appointments`.
- Legacy conflicts (A06 weight, A07 spill, A09 history) are imported as-is with a `quarantine_reason`; where two legacy claims physically overlap (APT1014A spill into APT1017), the later-booked one is imported as `state = 'QUARANTINED'` (not an active claim, visible to coordinators) so the constraint can be created without deleting or "fixing" evidence.

## Booking state diagram (draft)

```mermaid
stateDiagram-v2
  [*] --> QUOTED: get_options (0 capacity)
  QUOTED --> HELD: driver selects (revalidate; claim interval)
  QUOTED --> STALE: revalidation fails
  HELD --> CONFIRMED: company-operated facility · same txn supersedes old appointment
  HELD --> AWAITING_WAREHOUSE: third-party facility
  HELD --> EXPIRED: hold timeout (old appointment kept)
  AWAITING_WAREHOUSE --> CONFIRMED: authorised approval within 30 min + revalidate
  AWAITING_WAREHOUSE --> REJECTED: authorised rejection (old kept)
  AWAITING_WAREHOUSE --> EXPIRED: no reply in 30 min (old kept)
  HELD --> HANDED_OFF: unknown authority / human trigger
  CONFIRMED --> SUPERSEDED: later replacement commits
  CONFIRMED --> CANCELLED: authorised release
```

Open item feeding this diagram: facility authority (problem definition §1.10).

## Environment notes found in Milestone 1

| Need | Found on this Mac | Consequence |
|---|---|---|
| Python | 3.14.6 (Anaconda) | pin 3.12 in the container; local venv in M2 |
| PostgreSQL | Homebrew `postgresql@16` 16.16 | local Postgres for migrations and race tests without Docker |
| Docker | not installed | Supabase **local** stack (needs Docker) and the one-container build can't run yet |
| Node / npm | not installed | React build blocked until Node is installed |

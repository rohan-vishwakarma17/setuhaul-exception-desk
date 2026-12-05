# Architecture

This document explains how the SetuHaul exception desk is put together and why. It follows the layering the project
brief asks for (page 3): the conversation reads and explains, business tools compute, scheduling logic applies the rules
across all trucks, the database is the system of record, and people handle what carries risk.

| Layer (brief p3) | What it does here | Where |
|---|---|---|
| Conversation | Reads free text in any language, asks one question at a time, calls tools, explains results | `app/conversation.py`, `app/llm.py` |
| Business tools | Trip context, ETA, constraints, options, selection, status, hand-off; each validated and authorised | `Tools` class in `app/conversation.py`, `app/booking.py` |
| Scheduling logic | One feasibility function; facility batches ranking competing trucks | `app/feasibility.py`, `app/scheduler.py`, `app/worker.py` |
| Database | Occupancy, bookings, holds, cases, jobs and audit; overlap is impossible at the schema level | `migrations/`, PostgreSQL 16 |
| Human operations | Owned cases with due times, take-over, no-show confirmation, warehouse approval | `app/cases.py`, coordinator and warehouse pages |

The model never decides whether capacity exists, whether a truck fits a dock, how competing trucks are ranked, or
whether a booking committed. Those answers come from code and constraints, and every time the assistant states must
appear in a tool result.

## 1. System context

```mermaid
flowchart LR
  subgraph People
    D["Driver<br/>phone, any language"]
    C["Coordinator<br/>Jaipur / Gurugram"]
    R["Reviewer<br/>read-only"]
    W["Warehouse planner<br/>(sandbox inbox)"]
  end
  subgraph Vercel["Vercel (region hnd1)"]
    UI["React app<br/>/driver and coordinator portal"]
    API["FastAPI<br/>one Python function"]
    CRON["Daily cron 00:05 IST"]
  end
  subgraph Supabase["Supabase (ap-northeast-1)"]
    AUTH["Auth<br/>phone OTP, e-mail"]
    PG[("PostgreSQL 16<br/>source · ops · meta")]
  end
  LLM["OpenRouter<br/>free models only"]
  D & C & R & W --> UI
  UI -- "JWT" --> API
  D & C & R --> AUTH
  API -- "JWKS verify" --> AUTH
  API -- "setuhaul_app role" --> PG
  CRON --> API
  API -- "masked text + bound tools" --> LLM
```

The API and the database sit in the same region (Tokyo), which took the coordinator board from 6–9 s to about 0.3 s.

## 2. Deployment

| Piece | Choice | Notes |
|---|---|---|
| Frontend | React 19 + Vite build served by Vercel as static files | `/driver` and `/` are rewrites to the same `index.html`; staff pages are lazy-loaded so phones download only the chat |
| API | FastAPI in one Vercel Python function (`api/index.py`), 300 s max duration | Cold start opens the pool on demand; `psycopg.OperationalError` and pool timeouts become a clean `503 DB_UNAVAILABLE` |
| Database | Supabase PostgreSQL 16 | API uses the transaction pooler (port 6543, prepared statements off); migrations and the daily reload use the session pooler (5432) as owner |
| Auth | Supabase Auth | ES256 tokens verified against JWKS; drivers sign in by phone code, staff by e-mail |
| Background work | No always-on worker | Due jobs run on ordinary requests (at most every 20 s) and on the daily cron; expiry never depends on the worker |
| Model | OpenRouter free tier (`google/gemma-4-31b-it:free`, two NVIDIA Nemotron free fallbacks) | A Gemini adapter is also included; `LLM_PROVIDER=none` gives the deterministic offline path used by tests and CI |
| Secrets | `.env` locally, Vercel's encrypted environment in production | Nothing secret is in the repository or the browser bundle |

Locally the same code runs as one process: `make dev` starts PostgreSQL 16 on port 54329, builds the UI and serves
both from uvicorn, with a background worker thread.

## 3. Code map

```
app/
  api.py           HTTP routes, auth context, read-only guard, error mapping, serverless tick
  auth.py          JWT verification (Supabase JWKS or local dev issuer), principal resolution
  booking.py       quotes, select/hold/confirm, warehouse replies, outages, status, idempotency, audit, outbox
  feasibility.py   Snapshot of one facility at a clock + the rule-by-rule feasibility check
  scheduler.py     FCFS and priority+ageing planners over open requests (proposals only)
  conversation.py  chat engine: state, bound tools, model loop, reply guard, degraded mode, driver allow-list
  llm.py           model gateway: OpenRouter / Gemini adapters, scripted adapter for replays, zero-spend guard
  pii.py           masking before any model call or transcript export (incl. Indian scripts)
  cases.py         case triggers, take-over, messages, resolution, no-show flags, driver nudges
  worker.py        durable jobs: facility batches, outbox delivery, escalation routing
  live.py          live clock, daily base reload, seed feed
  demo_cast.py     hosted presentation cast: 13 extra drivers, 14 trips rebuilt on each reload
  admin.py         coordinator data entry: drivers, vehicles, shipments, check-ins, docks, hours, outages
  tower.py         workbench read models: slot grid, slot check, case history, live integrity, docs
  fixture.py       builds scenario states from the snapshot (morning, evening, race10, ...)
web/src/
  pages/Driver*.tsx           driver app (phone login, chat, option cards)
  pages/ControlTower.tsx      dock grid + slot inspector
  pages/Escalations.tsx       exception cases with evidence and actions
  pages/Conversations.tsx     every driver chat, live
  pages/Scheduler.tsx         live integrity checks, recorded race, FCFS vs priority plan
  pages/Manage.tsx            data entry; pages/Phases.tsx docs
migrations/        001 source schema · 010 ops schema · 020 roles · 030 chat/cases/jobs · 040–080 later additions
scripts/           rebuild, import, audit traces, race, evaluation, drills, load, browser smoke, deploy
tests/             114 integration tests against a real 4-worker server and PostgreSQL
```

## 4. Data model

Three schemas keep evidence and runtime apart.

- `source.*` is the academy snapshot imported unchanged from SQLite, with parity checks on row counts, content, the four
  views and the two partial indexes. Only the owner role can read it.
- `ops.*` is what the service runs on. Seed rows are copied in with `provenance = 'SEED'`; everything created at runtime
  is marked `RUNTIME`.
- `meta.auth_links` maps a verified sign-in e-mail to a role template.

```mermaid
erDiagram
  facilities ||--o{ docks : has
  facilities ||--|| facility_policy : "rules (gate-to-dock, last start, authority, grace)"
  docks ||--o{ slots : publishes
  drivers ||--o{ shipments : drives
  shipments ||--o{ eta_events : "ETA history (source, confidence, precision)"
  shipments ||--o| checkins : "gate-in, dock-in, unload, gate-out"
  shipments ||--o{ requests : "open rebooking request"
  shipments ||--o{ quotes : "options shown (time-stamped)"
  shipments ||--o{ holds : "selections"
  shipments ||--o{ appointments : "bookings (one current)"
  docks ||--o{ claims : "occupied intervals"
  holds ||--o| claims : "claims while live"
  appointments ||--o| claims : "claims while live"
  docks ||--o{ outages : "breakdown / maintenance"
  drivers ||--o{ conversations : chats
  conversations ||--o{ chat_turns : turns
  shipments ||--o{ cases : "exceptions owned by a person"
  facilities ||--o{ jobs : "facility batches, delivery"
  facilities ||--o{ batch_runs : "plan results"
```

Supporting tables: `idempotency` (one response per principal + key), `outbox` (notifications with dedupe keys),
`audit_log` (every command with actor, outcome and correlation id), `principals`, `pii_terms`, `clock`, `seed_feed`.

### 4.1 One authoritative occupancy table

Legacy seed bookings, new holds and new appointments all occupy a dock through `ops.claims`:

```sql
during tstzrange NOT NULL CHECK (lower_inc(during) AND NOT upper_inc(during)),   -- half-open [start, end)
CONSTRAINT no_overlapping_active_claims
  EXCLUDE USING gist (dock_id WITH =, during WITH &&) WHERE (state = 'ACTIVE')
```

Two different slot ids can still overlap on the same physical dock (a 75-minute unload from 13:00 runs into a 14:00
window), so the constraint works on time intervals, not slot ids. Seed bookings that already conflicted in the snapshot
were imported as `QUARANTINED` claims and flagged for review, not deleted or silently fixed.

## 5. Feasibility: one function for everything

`Snapshot` reads one facility at one clock inside one transaction: docks, slots, outages, live claims (holds past
their expiry no longer count), shipments, check-ins, ETA history and current bookings. `Snapshot.check(shipment, dock,
start)` returns a verdict with one line per rule:

| Rule | Passes when |
|---|---|
| SHIPMENT_STATE | the shipment is not cancelled or completed |
| FACILITY_MATCH | the dock belongs to the shipment's destination |
| DOCK_TYPE | dock type matches; reefer needs a refrigerated dock; heavy loads need a heavy dock |
| CARGO_WEIGHT | load ≤ the dock's vehicle limit |
| GROSS_WEIGHT | verified gross vehicle weight ≤ limit (unverified is UNRESOLVED, never a pass) |
| RELEASE | start ≥ ready time = gate-in (if observed) or latest usable ETA, plus the gate-to-dock allowance |
| ETA_CONFIDENCE | the ETA is not low-confidence or a bare delay (UNRESOLVED otherwise) |
| NOT_IN_PAST | start ≥ clock |
| DRIVER_EARLIEST / DRIVER_LATEST | inside the driver's limits; "leave by 9" is checked as gate-out, unload end or start depending on what the driver meant |
| FACILITY_HOURS | service inside opening hours |
| LAST_NEW_START | Jaipur only: no new start after 21:00 (RULE005) |
| SLOT_PUBLISHED | an open published window |
| DOCK_OUTAGE | no outage overlaps |
| INTERVAL_FREE | no active claim from another shipment overlaps |
| IN_PROGRESS_PROTECTED | a truck already unloading keeps its dock until max(expected end, now + 10 min) |

A verdict is *showable* if nothing FAILs and *committable* if nothing is UNRESOLVED either. The same function serves the
options list, the facility planner, the Control Tower check and the final commit, so an option can never pass one path
and fail another for a different reason.

## 6. Booking lifecycle

```mermaid
stateDiagram-v2
  direction LR
  [*] --> Quote: get_options (no capacity used)
  Quote --> Refused: select, window gone or a rule fails<br/>(plain reason + next option)
  Quote --> Held: select, dock claimed (5 min)
  Held --> Confirmed: company-operated facility<br/>and verified gross weight
  Held --> AwaitingWarehouse: third-party facility
  AwaitingWarehouse --> Confirmed: warehouse APPROVE (≤ 30 min)
  AwaitingWarehouse --> Rejected: warehouse REJECT
  Held --> Expired: deadline passes
  AwaitingWarehouse --> Expired: 30 min pass
  Held --> Stale: new outage on that dock
  Confirmed --> InProgress: dock-in
  InProgress --> Completed: gate-out
  Confirmed --> NoShowSuspected: slot + facility grace, no gate-in
  NoShowSuspected --> NoShow: coordinator confirms
  Confirmed --> Superseded: replacement confirmed
  Refused --> [*]
  Rejected --> [*]
  Expired --> [*]
  Stale --> [*]
  Completed --> [*]
  NoShow --> [*]
  Superseded --> [*]
```

| State | Who moves it | What the driver sees |
|---|---|---|
| Quote | the driver asks for options | "available when checked at 10:32, not reserved" |
| Held | the driver selects | "held for you until 10:37" (and what is still needed) |
| Awaiting warehouse | the service, at a third-party site | "requested; the warehouse answers by 11:02; your booking stays" |
| Confirmed | the service (company site) or the warehouse | "Confirmed: D1, 13:00–13:45 today" |
| Refused | the commit check | the reason in plain words and the next feasible option |
| Assigned to a coordinator | case triggers | who owns it and when they will reply |

### 6.1 The select transaction

```mermaid
sequenceDiagram
  participant Dr as Driver (or coordinator)
  participant API
  participant DB as PostgreSQL
  Dr->>API: POST /quotes/{id}/select (Idempotency-Key)
  API->>DB: idempotency lookup (same key + same body → stored reply)
  API->>DB: lock shipment row (one command per truck at a time)
  API->>DB: lock the dock row (one claim per dock at a time)
  API->>DB: sweep expired holds, reject if a warehouse request is pending
  API->>DB: Snapshot.check again on committed state
  alt a rule fails
    API->>DB: audit + stored refusal (409, reason, next option)
  else feasible
    API->>DB: release the driver's own earlier hold (changed preference)
    API->>DB: insert hold + ACTIVE claim (exclusion constraint is the backstop)
    alt company-operated and committable
      API->>DB: supersede old appointment, insert new CONFIRMED, move claim, audit, outbox
    else third-party
      API->>DB: AWAITING_WAREHOUSE, 30-min deadline, warehouse request in the outbox
    end
  end
  API-->>Dr: outcome
```

Everything from the idempotency record to the outbox row commits in one transaction. If anything fails, the old booking
is untouched. Deadlocks and serialisation failures retry the whole command (it is idempotent); an exclusion violation
becomes a truthful "that window was just taken" refusal.

## 7. The conversation engine

```mermaid
sequenceDiagram
  participant Dr as Driver
  participant API
  participant M as Model
  participant DB as PostgreSQL
  Dr->>API: "tyre phat gaya, dedh ghanta late, 1 baje ke baad kuch milega?"
  API->>DB: authorise principal + conversation, dedupe resend, store turn
  API->>API: mask PII (names, phones, plates, licences, addresses, any script)
  API->>M: system rules + masked history + tools bound to this state
  M-->>API: record_eta(...), set_constraints(earliest 13:00)
  API->>DB: validated commands (permissions, arguments, state)
  API->>M: tool results
  M-->>API: get_options()
  API->>DB: feasibility + facility plan pick + time-stamped quotes
  API->>M: options
  M-->>API: reply in Hinglish
  API->>API: guard: every time from a tool? at most one question?
  API->>DB: store reply, tool trace, guard verdict, audit
  API-->>Dr: reply + option cards (buttons book through the same service)
```

- **Tools bound to state.** At most seven tools are offered: `get_trip_context`, `choose_trip` (only while no trip is
  bound), `record_eta`, `set_constraints`, `get_options`, `select_option`, `get_status`, `hand_off`. Each one checks
  permissions and arguments in code before it touches data.
- **What the model is told.** Ask only for missing facts; one question per reply; record the ETA in the same turn the
  driver states it; never compute durations; reply in the driver's language and script; always say the day with a time.
- **Reply guard.** A draft whose times do not appear in tool output (native digits are normalised first), or that asks
  more than one question, is sent back once to be rewritten. If it still fails, the driver gets a short honest text.
- **Degraded mode.** If the model is unavailable, over its cap or times out, the driver sees "assistant unavailable,
  your trip is saved" with Show options and Ask a coordinator buttons that use the same booking service.
- **Resends.** The same message within 120 s does not re-run tools; idempotency keys protect button presses.
- **Caps.** 500 characters per message, 30 turns, 6 tool calls per turn, 60 model calls per conversation, separate
  output and reasoning token budgets, and a zero-spend guard that only allows `:free` model ids.
- **Privacy.** Drivers receive an allow-listed view: no internal reasons, owner ids, contact chains, quote ids or guard
  verdicts. Coordinators see the full trace.

### 7.1 The scheduling tool inside the conversation

The facility planner (section 8) runs every five minutes. When the agent calls `get_options`, it also reads the latest
plan for that truck. If the planned window passes the same fresh feasibility check, it is ranked first and marked
`facility_plan_pick`. A stale plan is ignored. The planner reads structured rows only and returns a proposal with reason
codes; it never reads chat text and never books.

## 8. Facility scheduling

- **Trigger.** ETA revisions, check-ins and new requests enqueue one `FACILITY_BATCH` job per facility per five-minute
  window (`dedupe_key = BATCH:<facility>:<window end>`).
- **Model.** A shipment is a job, a dock is a machine, the release time is the ready time from section 5, unloading
  is the processing time, the appointment is a due time, and trucks already unloading are fixed.
- **Policies.** Both run on identical inputs. *FCFS* takes requests in arrival order and gives each the earliest feasible
  window. *Priority + ageing* orders by priority, raised one level per 30 minutes waited (capped at HIGH, so a LOW truck
  cannot wait forever and nothing overtakes CRITICAL), then by waiting time. A lookahead yields a window if taking it
  would strand a later truck.
- **Objective in plain words.** Less waiting, fewer missed appointments, fewer changes to bookings drivers already
  hold. Each run reports weighted delay, mean delay, unserved trucks with reasons, priority violations and changes to
  current bookings.
- **Output.** Proposals with reason codes such as `EARLIEST_FEASIBLE`, `YIELDED_TO_PROTECT_LATER_DEADLINE` and
  `NEEDS_GROSS_WEIGHT`. Planning never creates a booking.

## 9. Jobs, outbox and time

| Mechanism | How it stays correct |
|---|---|
| Jobs and outbox | Claimed with `FOR UPDATE SKIP LOCKED`; every effect keyed (`batch_runs` unique per facility window, outbox dedupe keys); state only moves forward; a killed worker leaves nothing lost or doubled |
| Hold expiry | Enforced by timestamp at read and commit time, so a sleeping host cannot keep an expired hold alive |
| Driver nudges | The assistant's open question is repeated after 10 and 20 minutes, then a DRIVER_UNRESPONSIVE case is opened at 30 |
| No-shows | Slot start + the facility's own grace (Jaipur 30 min, Gurugram 20 min) with no gate-in opens a case; a coordinator confirms before the dock is released |
| Warehouse sandbox | Third-party approvals go to a labelled sandbox inbox with approve, reject, expire and delivery-failure actions |

**Live clock.** The snapshot describes 4 August 2026 at 09:36. In live mode the clock is `now() - live_lag`: each day
the base data is rebuilt at its 09:36 state and anchored so that moment is now, and the snapshot's later events
(gate-ins, ETAs, outages) are fed in at their time. Anything coordinators add (drivers, vehicles, shipments, docks,
hours, outages, and the bookings and chats on those shipments) is kept across reloads. Activity on the seed trucks,
including everything the public demo logins do, is reset every night. On the hosted demo the same reload also rebuilds
a synthetic presentation cast (13 drivers, 14 trips covering the remaining situations) through the normal booking
services, so its trips always sit on today's date ([decision register, 2026-12-05](03_decision_register.md)).

## 10. Identity and access

| Role | Signs in with | Can read | Can change |
|---|---|---|---|
| Driver | phone + one-time code | own trips and own chats only (allow-listed view) | own ETA, limits, selections; ask for a person |
| Coordinator | e-mail | own facility's board, cases, chats, data | cases, bookings via the same service, data entry |
| Warehouse | e-mail | the sandbox inbox for its facility | approve or reject requests |
| Reviewer | e-mail | every coordinator page, both facilities; contact details masked | nothing (every non-GET is refused centrally) |
| Demo admin | e-mail | everything | clock control in scenario mode, demo reset |

- A phone account maps to exactly one active driver whose number matches, and only ever to the driver role. E-mail
  accounts map through `meta.auth_links`; the link is re-read on every request so a change takes effect at once.
- The API connects as `setuhaul_app`, which cannot read `source.*`. Only migrations and the daily reload use the owner.
- Identity never comes from message text or request bodies.

## 11. Failure handling

| Failure | What happens |
|---|---|
| Database paused or unreachable | `503 DB_UNAVAILABLE`, "try again"; no partial bookings (drill) |
| Model timeout, quota or cap | degraded mode with working buttons; the case and state are preserved (drill) |
| Worker killed mid-batch | the job is re-run; the batch result exists once (drill) |
| Two drivers take the same window | one wins; the other is told the window was just taken and gets the next option (race, 5 × 10 clients) |
| Duplicate message or retried button | stored reply returned; tools not re-run |
| Outage added while someone holds a window | affected holds become STALE immediately; bookings are flagged at risk |
| Warehouse never answers | the request expires at its deadline; the old booking stays |
| No feasible window | a case with owner and due time; the booking is kept; a failed night-contact is re-routed |

## 12. Designing for SetuHaul's scale

The brief (page 1) sets the scale: 280–360 loads a day, 6 facilities, 32 dock doors, 190–240 appointments a day,
15–25 exception messages on a normal day and 20–35 within 30 minutes in a spike, 5 coordinators per shift, no GPS.

- **Booking path.** Each command takes one shipment lock and one dock lock and checks one facility snapshot. Locks are
  per dock, so trucks at different docks never wait for each other. In the race test a commit takes 20–80 ms; a
  spike of 35 messages in 30 minutes is about one a minute.
- **Batching.** Competing requests are ranked once per facility every five minutes, so the cost grows with requests per
  facility, not with messages.
- **The real bottleneck is the model.** On the free tier a reply takes 20–60 s and the provider rate-limits. Booking
  buttons do not depend on the model, so drivers can still act during a provider outage. A paid model or a
  self-hosted one would remove this limit without changing the design.
- **Coordinators see exceptions, not traffic.** The board shows only cases, at-risk bookings and pending warehouse
  answers, which is what five people can work through in a spike.

## 13. Observability

- `audit_log`: every command with actor, action, entity, outcome, detail and correlation id.
- `chat_turns`: raw text, redacted text, model, mode (LIVE, REPLAY, TEMPLATE, DEGRADED, HUMAN), tool trace and guard verdict.
- `GET /api/coordinator/ops-status`: last batch, pending job age, failed deliveries (shown on the Control Tower).
- `GET …/integrity`: the four database invariants checked live, plus seven days of confirmations and refusals.

## 14. What production would add

An SMS or WhatsApp channel with verified numbers, telematics or FASTag ETAs, an always-on worker, warehouse system
integrations instead of the sandbox inbox, a paid or self-hosted model with higher rate limits, masking for unknown
names without a cue, and a measured manual baseline before claiming coordinator time saved.

# 3 · Decision register

Each decision records its rationale, source evidence and implementation results. Configurable business policies are prototype assumptions until confirmed by the client.

Owners: **SetuHaul Ops** (head of operations), **Warehouse** (facility planner), **Product** (Rohan Vishwakarma). Business owners are proposed; the client has not confirmed any of them.

---

### D1 - What must be collected before showing useful options?
- **Decision:** Identify intent, trip, ETA (point or range) and what it means (arrival / delay / repair duration), earliest acceptable start and any hard latest finish (with meaning: gate-out, unload end, unload start). Retrieve everything the backend holds. Ask only when an unknown changes the answer; browsing may proceed with labelled uncertainty, commitment may not.
- **Owner:** Product (wording), SetuHaul Ops (which constraints are hard).
- **Rationale:** Brief p3 - asking for backend facts wastes time; trusting the driver over the backend makes wrong promises.
- **Alternative considered:** fixed form with all fields up front - rejected: fails on "around 2 hours", "anything after 7".
- **Seed evidence:** MSG001 (ETA + earliest given, latest unknown), MSG005 "late by one hour" (meaning unknown), MSG003 "leave before 1:30" (meaning unknown, A16).
- **Unknowns:** whether latest-finish is legal (driver hours) - never inferred (U05).
- **Driver-visible:** one question per turn; options carry "checked at HH:MM".
- **Test:** three chats with fields marked *asked / retrieved / still unknown*. **Result (REPLAY through real tools):** SHP1006 asks only repair-vs-arrival (trip, dock type, unload, current booking retrieved via `get_trip_context`); THR010 asks only which trip; THR011 asks nothing and browses with zero booking mutations - `evidence/conversations/`. Live-model results: [evaluation report](10_evaluation.md). Field collection examples follow.

| Field | SHP1006 (MSG001) | SHP1013 (MSG005) | SHP1012 (MSG003) |
|---|---|---|---|
| Trip | retrieved (thread) | retrieved | retrieved |
| Facility, dock type, weight, unload | retrieved | retrieved | retrieved |
| ETA | stated "around 11:20" → MEDIUM | **asked**: "is 1 hour a new 11:00 arrival or more delay?" | stated 11:10, repair done |
| Earliest start | stated "after 12" | unknown → default = release time | default = release time |
| Latest finish | **asked** | not needed until options exist | stated 13:30, **asked** meaning (gate-out vs start) |
| Book or browse | browse first | - | browse first |

- **Result (failure → fix):** an unclear delay (`minutes_meaning = UNKNOWN`, e.g. MSG005 "late by one hour") used to be recorded silently as N min after the booked start; `record_eta` now refuses and asks (`DELAY_BASIS`). Regression: [SHP1013 scenario](../evidence/scenarios/SHP1013.json), see [docs/08](08_scenarios_and_failures.md).

### D2 - How does a conversation link to the right driver, shipment and appointment?
- **Decision:** Driver identity comes from authentication only. The server resolves eligible trips (driver's own, not CANCELLED/COMPLETED). One eligible trip → select directly. Several → the driver picks from *their own* list (order reference + destination; nothing about other drivers). A trip already gated in is shown as "in yard". Closed trips get a minimal status reply to their own driver only.
- **Owner:** Product.
- **Alternative:** match order numbers typed in chat - rejected: spoofable, typo-prone.
- **Seed evidence:** [`trace_MSG016`](../evidence/audit/trace_MSG016.md) - DRV004 → SHP1004 (gated in 09:25) + SHP1020 → unresolved, ask. [`trace_MSG001`](../evidence/audit/trace_MSG001.md) - DRV006 → SHP1006 via thread binding despite SHP1021. THR012 → SHP1019 closed (C06).
- **Test:** THR010 trace message → candidates → chosen appointment; an unauthorised DRV001 request for SHP1004 → 403 with no row content; THR012 minimal status. **Result (`tests/test_lifecycle.py::test_authorisation`, `test_closed_trip_status_only`):** DRV004 `/trips` → SHP1004 (in yard) + SHP1020; DRV001 → SHP1006 and → nonexistent SHP9999 both 403 `NOT_YOUR_TRIP` (no enumeration); no/forged token 401; GGN coordinator → JAI plan 403; DRV008/SHP1019 status-only, options 409 `TRIP_CLOSED`. Chat binding is covered by the [THR010 scenario](../evidence/scenarios/THR010.json).

### D3 - How is a revised ETA set and how sure is it?
- **Decision:** Keep source (plan, driver, warehouse, ops, gate observation), event time, observation time, recording time, precision (point/range/delay/repair) and confidence. A repair duration is not an arrival → clarify. Gate-in = observed presence (beats any estimate). Plan is the fallback and is labelled. Inbound updates are source-aware: an older-source estimate never overrides a newer observation; an operations override expires after a configurable time unless re-confirmed.
- **Seed evidence:** A02 (view mislabels 4 shipments as plan/HIGH), A03, A04, A05.
- **Applied to two messages:** MSG001 "Reaching around 11:20" → DRIVER_DECLARED point 11:20, MEDIUM, event 09:34. MSG005 "I am late by one hour" → DELAY_ONLY, ETA *unknown* (not 11:00) until the driver answers; ETA008 stored 11:00/LOW is shown to coordinators as "derived from plan + 60 min". MSG003 "Tyre repaired. I can reach 11:10" → arrival 11:10, HIGH (repair already done).
- **Test:** resolver + replay. **Result:** `Snapshot.release()` uses gate-in + allowance before any estimate; range → late bound; DELAY_ONLY → UNRESOLVED; `UNRECORDED_FIELD` imported for A02 with confidence UNKNOWN (`ops.fixture_log`). ETA_CONFIDENCE LOW blocks commit (SHP1013 shows `NEEDS_ETA_CONFIDENCE` in the scheduler). Conversation-side parsing is covered by the [SHP1013 scenario](../evidence/scenarios/SHP1013.json).

### D4 - What makes a slot feasible for this shipment?
- **Decision:** One shared function `check_feasibility(shipment, dock, start, clock)` returning per-rule results: facility match; dock type/reefer; cargo weight ≤ dock limit (conclusive block if over) and gross weight verified-or-unverified; release time (ETA or gate-in + gate-to-dock allowance); start ≥ driver earliest; full service interval `[start, start+unload)` inside hours; start ≤ facility last-start rule (JAI only); end ≤ driver latest finish (by its meaning); no overlap with any active claim on the dock; no dock event overlap; protected in-progress work with conservative end. Reserve the full unloading interval; adjacent windows on one dock only if the whole interval is claimed atomically.
- **Seed evidence:** pre-check table in `trace_MSG001` (normal case).
- **Result:** `test_reproduces_msg001_audit_precheck` - the real function reproduces all 23 audit pre-check verdicts. Normal, heavy and reefer per-rule traces: [`evidence/feasibility/traces.md`](../evidence/feasibility/traces.md) (SHP1006 D1 13:00 committable; SHP1016 D1 fails DOCK_TYPE + CARGO_WEIGHT, D6 12:30 showable but GROSS_WEIGHT unresolved; SHP1015 D5 fails DOCK_OUTAGE + SLOT_PUBLISHED, zero candidates → escalation).

### D5 - What does "available" mean while another driver is deciding?
- **Decision:** An option is a **quote**: `(shipment, dock, start, end, checked_at, input_version)`. Showing consumes zero capacity. Two readers can see the same quote; each is labelled "available when checked at HH:MM". Revalidated on selection and again at commit.
- **Required state:** quote id, checked_at, facility state version (monotonic per facility), rules applied.
- **Test:** two drivers read the same quote, one commits, the other's selection returns STALE with the next option. **Result:** ten drivers read the same D2 14:00 quote; one CONFIRMED, nine 409 STALE_OPTION each with a next option, ×5 runs ([integrity report](../evidence/integrity/integrity_report.md)). Quotes stored in `ops.quotes` with `checked_at` and `facility_version`.

### D6 - When does an option become a hold, request, reservation or confirmed booking?
- **Decision:** QUOTED → (explicit driver selection) HELD (exclusive, expires 5 min [A]) → if facility authority = COMPANY_OPERATED: CONFIRMED in the same transaction that supersedes the old appointment; if THIRD_PARTY: AWAITING_WAREHOUSE (claim kept, ≤ 30 min) → APPROVED→CONFIRMED / REJECTED / EXPIRED; UNKNOWN authority → coordinator. The old booking stays CONFIRMED (flagged AT_RISK) until a valid replacement commits or an authorised release.
- **Prototype policy:** Jaipur is company-operated; Gurugram requires third-party approval. Production authority needs client confirmation (problem definition §1.10).
- **Test:** state-transition table + rejection and expiry preserve the old appointment. **Result:** table in [docs/05 §5.3](05_booking_core.md); `test_hold_expiry_preserves_old`, `test_warehouse_approval_reject_expiry_duplicate`, `test_stale_option_refused_old_kept` - old appointment current after reject, expiry, stale and rollback.

### D7 - How are simultaneous requests ordered when capacity runs short?
- **Decision:** Protected first: in-progress work, current exclusive holds, confirmed commitments. Among uncommitted feasible requests in a facility batch: effective priority (CRITICAL 4 … LOW 1, +1 level per 30 min waited, capped at 3/HIGH so ageing never outranks CRITICAL), then waiting time since the request, then earliest release, then shipment id. Displacement only as a coordinator-approved proposal with new agreement from affected parties. Batch policy ≠ two clients racing on one quote (that is decided by the database transaction, first valid commit wins).
- **Seed run required:** SHP1006, SHP1012, SHP1013, SHP1014 with SHP1009's D4 11:00 commitment visible. **Result:** [comparison](../evidence/scheduler/comparison.md) - seed batch ties (all first windows at 13:00); what-if D3/D4 outage: FCFS 3 priority violations, weighted delay 2000 vs priority+ageing 0 violations, 1640, both 4/4 served. Ageing bound: NORMAL capped at 3. Counterexample and the SHP1012 unconfirmed-deadline caveat in [docs/05 §5.4](05_booking_core.md).

### D8 - When does the facility schedule recalculate, what is fixed, what is the objective?
- **Decision:** Batch ETA revisions, check-ins and conflict events per facility in 5-minute windows; a new outage invalidates affected quotes immediately; freshness checked synchronously on display/commit. Fixed: in-progress, holds, confirmed. Objective (lexicographic): maximise feasible jobs served → minimise priority-weighted lateness vs request → minimise priority-weighted waiting → minimise changes to already-told drivers. Replanning alone never creates a confirmed booking.
- **Result:** objective + baseline vs heuristic done (§5.4); planning is read-only by construction (test asserts no rows change). Five-minute batching is implemented (`test_eta_events_batch_into_one_five_minute_run`, restart-safe); the early/late/unloading [before-and-after replay](../evidence/scheduler/replay.md) records the outcome.

### D9 - Stale options, cancellations, duplicates, retries
- **Decision:** Stale quote → re-check, honest refusal + next option. Cancellation (APT1008) frees capacity only after its transaction commits. Semantic duplicates attach to the case (A15). Idempotency key per command: same key + same payload → return stored result; same key + changed payload → reject; a genuine later ETA is a new event. Worker restart resumes from durable jobs.
- **Result:** stale → `test_stale_option_refused_old_kept`; retry after commit with lost response → same appointment, `replayed: true`; same key + changed payload → 422; concurrent same-key → one appointment; duplicate warehouse callback → 409 no change. Cancellation release and duplicate chat messages are covered by the [SHP1008](../evidence/scenarios/SHP1008.json) and [THR001/THR009](../evidence/scenarios/THR001_THR009.json) scenarios.

- **Result (failure → fix):** a messaging-provider resend in a live chat (new transport id, same text) ran the model and tools again; `handle_message` now folds an identical driver message (≥ 12 chars, within 120 s) into the earlier turn and audits `DUPLICATE_RESEND`. Regression: [THR001_THR009 scenario](../evidence/scenarios/THR001_THR009.json).

### D10 - No feasible slot
- **Decision:** Explain the blocking reason, keep the existing commitment, create a durable case with owner, due time and next action, tell the driver who owns it and when they'll hear; at most two unanswered follow-ups per issue; failed delivery (OM004) re-routes to the next contact instead of counting as notified.
- **Seed evidence:** C04 reproduces SHP1015's facts. **Result:** SHP1015 replay + browser run: no window → case with owner, due time, rejected windows; existing booking kept; night contact FAILED → shift manager DELIVERED (`test_shp1015_escalates_with_owner_and_failed_night_contact`); warehouse bounce → `WAREHOUSE_UNREACHABLE` case + driver told. Follow-ups capped at 2 by a DB check.

### D11 - Refusing a preferred slot
- **Decision:** Plain reason without other drivers' details ("That 12:00 window was taken while you were deciding"; "Your load is 21 t; D1 accepts up to 20 t"), then the next feasible choice or coordinator review.
- **Result (service output):** STALE_OPTION and INCOMPATIBLE_DOCK texts in [docs/05 §5.5](05_booking_core.md). Chat refusal `NO_LONGER_FITS` when a new finish limit excludes the chosen option (`test_new_finish_limit_that_excludes_choice_is_refused`); live-model results are recorded in the [evaluation report](10_evaluation.md).

### D12 - Human approval or takeover
- **Decision:** Triggers → owner: displacement → shift manager; contradictory material data (A11, A17) → coordinator; unknown authority → coordinator; after-hours / start after RULE005 → shift manager; regulated or safety-sensitive, emergencies → ops lead; penalties, compensation, exceptional customer commitments → account owner. Record actor, reason, outcome. Human approval cannot make an overlap or an incompatible dock valid.
- **Result:** trigger/owner table in [docs/06 §6.4](06_conversation_and_operations.md); coordinator case with context, alternatives, notification status; take-over and message shown in the browser and in `test_coordinator_takeover_and_message_reach_driver_view`.

- **Addendum 2026-11-29: no-shows.** Slot start + the facility's own grace (JAI RULE002 30 min, GGN RULE006 20 min) with no gate-in → the worker flags the booking and opens a `NO_SHOW_SUSPECTED` case (coordinator, 15 min), and tells the driver the slot is still held. Nothing is released automatically; the coordinator confirms (NO_SHOW + dock released, one transaction) or resolves the case if the truck arrived. Grace periods that ran out before a fixture's build clock are logged `UNOBSERVED`, not inferred (snapshot check-ins end at 09:30). Regression: [SHP1018 scenario](../evidence/scenarios/SHP1018.json). *Refined 2026-11-29:* a truck that has declared a later ETA is late, not a no-show (already at risk); in live mode only runtime bookings are watched, because the snapshot's trucks have no arrival records after its story moment (absence is unobserved, not evidence).

### D13 - Proving no double booking
- **Decision:** One authoritative occupancy table (`dock_claims`: dock, tstzrange, claim kind legacy/hold/appointment, state) with a Postgres `EXCLUDE USING gist (dock_id WITH =, during WITH &&) WHERE (active)` constraint, plus the existing per-shipment uniqueness; all writes through one service transaction. Ten independent clients race one prevalidated slot; assert one winner, nine truthful losers, no overlaps, ≤ 1 current active appointment per shipment, originals preserved, one notification.
- **Seed evidence:** A22 shows the seed indexes accept six kinds of physical conflict. **Result:** EXCLUDE constraint + dock lock; ten-client race passed 5/5 with 12/12 assertions each; adjacent-window overlap, outage-vs-booking, approval-vs-expiry, replay, rollback and raw-DB races in the [integrity report](../evidence/integrity/integrity_report.md).

### Addendum 2026-11-29: live operation and hosting
- **Decision:** The product runs in real time (Asia/Kolkata). The 4 Aug 2026 seed is base data: rebuilt each day at the equivalent moment of the snapshot day and moved onto today; its later events (ETA updates, gate/dock progress, breakdowns, new requests, cancellations) are applied by the worker at their moved time through the same service paths as new data (`app/live.py`). Coordinators add drivers (with a sign-in email), vehicles, shipments, docks, slot hours and outages; everything added is provenance `RUNTIME`, uses the same feasibility check and booking transaction, and survives the daily reload. The frozen 4 Aug clock remains only for tests and evidence replays (clock mode `SCENARIO`).
- **Hosting:** Supabase (Postgres + Auth) and Vercel (static React + one FastAPI function) instead of the single container in the original plan (the brief specifies no hosting). Consequences: no always-on worker - due work runs on ordinary requests (≤ every 20 s per instance) and a daily Vercel cron reloads the base data; the function holds owner database credentials for the reload and the seed feed (which read `source.*`), while every request is served by the least-privilege `setuhaul_app` role. The seed stays private: loaded only into the private Supabase database, visible only to signed-in, linked accounts; `inputs/` is never uploaded (`.vercelignore`).
- **LLM replies:** every driver-facing reply, including button actions and no-slot hand-offs, is written by the model from tool results; a reply stating a time no tool returned is sent back once with the exact violation. Fixed text remains only for a real model outage (labelled DEGRADED) and the emergency safety message.
- **Residual risks:** the reply guard checks times, not the model's reasoning about them (observed: a correct 14:00 ETA described as "15 min after" a 12:00–12:45 slot); a reload resets runtime activity on seed trucks (their base story restarts), runtime-created data is kept.

## Addendum 2026-11-29: workbench UI from the Lovable design

- **Decision:** keep this backend as the single source of truth and port the Lovable project's visual design into `web/`.
  The Lovable app's own data layer was not used: it kept a copy of the snapshot in each browser, shipped driver OTP codes in
  the page, and wrote replies from templates - each conflicts with D2, D11 and the LLM-replies addendum.
- **Implementation:** Control Tower grid built from `ops.slots` + live claims/outages/proposals; the inspector calls
  `POST /api/coordinator/facilities/{fid}/slots/{slot}/check`, which runs `Snapshot.check` (the commit's function) and, if
  showable, issues a quote that books through the normal `select`. Exceptions = `ops.cases` (open + 3 days resolved) with the
  existing take-over / message / no-show / resolve commands. Scheduler = the test invariants run live
  (`GET …/integrity`, shared with `tests/conftest.py`) + the recorded race summary (`app/evidence_race.json`, synthetic) +
  `GET …/plan`. Phases = allow-listed docs, staff only.
- **Test:** `tests/test_tower.py` (slot check uses the rules; a pass books through select with invariants intact; facility
  scoping; staff-only cases/integrity/docs; path traversal 404). Browser: local 5/5, hosted 6/6.

## Addendum 2026-12-05: presentation cast on the hosted demo

- **Decision:** the hosted demo adds 13 synthetic drivers (each with a vehicle) and 14 trips to the snapshot's fifteen,
  so a presentation can show every situation the desk handles from a real phone sign-in: on time, late and at risk,
  reefer, heavy, at the gate, unloading, third-party approval pending, critical priority, not yet departed, two trips
  for one driver, booked for tomorrow and an uncertain delay (`app/demo_cast.py`). The trips are created through the
  same services as everything else (create shipment, options → select, declared ETA, gate check-ins). Bookings therefore
  obey the feasibility check, the claim constraint and the audit log, and Gurugram requests still wait for the warehouse.
- **Daily rebuild:** with `SETUHAUL_DEMO_CAST=1` (hosted only; off locally and in tests) every reload (00:05 IST cron,
  first request of a new day, the admin's *Reload base data*) deletes the cast's trips and the cast drivers' chats, reloads
  the base data and builds the trips again around the new 09:36 story clock. The drivers and vehicles are created once and
  kept. A session advisory lock serialises whole reloads, so two instances noticing the new day cannot build the cast
  twice. `scripts/demo_extras.py --hosted` runs the same reload on demand and registers the drivers' test phone numbers.
- **Data honesty:** the cast is labelled synthetic in the README. Its rows are provenance `RUNTIME` with order references
  `ORD-DX-*`, and verified gross weights are estimated (tare by vehicle type plus load), as the snapshot's own committable
  trips are marked `SYNTHETIC`. None of it is presented as academy data.
- **Test:** `tests/test_live.py::test_presentation_cast_is_rebuilt_for_today_on_each_reload`: 14 trips on today's date
  with confirmed, in-progress and warehouse-pending bookings; a visitor's chat is reset; a second reload replaces rather
  than duplicates; a reload that finds today loaded does nothing; invariants hold throughout.

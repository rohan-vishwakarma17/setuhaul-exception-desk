# 3 · Decision register (draft, Milestone 1)

Status key: **Proposed** = policy written, not yet implemented · **Evidence (M1)** = backed by a Milestone 1 query/trace · **Pending Mx** = proof will be produced by the named milestone. Every "actual result" below is either a link to generated evidence or explicitly *pending*; nothing is claimed ahead of a run.

Owners: **SetuHaul Ops** (head of operations), **Warehouse** (facility planner), **Product** (Rohan, builder). Business owners are proposed; the client has not confirmed any of them.

---

### D1 — What must be collected before showing useful options?
- **Decision:** Identify intent, trip, ETA (point or range) and what it means (arrival / delay / repair duration), earliest acceptable start and any hard latest finish (with meaning: gate-out, unload end, unload start). Retrieve everything the backend holds. Ask only when an unknown changes the answer; browsing may proceed with labelled uncertainty, commitment may not.
- **Owner:** Product (wording), SetuHaul Ops (which constraints are hard).
- **Rationale:** Brief p3 — asking for backend facts wastes time; trusting the driver over the backend makes wrong promises.
- **Alternative considered:** fixed form with all fields up front — rejected: fails on "around 2 hours", "anything after 7".
- **Seed evidence:** MSG001 (ETA + earliest given, latest unknown), MSG005 "late by one hour" (meaning unknown), MSG003 "leave before 1:30" (meaning unknown, A16).
- **Unknowns:** whether latest-finish is legal (driver hours) — never inferred (U05).
- **Driver-visible:** one question per turn; options carry "checked at HH:MM".
- **Test:** three chats with fields marked *asked / retrieved / still unknown*. **Result (M3, REPLAY through real tools):** SHP1006 asks only repair-vs-arrival (trip, dock type, unload, current booking retrieved via `get_trip_context`); THR010 asks only which trip; THR011 asks nothing and browses with zero booking mutations — `evidence/conversations/`. Live-model version pending a key. M1 design below.

| Field | SHP1006 (MSG001) | SHP1013 (MSG005) | SHP1012 (MSG003) |
|---|---|---|---|
| Trip | retrieved (thread) | retrieved | retrieved |
| Facility, dock type, weight, unload | retrieved | retrieved | retrieved |
| ETA | stated "around 11:20" → MEDIUM | **asked**: "is 1 hour a new 11:00 arrival or more delay?" | stated 11:10, repair done |
| Earliest start | stated "after 12" | unknown → default = release time | default = release time |
| Latest finish | **asked** | not needed until options exist | stated 13:30, **asked** meaning (gate-out vs start) |
| Book or browse | browse first | — | browse first |

### D2 — How does a conversation link to the right driver, shipment and appointment?
- **Decision:** Driver identity comes from authentication only. The server resolves eligible trips (driver's own, not CANCELLED/COMPLETED). One eligible trip → select directly. Several → the driver picks from *their own* list (order reference + destination; nothing about other drivers). A trip already gated in is shown as "in yard". Closed trips get a minimal status reply to their own driver only.
- **Owner:** Product.
- **Alternative:** match order numbers typed in chat — rejected: spoofable, typo-prone.
- **Seed evidence (M1):** [`trace_MSG016`](../evidence/audit/trace_MSG016.md) — DRV004 → SHP1004 (gated in 09:25) + SHP1020 → unresolved, ask. [`trace_MSG001`](../evidence/audit/trace_MSG001.md) — DRV006 → SHP1006 via thread binding despite SHP1021. THR012 → SHP1019 closed (C06).
- **Test:** THR010 trace message → candidates → chosen appointment; an unauthorised DRV001 request for SHP1004 → 403 with no row content; THR012 minimal status. **Result (M2, `tests/test_lifecycle.py::test_authorisation`, `test_closed_trip_status_only`):** DRV004 `/trips` → SHP1004 (in yard) + SHP1020; DRV001 → SHP1006 and → nonexistent SHP9999 both 403 `NOT_YOUR_TRIP` (no enumeration); no/forged token 401; GGN coordinator → JAI plan 403; DRV008/SHP1019 status-only, options 409 `TRIP_CLOSED`. Chat binding of THR010 → M3.

### D3 — How is a revised ETA set and how sure is it?
- **Decision:** Keep source (plan, driver, warehouse, ops, gate observation), event time, observation time, recording time, precision (point/range/delay/repair) and confidence. A repair duration is not an arrival → clarify. Gate-in = observed presence (beats any estimate). Plan is the fallback and is labelled. Inbound updates are source-aware: an older-source estimate never overrides a newer observation; an operations override expires after a configurable time unless re-confirmed.
- **Seed evidence (M1):** A02 (view mislabels 4 shipments as plan/HIGH), A03, A04, A05.
- **Applied to two messages:** MSG001 "Reaching around 11:20" → DRIVER_DECLARED point 11:20, MEDIUM, event 09:34. MSG005 "I am late by one hour" → DELAY_ONLY, ETA *unknown* (not 11:00) until the driver answers; ETA008 stored 11:00/LOW is shown to coordinators as "derived from plan + 60 min". MSG003 "Tyre repaired. I can reach 11:10" → arrival 11:10, HIGH (repair already done).
- **Test:** resolver + replay. **Result (M2):** `Snapshot.release()` uses gate-in + allowance before any estimate; range → late bound; DELAY_ONLY → UNRESOLVED; `UNRECORDED_FIELD` imported for A02 with confidence UNKNOWN (`ops.fixture_log`). ETA_CONFIDENCE LOW blocks commit (SHP1013 shows `NEEDS_ETA_CONFIDENCE` in the scheduler). Conversation-side parsing → M3.

### D4 — What makes a slot feasible for this shipment?
- **Decision:** One shared function `check_feasibility(shipment, dock, start, clock)` returning per-rule results: facility match; dock type/reefer; cargo weight ≤ dock limit (conclusive block if over) and gross weight verified-or-unverified; release time (ETA or gate-in + gate-to-dock allowance); start ≥ driver earliest; full service interval `[start, start+unload)` inside hours; start ≤ facility last-start rule (JAI only); end ≤ driver latest finish (by its meaning); no overlap with any active claim on the dock; no dock event overlap; protected in-progress work with conservative end. Reserve the full unloading interval; adjacent windows on one dock only if the whole interval is claimed atomically.
- **Seed evidence (M1):** pre-check table in `trace_MSG001` (normal case).
- **Result (M2):** `test_reproduces_msg001_audit_precheck` — the real function reproduces all 23 M1 pre-check verdicts. Normal, heavy and reefer per-rule traces: [`evidence/feasibility/traces.md`](../evidence/feasibility/traces.md) (SHP1006 D1 13:00 committable; SHP1016 D1 fails DOCK_TYPE + CARGO_WEIGHT, D6 12:30 showable but GROSS_WEIGHT unresolved; SHP1015 D5 fails DOCK_OUTAGE + SLOT_PUBLISHED, zero candidates → escalation).

### D5 — What does "available" mean while another driver is deciding?
- **Decision:** An option is a **quote**: `(shipment, dock, start, end, checked_at, input_version)`. Showing consumes zero capacity. Two readers can see the same quote; each is labelled "available when checked at HH:MM". Revalidated on selection and again at commit.
- **Required state:** quote id, checked_at, facility state version (monotonic per facility), rules applied.
- **Test:** two drivers read the same quote, one commits, the other's selection returns STALE with the next option. **Result (M2):** ten drivers read the same D2 14:00 quote; one CONFIRMED, nine 409 STALE_OPTION each with a next option, ×5 runs ([integrity report](../evidence/integrity/integrity_report.md)). Quotes stored in `ops.quotes` with `checked_at` and `facility_version`.

### D6 — When does an option become a hold, request, reservation or confirmed booking?
- **Decision (proposed):** QUOTED → (explicit driver selection) HELD (exclusive, expires 5 min [A]) → if facility authority = COMPANY_OPERATED: CONFIRMED in the same transaction that supersedes the old appointment; if THIRD_PARTY: AWAITING_WAREHOUSE (claim kept, ≤ 30 min) → APPROVED→CONFIRMED / REJECTED / EXPIRED; UNKNOWN authority → coordinator. The old booking stays CONFIRMED (flagged AT_RISK) until a valid replacement commits or an authorised release.
- **Open:** facility authority (problem definition §1.10).
- **Test:** state-transition table + rejection and expiry preserve the old appointment. **Result (M2):** table in [docs/05 §5.3](05_booking_core.md); `test_hold_expiry_preserves_old`, `test_warehouse_approval_reject_expiry_duplicate`, `test_stale_option_refused_old_kept` — old appointment current after reject, expiry, stale and rollback.

### D7 — How are simultaneous requests ordered when capacity runs short?
- **Decision (proposed):** Protected first: in-progress work, current exclusive holds, confirmed commitments. Among uncommitted feasible requests in a facility batch: effective priority (CRITICAL 4 … LOW 1, +1 level per 30 min waited, capped at 3/HIGH so ageing never outranks CRITICAL), then waiting time since the request, then earliest release, then shipment id. Displacement only as a coordinator-approved proposal with new agreement from affected parties. Batch policy ≠ two clients racing on one quote (that is decided by the database transaction, first valid commit wins).
- **Seed run required:** SHP1006, SHP1012, SHP1013, SHP1014 with SHP1009's D4 11:00 commitment visible. **Result (M2):** [comparison](../evidence/scheduler/comparison.md) — seed batch ties (all first windows at 13:00); what-if D3/D4 outage: FCFS 3 priority violations, weighted delay 2000 vs priority+ageing 0 violations, 1640, both 4/4 served. Ageing bound: NORMAL capped at 3. Counterexample and the SHP1012 unconfirmed-deadline caveat in [docs/05 §5.4](05_booking_core.md).

### D8 — When does the facility schedule recalculate, what is fixed, what is the objective?
- **Decision (proposed):** Batch ETA revisions, check-ins and conflict events per facility in 5-minute windows; a new outage invalidates affected quotes immediately; freshness checked synchronously on display/commit. Fixed: in-progress, holds, confirmed. Objective (lexicographic): maximise feasible jobs served → minimise priority-weighted lateness vs request → minimise priority-weighted waiting → minimise changes to already-told drivers. Replanning alone never creates a confirmed booking.
- **Result:** objective + baseline vs heuristic done (M2, §5.4); planning is read-only by construction (test asserts no rows change). Five-minute batching built in M3 (`test_eta_events_batch_into_one_five_minute_run`, restart-safe); the early/late/unloading before-after replay is pending M4.

### D9 — Stale options, cancellations, duplicates, retries
- **Decision:** Stale quote → re-check, honest refusal + next option. Cancellation (APT1008) frees capacity only after its transaction commits. Semantic duplicates attach to the case (A15). Idempotency key per command: same key + same payload → return stored result; same key + changed payload → reject; a genuine later ETA is a new event. Worker restart resumes from durable jobs.
- **Result (M2):** stale → `test_stale_option_refused_old_kept`; retry after commit with lost response → same appointment, `replayed: true`; same key + changed payload → 422; concurrent same-key → one appointment; duplicate warehouse callback → 409 no change. Cancellation release (APT1008) and duplicate messages in chat → M3/M4.

### D10 — No feasible slot
- **Decision:** Explain the blocking reason, keep the existing commitment, create a durable case with owner, due time and next action, tell the driver who owns it and when they'll hear; at most two unanswered follow-ups per issue; failed delivery (OM004) re-routes to the next contact instead of counting as notified.
- **Seed evidence (M1):** C04 reproduces SHP1015's facts. **Result (M3):** SHP1015 replay + browser run: no window → case with owner, due time, rejected windows; existing booking kept; night contact FAILED → shift manager DELIVERED (`test_shp1015_escalates_with_owner_and_failed_night_contact`); warehouse bounce → `WAREHOUSE_UNREACHABLE` case + driver told. Follow-ups capped at 2 by a DB check.

### D11 — Refusing a preferred slot
- **Decision:** Plain reason without other drivers' details ("That 12:00 window was taken while you were deciding"; "Your load is 21 t; D1 accepts up to 20 t"), then the next feasible choice or coordinator review.
- **Result (M2, service output):** STALE_OPTION and INCOMPATIBLE_DOCK texts in [docs/05 §5.5](05_booking_core.md). M3: chat refusal `NO_LONGER_FITS` when a new finish limit excludes the chosen option (`test_new_finish_limit_that_excludes_choice_is_refused`); live-model phrasing pending a key.

### D12 — Human approval or takeover
- **Decision:** Triggers → owner: displacement → shift manager; contradictory material data (A11, A17) → coordinator; unknown authority → coordinator; after-hours / start after RULE005 → shift manager; regulated or safety-sensitive, emergencies → ops lead; penalties, compensation, exceptional customer commitments → account owner. Record actor, reason, outcome. Human approval cannot make an overlap or an incompatible dock valid.
- **Result (M3):** trigger/owner table in [docs/06 §6.4](06_conversation_and_operations.md); coordinator case with context, alternatives, notification status; take-over and message shown in the browser and in `test_coordinator_takeover_and_message_reach_driver_view`.

### D13 — Proving no double booking
- **Decision:** One authoritative occupancy table (`dock_claims`: dock, tstzrange, claim kind legacy/hold/appointment, state) with a Postgres `EXCLUDE USING gist (dock_id WITH =, during WITH &&) WHERE (active)` constraint, plus the existing per-shipment uniqueness; all writes through one service transaction. Ten independent clients race one prevalidated slot; assert one winner, nine truthful losers, no overlaps, ≤ 1 current active appointment per shipment, originals preserved, one notification.
- **Seed evidence (M1):** A22 shows the seed indexes accept six kinds of physical conflict. **Result (M2):** EXCLUDE constraint + dock lock; ten-client race passed 5/5 with 12/12 assertions each; adjacent-window overlap, outage-vs-booking, approval-vs-expiry, replay, rollback and raw-DB races in the [integrity report](../evidence/integrity/integrity_report.md).

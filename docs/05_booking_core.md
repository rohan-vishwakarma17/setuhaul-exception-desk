# 5 · Booking core: import, feasibility, lifecycle, scheduling, integrity

Status: **built and tested locally** · Last full run: `make test` → 24 passed (3 consecutive clean runs) · Evidence regenerates with `make race`.

## 5.1 What exists

| Piece | File | What it does |
|---|---|---|
| Local Postgres 16 | `scripts/pg_local.sh` | Project cluster in `data/pg`, port 54329, no Docker |
| Migrations | `migrations/001,010,011,020` | `source` (seed evidence, generated DDL), `ops` (runtime), least-privilege `setuhaul_app` role |
| Import | `scripts/import_pg.py` | SQLite → `source`; parity: 18 tables content-equal, 30 FKs, vocabularies, timestamptz, 4 views result-equal, both partial indexes by predicate **and** behaviour; second run is a no-op |
| As-of fixtures | `app/fixture.py` | Builds `ops.*` from rows knowable at an injected clock; logs every derivation (`ops.fixture_log`); legacy conflicts quarantined/flagged, never deleted |
| Feasibility | `app/feasibility.py` | One function, 17 rules, per-rule PASS / FAIL / UNRESOLVED; used by options, selection, confirmation, warehouse approval and the scheduler |
| Lifecycle | `app/booking.py` | quote → hold → confirm / await warehouse → supersede; idempotency, outbox, audit, expiry by timestamp |
| Scheduler | `app/scheduler.py` | FCFS and priority-and-ageing on identical inputs; proposals only (planning runs in a rolled-back transaction) |
| API | `app/api.py`, `app/auth.py` | FastAPI; HS256 JWT → `ops.principals` (role + driver/facility scope) |

**Fixtures used (clock → why):** `msg001` 09:34 (MSG001 arrives) · `morning` 09:36 (after ETA006 and the MSG015 retry) · `batch0955` 09:55 (four delayed trucks; APT1014A pending) · `evening` 16:30 (SHP1015). At 09:36 the builder derives, for example, APT1018 = CONFIRMED (its NO_SHOW was written at 12:35), excludes APT1014A (booked 09:52), and quarantines APT1012A (derived CONFIRMED on the same D1 window as the older APT1007, audit A09).

## 5.2 Occupancy and the transaction (decision 13)

- `ops.claims` is the only occupancy table: legacy bookings, holds and new appointments all claim `[start, end)` on a dock. `EXCLUDE USING gist (dock_id WITH =, during WITH &&) WHERE (state = 'ACTIVE')`.
- A shipment can own one appointment claim **and** one hold claim at the same time (replacement in flight); both contend through the same constraint. `ux_ops_one_current_active_appointment` keeps one current active appointment per shipment; `active_implies_current` closes the seed's `is_current = 0` escape (A22).
- **Commit path (one transaction):** idempotency advisory lock → shipment row lock → dock row lock → sweep expired holds → reload snapshot and revalidate with the shared function → insert hold + claim → (company-operated) supersede old appointment, release its claim, insert the new appointment, convert the claim → outbox → audit → idempotency result → commit. Any exception rolls back all of it (fault-injection test).
- **Why two layers:** the dock lock gives truthful refusals ("taken while you were deciding" + next option) without relying on error codes; the EXCLUDE constraint holds even for a buggy or bypassing writer. Under 10 raw connections without the lock, Postgres rejects losers with either `ExclusionViolation` or `DeadlockDetected` - the service retries both idempotently.
- **Legacy representation:** seed bookings claim their promised slot window first (oldest first); where the unload runs past the slot the claim is extended to the full interval if free, otherwise kept at the slot and flagged `SPILL` (APT1002 into APT1004). In-progress trucks are fixed work with end = max(expected end, clock + 10 min).

## 5.3 State transitions (decision 6)

| From → To | Actor | Prerequisites (checked in the transaction) | Expiry | Driver sees | Old appointment |
|---|---|---|---|---|---|
| - → QUOTED | driver `/options` | own trip, open; feasibility showable | none (re-checked later) | "D2 13:00–13:45 - available when checked at 09:36" | unchanged |
| QUOTED → HELD | driver selects (`commit:false`, or commit with an UNRESOLVED rule) | revalidate under locks; claim inserts | 5 min (`hold_ttl_min`) | "Held … until 09:41. Before it can be confirmed we need: GROSS_WEIGHT" | unchanged |
| QUOTED/HELD → CONFIRMED | driver (company-operated facility) | committable (no FAIL, no UNRESOLVED) | - | "Confirmed: D2, 13:00–13:45 today. Your earlier booking APT1006 is released." | CANCELLED/`SUPERSEDED`, `superseded_by` set, claim released - same transaction |
| HELD → AWAITING_WAREHOUSE | driver (third-party facility) | committable | 30 min (`warehouse_window_min`) | "The warehouse must accept by 10:06; your current booking stays until then." | unchanged |
| AWAITING → CONFIRMED | warehouse principal of that facility | not expired; revalidated; committable (approval cannot override FAIL) | - | confirmation | superseded as above |
| AWAITING → REJECTED | warehouse principal | not expired | - | "could not accept … current booking is unchanged" | unchanged |
| HELD/AWAITING → EXPIRED | system (timestamp at read/commit, sweep on clock advance) | `expires_at ≤ clock` | - | "requested window expired; existing booking unchanged" | unchanged |
| HELD/AWAITING → STALE | coordinator outage | outage overlaps the hold | - | "D1 just became unavailable; please pick another window" | unchanged |
| QUOTED → refused | system | revalidation fails | - | STALE_OPTION / INCOMPATIBLE_DOCK / NOT_FEASIBLE + next option | unchanged |

Unknown authority → ASSIGNED_TO_COORDINATOR (hold kept; see [coordinator flow](06_conversation_and_operations.md)).

## 5.4 Scheduling policies (decisions 7 and 8)

**Objective, in order:** (1) serve as many requests as possible; (2) minimise priority-weighted delay, Σ w·(start − ready-or-earliest) in minutes with w = 8/4/2/1 for CRITICAL/HIGH/NORMAL/LOW; (3) minimise changes to bookings drivers were already told; then ties.

**Priority-and-ageing:** effective priority = base (4/3/2/1); below HIGH +1 per 30 min waited, capped at 3 so ageing never outranks CRITICAL (bounded starvation protection). Order: effective priority ↓, minutes waited ↓, ready time ↑, shipment id. Each job takes the earliest window that still leaves every later job at least one feasible window (lookahead); otherwise it is marked `UNAVOIDABLE_DROP_LATER`. **FCFS baseline:** request time, then shipment id; earliest feasible window.

**Results** (`evidence/scheduler/comparison.md`, fixture 09:55, SHP1006/1012/1013/1014 with SHP1009's D4 11:00 commitment protected):

| Workload | Policy | served | weighted delay | priority violations |
|---|---|---|---|---|
| Seed batch | FCFS | 4/4 | 1280 | 0 |
| Seed batch | priority+ageing | 4/4 | 1280 | 0 - **tie**: every standard dock's first usable window is 13:00, so only dock assignment differs |
| What-if: D3, D4 out 13:00–14:00 | FCFS | 4/4 | 2000 | 3 (CRITICAL SHP1014 and HIGH SHP1006 behind NORMAL trucks) |
| What-if | priority+ageing | 4/4 | 1640 | 0 |

**Regression found and fixed:** pure priority-greedy (no lookahead) dropped SHP1012 (latest 13:30) in the what-if - 3/4 served - while FCFS served 4/4. The lookahead restored 4/4.

**Counterexample / trade-off:** to protect SHP1012's 13:30 limit, HIGH SHP1006 yields its 13:00 window and waits until 14:00 (`YIELDED_TO_PROTECT_LATER_DEADLINE`). But SHP1012's 13:00 start is only feasible if "leave before 1:30" means *unloading starts by* 13:30; as a gate-out time it is infeasible under any window. The scheduler is protecting a deadline the driver hasn't confirmed - the right product move is to ask SHP1012's driver first (decision 1), which the conversation layer handles by clarifying the constraint. Also: ageing lifted NORMAL SHP1013 (waited 36 min) to effective 3, level with HIGH SHP1006 (waited 21 min); the wait tie-break put SHP1013 first.

CP-SAT is **not** introduced: on these workloads the transparent heuristic matches or beats the baseline and every result is explainable row by row. Revisit only if a future benchmark shows drops the lookahead cannot avoid.

The 5-minute facility batching worker and [before-and-after replay](../evidence/scheduler/replay.md) cover an early truck (SHP1003), a late truck (SHP1004) and a truck unloading (SHP1002).

## 5.5 Gate results (from the real HTTP entry point, 4 uvicorn workers)

| Gate | Test | Result |
|---|---|---|
| Confirm a valid derived case | `test_confirm_valid_derived_case_shp1006` | CONFIRMED D2 13:00–13:45; APT1006 superseded in the same transaction; one notification; audit row |
| Reject blocked ones | `test_stale_option_refused_old_kept`, `test_incompatible_capacity_refused_old_kept` | 409 STALE_OPTION (outage after quote) and 409 INCOMPATIBLE_DOCK (21 t on D1); APT1006 / APT1014A still current |
| Preserve old after failure | above + hold expiry, warehouse reject/expiry, fault-injected rollback | old appointment current in every case |
| Ten-client contention | `test_ten_client_race_repeated` (5 runs) | each run: 1 CONFIRMED, 9 × 409 STALE_OPTION with a next option, barrier 10/10, no overlaps, originals kept, 1 notification - `evidence/integrity/integrity_report.md` |

**Refusal messages actually produced (decision 11):**
- Stale: *"The 14:00 window on D2 was available when checked at 09:36, but it is no longer free. Your current booking is unchanged."* (+ next option D1 14:00–14:45)
- Incompatible: *"D1 takes vehicles up to 20,000 kg and your load alone is 21,000 kg, so it can't be used. Your current booking is unchanged."*

## 5.6 Booking-policy assumptions

| Item | Value | Label |
|---|---|---|
| Facility authority | JAI company-operated, GGN third-party | A: product decision 2026-11-28 |
| Commit requires verified gross vehicle weight | yes; unverified = UNRESOLVED (show + hold, not confirm) | A |
| Synthetic verified GVW | SHP1006 13.5 t, SHP1012 14 t, SHP1013 23.5 t, SHP1021 12 t, race contenders 15 t | **synthetic**, invented to make commits demonstrable |
| Exact dock type match | STANDARD loads don't use HEAVY/REEFER docks | A (configurable `exact_dock_type`) |
| Exit allowance after unload | 10 min (for gate-out deadlines) | A |
| Candidate starts | published slot starts only; service may run into the next slot if that interval is free (claimed atomically) | A |
| Changed preference | selecting a new window releases the driver's own earlier HELD hold, only after the new one validates | A |

## 5.7 What still separates this from real freight operations

Supabase Auth itself is not wired (no Docker for the local stack; the same HS256 verification path is used with a local dev issuer); no background worker yet (expiry is enforced by timestamp at read/commit and swept on clock advance); single database, single region; no rate limits yet; synthetic GVW stands in for a weighbridge or operator verification record; the published slot grid limits start times to the hour.

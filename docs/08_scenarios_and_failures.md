# 08 · Scenarios and observed failures (Milestone 4, in progress)

## 8.1 Replayable scenarios

`make scenarios` runs [`tests/test_scenarios.py`](../tests/test_scenarios.py): one test per mandated case, each
through a real entry point (the 4-worker HTTP server, or the conversation engine with real tools and database),
each writing what actually happened to `evidence/scenarios/<id>.json` before it asserts. The latest run is in
[`evidence/scenarios/index.md`](../evidence/scenarios/index.md).

| Case | Fixture (clock) | What the test proves |
|---|---|---|
| THR011 | morning 09:36 | Ask-only: options read, booking tables byte-identical before/after |
| THR010 | morning | Two candidate trips → one question → bind SHP1020, ETA 18:45; SHP1004 untouched |
| THR001/THR009 | morning | Seed retry kept as DUPLICATE (one request, board shows SHP1006 once); a live resend runs no model or tools |
| SHP1002 | batch0955 09:55 | In-dock overrun protected: D2 10:00 refused `IN_PROGRESS_PROTECTED` (09:55 + 10 min buffer) |
| SHP1003 | early0825 08:25 | Early at the gate: release = gate-in 08:20 + 15; nothing earlier than the booked 09:00; booking kept |
| SHP1004 | morning | Release from gate-in (09:40), not the stale 09:20 ETA; selection holds but never confirms an unverified weight |
| SHP1005 | morning | Broken dock D3: booking flagged at risk and kept; no D3 option inside 09:15–13:00 |
| SHP1008 | morning | Cancelled: status only, `TRIP_CLOSED`, no active claim |
| SHP1013 | morning | "Late by one hour": not recorded, one question; the clarified 11:00 recorded once; no booking change |
| SHP1014 | batch0955 | 21 t CRITICAL legacy request on a 20 t dock: kept and flagged, D1 never offered |
| SHP1015 + OM004 | evening 16:30 | Reefer, only reefer dock in maintenance: owned case, booking kept, night contact FAILED → shift manager DELIVERED |
| SHP1016 | morning | 31 t: only D6 offered |
| SHP1018 | morning → 12:25 → 12:30 | Not flagged inside the 30 min grace; flagged at 12:30 with dock still held; Gurugram coordinator 403; Jaipur coordinator confirms → NO_SHOW, dock released; second confirm 409 |
| SHP1019 | evening | Closed: minimal status, `TRIP_CLOSED` |

Chat steps use the deterministic **REPLAY** adapter: the model's words and tool choices are scripted, everything
else is real. They are never presented as live model runs; the live run is M3-AT1 (`evidence/live/smoke.json`).

## 8.2 Observed failure → fix → regression test

Each failure was observed in a real run (none injected). For 2–4, the fix was temporarily reverted and the named
test failed on exactly the listed checks, then passed again with the fix restored.

| # | Observed | Cause | Fix | Regression test |
|---|---|---|---|---|
| 1 | Live smoke: 2 of 3 driver turns came back as "assistant unavailable" | Free Gemma primary rate-limited (429); the reasoning fallback spent all 512 `max_tokens` on hidden reasoning (`finish_reason=length`) and returned no text | Separate reasoning budget (`OPENROUTER_REASONING_TOKENS`, reasoning excluded from the reply); EMPTY errors log served model, finish reason and reasoning size; stronger free fallback first | `test_openrouter.py::test_reasoning_budget_is_separate_and_empty_reply_is_explained`; live smoke PASS |
| 2 | Scenario probe: "late by one hour" with an unclear meaning was recorded as 60 min after the booked start (12:00), where the source's own coordinator read 11:00 and asked | `record_eta` only asked for breakdown/repair ambiguity | `minutes_meaning = UNKNOWN` → `needs_clarification: DELAY_BASIS`, nothing recorded | `test_scenarios.py::test_shp1013_uncertain_delay` (pre-fix: *unclear delay is not recorded*, *exactly one new ETA event* fail) |
| 3 | Scenario probe: a messaging-provider resend (same text, new transport id, as MSG015) would run the model and tools a second time | Live dedupe keyed only on the idempotency id; audit A15 says transport ids are not enough | Fold an identical driver message (≥ 12 chars, ≤ 120 s, wall clock) into the earlier turn; audit `DUPLICATE_RESEND` | `test_scenarios.py::test_thr001_thr009_duplicate` (pre-fix: three runtime checks fail) |
| 4 | Scenario probe: with the clock past SHP1018's slot + grace and no gate-in, its booking held D2 indefinitely and nobody was told | No no-show handling | Worker flags + `NO_SHOW_SUSPECTED` case; coordinator confirms (Rohan, 2026-11-29: human decides); facility-local grace; snapshot backlog logged `UNOBSERVED` | `test_scenarios.py::test_shp1018_no_show` (pre-fix: six checks fail) |

Earlier (M3): approval racing expiry could overwrite an in-flight EXPIRED hold
(`test_expiry_sweep_in_flight_cannot_be_overwritten_by_approval`).

## 8.3 Assumptions and residual risk

- **Resend window** 120 s and 12-character minimum are demo assumptions. A driver who deliberately repeats a long
  sentence within two minutes gets the earlier reply again (audited), not a new one.
- **No-shows in simulated time:** the demo has no gate simulator, so advancing the clock flags every confirmed truck
  whose grace passes. That is what the system knows; a coordinator still decides each one.
- **Live model quality** varies with which free model OpenRouter serves; the reply guard and template fallback are
  the safety net, and live runs are reported separately from replays.

## 8.4 Still to do in Milestone 4

The connected scripted demo (two drivers on the same capacity, the loser told what changed, ending in an owned
escalation), multi-turn evaluation metrics (the nine page-9 measures with numerators and denominators), browser
smoke tests, a 4–5-user interactive load run, the same-input scheduler benchmark with the early/late/unloading
replay, and failure drills (model timeout/quota, worker restart, database pause).

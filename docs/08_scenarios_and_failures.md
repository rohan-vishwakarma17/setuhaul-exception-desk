# 08 · Scenarios and observed failures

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
else is real. They are never presented as live model runs; live results are recorded separately in [the evaluation report](10_evaluation.md).

## 8.2 Observed failure → fix → regression test

Each failure was observed in a real run (none injected). For 2–4, the fix was temporarily reverted and the named
test failed on exactly the listed checks, then passed again with the fix restored.

| # | Observed | Cause | Fix | Regression test |
|---|---|---|---|---|
| 1 | Live smoke: 2 of 3 driver turns came back as "assistant unavailable" | Free Gemma primary rate-limited (429); the reasoning fallback spent all 512 `max_tokens` on hidden reasoning (`finish_reason=length`) and returned no text | Separate reasoning budget (`OPENROUTER_REASONING_TOKENS`, reasoning excluded from the reply); EMPTY errors log served model, finish reason and reasoning size; stronger free fallback first | `test_openrouter.py::test_reasoning_budget_is_separate_and_empty_reply_is_explained`; live smoke PASS |
| 2 | Scenario probe: "late by one hour" with an unclear meaning was recorded as 60 min after the booked start (12:00), where the source's own coordinator read 11:00 and asked | `record_eta` only asked for breakdown/repair ambiguity | `minutes_meaning = UNKNOWN` → `needs_clarification: DELAY_BASIS`, nothing recorded | `test_scenarios.py::test_shp1013_uncertain_delay` (pre-fix: *unclear delay is not recorded*, *exactly one new ETA event* fail) |
| 3 | Scenario probe: a messaging-provider resend (same text, new transport id, as MSG015) would run the model and tools a second time | Live dedupe keyed only on the idempotency id; audit A15 says transport ids are not enough | Fold an identical driver message (≥ 12 chars, ≤ 120 s, wall clock) into the earlier turn; audit `DUPLICATE_RESEND` | `test_scenarios.py::test_thr001_thr009_duplicate` (pre-fix: three runtime checks fail) |
| 4 | Scenario probe: with the clock past SHP1018's slot + grace and no gate-in, its booking held D2 indefinitely and nobody was told | No no-show handling | Worker flags + `NO_SHOW_SUSPECTED` case; coordinator confirms (product decision 2026-11-29: a human decides); facility-local grace; snapshot backlog logged `UNOBSERVED` | `test_scenarios.py::test_shp1018_no_show` (pre-fix: six checks fail) |

| 5 | Connected demo: the facility plan listed SHP1006 twice, each copy taking a tentative window | The chat opened a new request while the seed request EXC001 was still open; the scheduler planned per request, not per truck | One open request per truck in the chat; scheduler takes one job per truck (earliest request keeps its queue position) | `test_connected_demo.py` (pre-fix: `fcfs [... 'SHP1006', 'SHP1006']`) |

Concurrency regression: approval racing expiry could overwrite an in-flight EXPIRED hold
(`test_expiry_sweep_in_flight_cannot_be_overwritten_by_approval`).

## 8.3 Assumptions and residual risk

- **Resend window** 120 s and 12-character minimum are demo assumptions. A driver who deliberately repeats a long
  sentence within two minutes gets the earlier reply again (audited), not a new one.
- **No-shows in simulated time:** the demo has no gate simulator, so advancing the clock flags every confirmed truck
  whose grace passes. That is what the system knows; a coordinator still decides each one.
- **Live model quality** varies with which free model OpenRouter serves; the reply guard and template fallback are
  the safety net, and live runs are reported separately from replays.

## 8.4 Connected demo

`tests/test_connected_demo.py` → [`evidence/demo/connected_demo.md`](../evidence/demo/connected_demo.md): delay → clarification →
later options → comparison; the facility plan over several requests; SHP1012 and SHP1006 choose D1 13:00, SHP1006 is told
it was taken (STALE_OPTION, no other driver's details) and books D2; a gate-in batched into the 5-minute window with the
unloading truck kept fixed; maintenance on the only heavy dock → SHP1016 escalated to an owned case.

## 8.5 Scheduler replay and starvation bound

`tests/test_scheduler_replay.py` → [`evidence/scheduler/replay.md`](../evidence/scheduler/replay.md): the facility planned at 08:25 and
09:36 with an early (SHP1003), a late (SHP1004) and an unloading (SHP1002) truck; no booking created by planning; SHP1002's
protected end grows 09:18 → 09:46 with the overrun. Ageing: +1 per 30 min, cap 3 - LOW ties a fresh HIGH after 60 min, never
outranks CRITICAL.

## 8.6 Additional verification

Nine page-9 measures with numerators and denominators ([docs/10](10_evaluation.md)); browser smoke (local 5/5, hosted 6/6,
[`evidence/browser/`](../evidence/browser/)); 5-user interactive load run ([`evidence/load/`](../evidence/load/)); failure
drills - database pause, model timeout, usage cap, worker SIGKILL - 4/4 ([`evidence/drills/drills.md`](../evidence/drills/drills.md)).

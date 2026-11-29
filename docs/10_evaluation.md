# 10 · Evaluation

Every number below comes from a real execution; the file it comes from is linked. Live-model results use OpenRouter's
free tier (`google/gemma-4-31b-it:free` primary, NVIDIA Nemotron free fallbacks); replays use scripted model words with
real tools and database and are labelled REPLAY. Three kinds of time are kept apart: operational waiting (scenario
minutes), the simulated clock, and wall-clock latency.

## 10.1 The nine page-9 measures

Sample: 6 labelled driver conversations (`tests/scenarios.py::EVAL` - SHP1006 delay→booking, SHP1015 no-slot, THR010
two trips, THR011 ask-only, SHP1013 uncertain delay, an on-time message), one run each, live model, 29 Nov 2026.
Source: [`evidence/eval/metrics_live.md`](../evidence/eval/metrics_live.md) (`make eval-live`); deterministic control:
[`metrics_replay.md`](../evidence/eval/metrics_replay.md) (`make eval`).

| # | Measure | Result | Numerator / denominator, notes |
|---|---|---|---|
| 1 | Message → usable outcome | median ≈ 44 s wall clock, median 1.5 driver turns | 6/6 conversations reached options, a booking, a case, a refusal or a recorded ETA. Latency is the free model (1–4 calls per turn); the backend decides in milliseconds (race latencies 21–78 ms). |
| 2 | Share resolved without takeover | 5/5 | conversations not meant to escalate that reached their outcome without a coordinator case |
| 3 | Conflicting / duplicate allocations | 0 | eval 0 violations / 2 bookings; 10-client race 0 / 5 commits over 5 runs ([integrity report](../evidence/integrity/integrity_report.md)); load run 0 / 2; post-run SQL invariants every time |
| 4 | Options later found infeasible | 0/2 in eval | by design elsewhere: the connected demo (1/1, SHP1006 vs SHP1012) and the race (45/50) - each refused truthfully with the next feasible option |
| 5 | No-slot escalations handled correctly | 1/1 | case with owner and due time, booking kept, failed night contact re-routed (SHP1015) |
| 6 | Gate-in → dock-in wait after rescheduling | **unmeasured** | needs gate-in and dock-in events for trucks whose booking was replaced; the snapshot has dock-in only for SHP1002 (not rescheduled). The live system now records both (Manage → check-in steps), so this becomes measurable from `ops.checkins` with real use. |
| 7 | Warehouse slot utilisation | 1,050 / 4,410 dock-min = 23.8 % | Jaipur, active claims vs published non-outage minutes on the snapshot day at 09:36 (a state, not an outcome) |
| 8 | Priority-policy violations | FCFS 3, priority+ageing 0 (disruption replay); 0 / 0 on the seed batch | [scheduler comparison](../evidence/scheduler/comparison.md); weighted delay 2,000 → 1,640 min in the disruption case |
| 9 | Driver clarification turns | mean 0.67 per conversation | questions without options/booking/case: SHP1006 1, THR010 2 (which trip; then one follow-up), SHP1013 1, others 0 |

Agent behaviour (same run): expected outcome 6/6; unnecessary tool calls 1/26 (a `choose_trip` on an already-bound chat,
refused by the tool); model errors 0/13 turns; reply-guard interventions 1/13; select attempts per confirmed booking 2/2.
Authorisation denials are asserted deterministically (driver→other driver's trip, driver→staff APIs, Gurugram→Jaipur
cases, unlinked accounts) in `tests/test_lifecycle.py`, `test_auth.py`, `test_live.py`, `test_guardrails.py`.

**Not claimed:** coordinator minutes saved (no measured manual baseline); outcomes with real drivers (none yet); a rate of
LLM quality over a large sample (6 conversations is a smoke-level sample; the harness scales to any labelled set).

## 10.2 Failure drills - real processes, no mocks

[`evidence/drills/drills.md`](../evidence/drills/drills.md) (`make drills`), all 4 pass:

| Drill | What was broken | What drivers/the database saw |
|---|---|---|
| Database pause | Postgres stopped under a running 2-worker API | Every request: immediate `503 DB_UNAVAILABLE` ("nothing was changed"). Recovered 1.1 s after restart; the same booking command retried with its idempotency key → confirmed once; a second retry → `replayed`, same appointment; 0 invariant violations. |
| Model timeout | OpenRouter timeout forced to 1 ms | Honest "assistant unavailable" reply, trip saved, buttons offered; *Show options* still returned real option cards. |
| Model usage cap / quota | per-conversation model cap 0 | DEGRADED reply (`CAP_REACHED`), no model call made. |
| Worker crash | API + worker killed with SIGKILL with a batch queued; window passed while down | On restart the overdue batch ran with exactly one effect (2 attempts from 2 racing workers, 1 batch run). |

## 10.3 Interactive load - 5 drivers at once

[`evidence/load/load_run.md`](../evidence/load/load_run.md) (`make load`): 5 concurrent full chat journeys (message → show
options → choose) through a 4-worker API with the live model. 0 HTTP 5xx, 0 client errors, 15/15 assistant turns LIVE;
2 confirmed, 3 truthfully refused because others took the same window first (each offered the next window); 0 double
bookings. Median latency: open chat 11 ms, message 23 s, show options 18 s, choose 5.5 s (model-bound).

## 10.4 Browser smoke - real Chromium

[`evidence/browser/`](../evidence/browser/) (`make browser`, `make browser-hosted`): local 5/5 (coordinator board, Manage,
driver chat, options, coordinator chat inbox); hosted 6/6 with **real logins** - driver by Supabase phone OTP (test
number), live-model Hinglish reply, coordinator by Supabase email, the driver's chat in *Driver chats*, Manage, and a
driver session refused on the coordinator portal. Screenshots: [`evidence/browser/screens/`](../evidence/browser/screens/).

## 10.5 Failure → fix → regression (observed, none injected)

Fourteen in total - five in [docs/08 §8.2](08_scenarios_and_failures.md) plus: two questions per reply (live) → one-question
guard; a stated arrival not recorded (live, SHP1013) → prompt rule, now 6/6; needless "late against what?" question with a
single basis (live, THR010) → ask only with two bases; second chat for a trip → 500 on the hosted driver page → continue the
existing chat; restored runtime claims colliding with rebuilt seed ids on the hosted reload → fresh ids; a truck that had declared
a later ETA flagged as a suspected no-show (hosted board) → declared-late trucks and unobserved seed trucks excluded.
Plus two from a privacy/data-flow audit: the driver's chat view exposed internal case data (coordinator next action,
escalation contacts, owner ids, guard verdicts) → allow-list projection; a driver's chat ETA and time limits never reached
the board, Manage or the scheduler's request → propagated. Each has a test that fails on the pre-fix code. Also found on the hosted site: the coordinator board took 6–9 s because the
function ran in Mumbai and the database in Tokyo; moving the function next to the database brought it to 0.3 s.

## 10.6 Additional live browser test — 29 November 2026

[Captured response and tool evidence](../evidence/browser/live_llm_20261129.json): a fresh conversation for DRV013 /
SHP1013 on the hosted site. Three new messages reported a traffic delay in Hinglish, changed the arrival and gate-out
constraints in English, then requested a coordinator without booking. All three assistant turns were logged as `LIVE`,
with ten model calls and seven tool calls. Observed reply waits were 48.2 s, 19.1 s and 13.1 s.

The first reply returned three windows after 14:00; the changed constraints returned two windows at 15:00–16:00.
The final turn called `hand_off` and created case CASE-AC4165 (`DRIVER_REQUESTED_HUMAN`). No `select_option` call was made.
The read-only coordinator view confirmed the turn modes, tools and case.

Observed limitations: replies stayed in Hinglish after the driver switched to English, and the model asked which window
to book despite the instruction to avoid booking yet. It did not execute a booking. This is a single additional
interaction, separate from the six labelled evaluation conversations above; it is not a new aggregate success rate.

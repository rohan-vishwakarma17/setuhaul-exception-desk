# Submission index: SetuHaul driver exception desk

Live: [driver app](https://setuhaul-exception-desk.vercel.app/driver) (phone + code) ·
[coordinator portal](https://setuhaul-exception-desk.vercel.app) (e-mail). Demo logins are in the [README](README.md).
The academy's snapshot is used with permission.

Everything below was produced by running the system. Status words: **done** (verified by a real execution),
**partial** (small sample or limited scope), **not measured**. The final pass against the brief's page 9 (measures,
rubric and boundaries) is [docs/13](docs/13_rubric_map.md).

## What you hand in (brief p5)

| # | Hand-in | Where | Status |
|---|---|---|---|
| 1 | Problem Definition Sheet and data audit: facts, estimates, assumptions and unknowns kept apart; every data issue with the query that proves it | [docs/01](docs/01_problem_definition.md), [docs/02](docs/02_manual_process.md) (manual process), [audit results](evidence/audit/audit_results.md), `make m1` | done |
| 2 | Decision register: answer, reason and evidence for all 13 decisions | [docs/03](docs/03_decision_register.md) | done |
| 3 | Working prototype: the conversation layer, the tools it calls, the state it keeps; library versions named in the README | [README: stack and versions](README.md#stack-and-library-versions), [architecture](docs/architecture.md), `make dev`, live demo | done |
| 4 | Scenario run, ending in an escalation | [connected demo](evidence/demo/connected_demo.md) (table below), [14 scenarios](evidence/scenarios/index.md), [live transcripts](evidence/eval/metrics_live.md) | done |
| 5 | Integrity proof: competing requests for one slot, no double booking | `make race` → [integrity report](evidence/integrity/integrity_report.md): 5 runs × 10 clients, 12/12 checks each; also live under Scheduler → Booking integrity | done |
| 6 | Client readout for the head of operations and a warehouse planner | [docs/11](docs/11_client_readout.md) | done |
| + | Optional scheduling tool: explicit objective, comparison with a simple dispatch rule on the competing-trucks snapshot | [docs/05](docs/05_booking_core.md), [comparison](evidence/scheduler/comparison.md), [before/after replay](evidence/scheduler/replay.md); the chat agent calls it as a controlled tool ([architecture §7.1](docs/architecture.md)) | done |

### The scenario run must show (brief p5)

| Required | Where in the [connected demo](evidence/demo/connected_demo.md) |
|---|---|
| 1. A driver reports a delay and answers clarification questions | §1, SHP1006 transcript |
| 2. The driver asks for later options and compares them | §1 |
| 3. Several requests run against the same facility schedule | §2 |
| 4. At least two requests compete for the same capacity | §3 |
| 5. The driver sees what happens when an option changes or disappears | §3, the losing driver's refusal with the next option |
| 6. At least one case ends in escalation because no safe automatic outcome exists | §5, SHP1016 |
| 7. Optional: the scheduling tool proposes a new sequence after an ETA update or a gate check-in | §4, and the [replay](evidence/scheduler/replay.md) with an early truck, a late truck and one in progress |

## How the work flowed (brief p4)

| Step | Output | Status |
|---|---|---|
| Frame | Problem Definition Sheet and data audit ([docs/01](docs/01_problem_definition.md)) | done |
| Design | Decision register and architecture sketch ([docs/03](docs/03_decision_register.md), [docs/04](docs/04_architecture_sketch.md), [architecture](docs/architecture.md)) | done |
| Build | Service, tools and slot state ([docs/05](docs/05_booking_core.md), [docs/06](docs/06_conversation_and_operations.md)) | done |
| Optional extension | Facility scheduling tool between Build and Break | done |
| Break | Concurrency and failure tests on our own system: race, drills, load run, browser runs, 10 observed failure → fix → regression examples ([docs/08](docs/08_scenarios_and_failures.md), [docs/10](docs/10_evaluation.md)) | done |
| Defend | Scenario run and client readout | done |

## The ladder of situations (brief p7)

| Level | Situation | Seed ids | Evidence |
|---|---|---|---|
| 1 | A driver only asks about options | THR011, SHP1017 | [THR011 scenario](evidence/scenarios/index.md): zero booking changes |
| 2 | The message misses key facts | THR003/SHP1013, THR010/DRV004 | SHP1013 and THR010 scenarios (one question, before any tool that commits) |
| 3 | Rules and compatibility narrow the choices | SHP1010, SHP1015, SHP1016, RULE005 | `tests/test_ladder.py` (reefer-only docks, no start after 21:00), SHP1015 and SHP1016 scenarios |
| 4 | Several delayed trucks chase nearby slots | SHP1006, SHP1012, SHP1013, SHP1014, SHP1009 | [scheduler comparison](evidence/scheduler/comparison.md), connected demo §2–3 |
| 5 | The world changes mid-conversation | SHP1005, APT1008, THR001/THR009, SHP1002 | SHP1005 (breakdown), SHP1008 (cancellation), THR001/THR009 (duplicate), SHP1002 (overrun) scenarios |
| 6 | No feasible slot exists | SHP1015/THR005, OM004 | SHP1015 scenario: owned case, failed night contact re-routed |
| + | An early truck, a late truck and work in progress share one facility | SHP1002, SHP1003, SHP1004, SHP1006 | [before/after replay](evidence/scheduler/replay.md), `tests/test_scheduler_replay.py` |

## Measured results (sample sizes in [docs/10](docs/10_evaluation.md))

0 double bookings (race 5 × 10, 5 concurrent chats, every test, live check); live assistant 6/6 labelled conversations
correct with 0 model errors; priority violations 3 → 0 against first-come-first-served in the disruption replay; failure
drills 4/4; 121 automated tests, green in CI from a clean checkout.

## Open, stated plainly

- **Not measured:** gate-in → dock-in waiting after rescheduling (the snapshot has no dock-in for rebooked trucks; the
  live system now records both events).
- **Not measured:** coordinator minutes saved (no manual baseline).
- **Partial:** model quality rests on 6 labelled conversations on a free model; replies take about 20–60 s.
- **Partial:** personal-data masking covers Indian scripts (known names; "my name is" phrases in 11 languages), tested on
  8 regional examples with no false positives on 8 ordinary messages. Unknown names without such a phrase are not caught.
- **Partial:** phone sign-in uses test numbers; real SMS needs a paid provider.
- **Design note:** hosting is Vercel + Supabase, so there is no always-on worker; due work runs on requests and a nightly
  job ([docs/03](docs/03_decision_register.md)).

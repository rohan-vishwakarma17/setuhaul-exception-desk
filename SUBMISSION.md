# Submission index — SetuHaul driver exception desk

Live: **driver app** https://setuhaul-exception-desk.vercel.app/driver (phone + code) · **coordinator portal**
https://setuhaul-exception-desk.vercel.app (email). Demo accounts are shared privately (they expose academy dummy data);
reviewers get a **read-only** login that can open every page and facility but cannot change anything.
**Final pass against the page-9 rubric, measures and boundaries: [docs/13](docs/13_rubric_map.md).**
Everything below was produced by running the system; ✅ = verified by a real execution, ⚠️ = partial, ❌ = not done.

## The deliverables (brief §6)

| # | Deliverable | Where | Status |
|---|---|---|---|
| 1 | Problem Definition Sheet and query-backed data audit, manual process, what the snapshot cannot tell us | [docs/01](docs/01_problem_definition.md), [docs/02](docs/02_manual_process.md), [audit results](evidence/audit/audit_results.md), `make m1` | ✅ |
| 2 | Decision register — all 13 decisions with evidence, implementation and test result (+ addenda: no-shows, live operation, hosting) | [docs/03](docs/03_decision_register.md) | ✅ |
| 3 | Working prototype — pinned dependencies, env template, migrations, seed command, role setup, one-command startup | `make dev`; [requirements.lock](requirements.lock), [.env.example](.env.example), [migrations/](migrations/), [docs/07](docs/07_hosted_auth_setup.md), `make deploy` | ✅ (needs the private `inputs/`) |
| 4 | Scripted scenario run with redacted transcripts from the actual system | [connected demo](evidence/demo/connected_demo.md), [14 scenarios](evidence/scenarios/index.md), [live smoke](evidence/live/smoke.json), [live eval transcripts](evidence/eval/metrics_live.md) | ✅ |
| 5 | Integrity proof — runnable race, database assertions, latest output | `make race` → [integrity report](evidence/integrity/integrity_report.md) (5 runs × 10 clients, 12/12 checks each) | ✅ |
| 6 | One-page client readout | [docs/11](docs/11_client_readout.md) | ✅ |
| 7 | Scheduling extension — objective, baseline comparison, protected work, replay | [docs/05](docs/05_booking_core.md), [comparison](evidence/scheduler/comparison.md), [before/after replay](evidence/scheduler/replay.md) | ✅ |

## Milestone gates (brief §5)

| Gate | Evidence | Status |
|---|---|---|
| M1 Frame | three anomalies + queries, THR001 reconstruction, ledger ([docs/01](docs/01_problem_definition.md), [docs/02](docs/02_manual_process.md)) | ✅ |
| M2 Bookings correct | valid case confirmed, blocked refused, old kept on failure, 10-client race (`make test`, `make race`) | ✅ |
| M3 One journey | SHP1006 live (hosted, phone login), SHP1015 escalation, coordinator action visible to the driver | ✅ |
| M4 Break and evaluate | scenarios 14/14, connected demo, metrics ([docs/10](docs/10_evaluation.md)), drills 4/4, load run, browser smoke local 5/5 + hosted 6/6, 10 failure→fix→regression examples | ✅ |
| M5 Package | one-command startup, pinned deps, migrations, deploy guide, README, diagrams ([architecture](docs/architecture.md)), screenshots, readout, this index | ✅ |
| M5 CI | [.github/workflows/ci.yml](.github/workflows/ci.yml) on a private GitHub repository — UI build + Python checks, then the full database suite, race and scenarios on a fresh Ubuntu runner (inputs from an encrypted secret) | ✅ green on run `46278308991`: build, then 111 tests + race 13 + scenarios 14/14 on a fresh Ubuntu 24.04 runner |
| M5 clean checkout | reproduced from a fresh clone on macOS and on the CI runner (see [docs/12](docs/12_reproduction.md)) | ✅ |

## Measured results (sample sizes in [docs/10](docs/10_evaluation.md))

0 double bookings (race 5×10, load 5 concurrent, every test); live assistant 6/6 labelled conversations correct, 0 model
errors; priority violations 3 → 0 vs FCFS in the disruption replay; drills 4/4.

## Unverified or open — stated plainly

- ❌ Gate-in → dock-in wait after rescheduling: unmeasured (no dock-in events for rebooked trucks in the snapshot).
- ❌ Coordinator minutes saved: no measured manual baseline.
- ⚠️ LLM quality: 6-conversation sample on a free model; replies ~20–60 s; occasional extra tool call.
- ⚠️ PII masking covers Indian scripts (known names by consonant skeleton; "my name is" cues in 11 languages), tested on
  8 regional examples with 0 false positives on 8 ordinary messages; unknown names without a cue are still not caught.
- ⚠️ Phone login uses Supabase test numbers; real SMS needs a paid provider.
- ℹ️ Academy data stays private (inputs git-ignored, hosted data behind sign-in, private repository). The PDF expects
  the snapshot to be used; making the project public would first need the academy's permission or a synthetic seed. The
  screenshots in `docs/screenshots/` show the snapshot.
- ℹ️ Hosting on Vercel + Supabase (not a requirement of the PDF; differs from the build prompt's single container): there
  is no always-on worker (recorded in docs/03).

# 13 · Final pass — the page-9 rubric, measures and boundaries mapped to evidence

The authority is the official project brief (PDF, `inputs/…Project_Brief.pdf`). Page 9, "How your work is judged", has two
parts: measures ("what your system does") and a rubric ("how well you reasoned"), plus the boundaries. This page maps each
of them to evidence and marks every unverified item (§13.1–13.3). §13.4 covers extra release checks from the Claude Code build
prompt, which go beyond the PDF.
Status keys: ✅ verified by a real execution · ⚠️ partial or small sample · ❌ unmeasured / not done. Every link points at
the generated evidence or the code and test that produce it.

## 13.1 Rubric — "how well you reasoned"

| Dimension | What strong work looks like (brief) | Evidence | Status |
|---|---|---|---|
| **Framing and data audit** | Separates facts, estimates and assumptions; finds data issues and proves each; says what the snapshot cannot tell | Problem Definition Sheet [docs/01](01_problem_definition.md) (§1.5 audit, §1.8 what the snapshot cannot tell us, §1.12 source-versus-assumption ledger); runnable audit `make m1` → [audit results](../evidence/audit/audit_results.md) (each issue with SQL, result, row ids, impact); manual process + THR001 reconstruction [docs/02](02_manual_process.md), labelled a reconstruction | ✅ |
| **Conversation design** | Asks only for missing facts; keeps context across turns; states status without overpromising | Scenario transcripts [evidence/conversations/](../evidence/conversations/) (SHP1006 multi-turn incl. "the second one works, but I must leave by 9", THR010 ambiguity, THR011 ask-only); live evaluation [metrics_live.md](../evidence/eval/metrics_live.md): 6/6 expected outcomes, 0.67 clarifying questions per conversation; one-question and time-from-tools reply guard (`app/conversation.py`, `tests/test_guardrails.py`); "available when checked / awaiting warehouse / confirmed / assigned to a coordinator" kept distinct in the driver UI | ✅ (⚠️ live sample is 6 conversations on a free model) |
| **Capacity integrity** | Code, not a prompt, decides feasibility and commitment; competing requests cannot double-book; explicit state model | One feasibility function (`app/feasibility.py`) for options, scheduler, Control Tower check and commit; exclusion constraint + dock lock ([docs/05](05_booking_core.md)); [integrity report](../evidence/integrity/integrity_report.md): 10 clients × 5 runs, 12/12 assertions each; drills for same-shipment, adjacent overlap, outage race, approval-vs-expiry, replay, rollback (`tests/test_concurrency.py`); booking state diagram [architecture.md](architecture.md); the same invariants run live on the hosted database (Scheduler → Booking integrity, `GET …/integrity`) | ✅ |
| **Failure and escalation** | Handles no-slot cases, stale options and duplicates; hands a human a complete record | No-slot SHP1015 + OM004 failed contact → owned case with due time and re-routed contact ([scenario](../evidence/scenarios/SHP1015.json)); stale option → truthful refusal + next option (race losers; connected demo); duplicates THR001/THR009 and message resend ([scenario](../evidence/scenarios/THR001_THR009.json), `test_retry_of_same_message_does_not_rerun_tools`, the THR009 resend regression in `tests/test_scenarios.py`); hand-off record = case detail with ETA provenance, driver limits, rejected windows, bookings, transcript and audit (Exceptions page, `GET /api/coordinator/cases/{id}`); failure drills 4/4 [drills.md](../evidence/drills/drills.md); 10 observed failure → fix → regression examples [docs/08 §8.2](08_scenarios_and_failures.md) | ✅ |
| **Decision defence** | States trade-offs openly; backs each claim with evidence; readout works for a non-technical operations lead | All 13 decisions with evidence, implementation and test, plus dated addenda [docs/03](03_decision_register.md); one-page readout [docs/11](11_client_readout.md) (policy, results, human control, limits, decisions needed); unmeasured items stated in docs/10 and below | ✅ |

## 13.2 Measures — "what your system does" (detail and denominators in [docs/10 §10.1](10_evaluation.md))

| Measure | How the brief says to evidence it | Our result | Status |
|---|---|---|---|
| Time from first message to usable outcome | turns and elapsed time per scenario | median ≈ 44 s wall clock, 1.5 driver turns (6 live conversations) | ✅ ⚠️ small sample |
| Share resolved without manual takeover | count over the scenario set | 5/5 conversations not meant to escalate | ✅ ⚠️ small sample |
| Conflicting or duplicate allocations | result of the integrity test | 0 (race 5×10, load run, every test's post-run SQL, live hosted check) | ✅ |
| Options later found infeasible | re-check each shown option at confirmation | 0/2 in eval; every selection re-checks; deliberate cases refused truthfully | ✅ |
| No-slot escalations handled correctly | completeness of each hand-off record | 1/1 (SHP1015) | ✅ ⚠️ one case |
| Average driver waiting after rescheduling | gate-in to dock-in in the scenario run | not observable in the snapshot (no dock-in for rebooked trucks); the live system now records both events | ❌ unmeasured |
| Warehouse slot utilisation | slots used against slots open in the window | 23.8 % of published non-outage dock-minutes, Jaipur at 09:36 (a state, not an outcome) | ✅ |
| Priority-policy violations | check each decision against the stated policy | FCFS 3 → priority+ageing 0 in the disruption replay | ✅ |
| Driver clarification turns | questions asked per resolved case | mean 0.67 per conversation | ✅ ⚠️ small sample |

Not claimed: coordinator minutes saved (no measured manual baseline); outcomes with real drivers.

## 13.3 Boundaries

| Boundary (page 9) | Where it is enforced | Status |
|---|---|---|
| **The agent never decides alone** whether two drivers can be promised the same capacity | claims under a dock lock + `EXCLUDE USING gist`; the model has no booking tool that bypasses `select_option` | ✅ race + `test_database_rejects_overlap_even_without_service` |
| … whether a vehicle fits a dock | `Snapshot.check` rules DOCK_TYPE / CARGO_WEIGHT / GROSS_WEIGHT; unverified gross weight → UNRESOLVED, never committable | ✅ SHP1014 / SHP1016 scenarios |
| … how scarce capacity is ranked when rules conflict | deterministic priority + bounded ageing in `app/scheduler.py`; proposals only | ✅ scheduler comparison + replay |
| … whether a booking committed in the system of record | driver-facing commitments must come from committed tool output; reply guard rejects times not in tool results | ✅ `tests/test_guardrails.py` |
| **A person approves or takes over:** driver safety, penalties/compensation/customer commitments, no feasible slot, contradictory data / regulated loads / emergencies | case triggers with owner + due time (`app/cases.py`); emergency → fixed safety text + case; displacing a confirmed truck is never automatic; no-show needs a coordinator's confirmation | ✅ SHP1015, SHP1018 scenarios, `test_worker_cases.py` |
| **Out of scope:** national network optimisation, carrier selection/rates, autonomous safety decisions, customs/hazmat/legal, commercial penalty approval | not built; the assistant hands these to a person | ✅ by construction |

## 13.4 Additional release checks (from the build prompt, beyond the PDF)

| Item | Evidence | Status |
|---|---|---|
| Clean database migration/import | `make test` rebuilds and imports with parity checks every run; clean checkout [docs/12](12_reproduction.md) | ✅ |
| Role isolation | `tests/test_auth.py`, `test_lifecycle.py`, `test_guardrails.py`, `test_tower.py` (facility scope, driver allow-list, reviewer read-only) | ✅ |
| Privacy-redacted logs / model input | masking layers incl. Indian scripts (`app/pii.py`); `test_pii_never_reaches_the_model`, `test_regional_masking`, `test_indian_script_names_are_masked` (8 regional cases), `test_ordinary_regional_messages_are_not_altered` (8 messages, 0 false positives) | ✅ (residual risk listed in `app/pii.py`) |
| Browser journey | smoke local 5/5, hosted 6/6 with real phone/e-mail logins | ✅ |
| Model timeout / quota handling | drills: model timeout, usage cap → honest degraded state, buttons keep working | ✅ |
| Concurrency, worker restart | race + drills (worker SIGKILL: no lost or doubled batch) | ✅ |
| Scoped demo reset | `POST /api/demo/reset` — demo admin only and disabled unless `SETUHAUL_ENABLE_DEMO_RESET=1`; it rebuilds the whole scenario fixture, not one reviewer's slice. Reviewers never need it: they are read-only (next row), so nobody's visit changes another reviewer's cases | ⚠️ not per-reviewer |
| Reviewer can explore without altering others' cases | read-only REVIEWER role: every staff page, both facilities; one central rule refuses every non-GET; contact details masked; `test_reviewer_reads_everything_and_changes_nothing` (11 write attempts → 403, table counts unchanged); hosted reviewer login created with `scripts/reviewer_account.py` (credentials private) | ✅ |
| CI | [.github/workflows/ci.yml](../.github/workflows/ci.yml) on a private GitHub repository: UI build + Python checks, and the full database suite + race + scenarios from a fresh Ubuntu runner (inputs supplied as an encrypted secret) | ✅ run `46278308991` green (111 + 13 + 14/14) |
| Data kept private | build-prompt rule: publish academy material only with permission or a synthetic seed. Academy inputs are git-ignored, the hosted data is behind sign-in and the repository is private, so nothing is published | ✅ (applies only if the project is made public) |

## 13.5 Deviations from the project brief

None. The PDF gives the SQLite snapshot and asks for the six hand-ins plus the optional scheduling tool. It names no host,
container, model provider or demo-data policy.

Implementation choices that differ from the Claude Code build prompt (not from the PDF), recorded in docs/03:

1. Vercel + Supabase hosting instead of one container. There is no always-on worker; due work runs on ordinary requests and
   a daily job.
2. OpenRouter free models instead of a free-tier Gemini model: the same narrow gateway, zero-spend guard and model ID set
   in the environment.
3. The demo runs on the academy snapshot behind sign-in, which the PDF expects. Before any public release, the build prompt
   asks for the academy's permission or a synthetic seed.

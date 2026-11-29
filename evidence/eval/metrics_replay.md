# Evaluation — REPLAY

Run 2026-11-29T14:03:29+00:00 · sample 6 conversations (tests/scenarios.py EVAL) · single evaluation run; scenario fixtures 4 Aug 2026 (morning 09:36, evening 16:30) · scripted model words (REPLAY), real tools and database

| # | Measure | Result | Definition / note |
|---|---|---|---|
| 1 | Message → usable outcome | median 12 ms, max 19 ms; median 1.5 driver turn(s); reached 6/6 = 1.0 | wall-clock ms from the driver's first message to the first assistant turn carrying options, a confirmation, a case, a truthful refusal or a recorded ETA (an acknowledgement for the on-time case). replay = backend latency only (no model); live = includes free-model latency |
| 2 | Resolved without takeover | 5/5 = 1.0 | conversations reaching the expected outcome without a coordinator case, among those not expected to escalate |
| 3 | Conflicting / duplicate allocations | eval 0/2 = 0.0; 10-client race 0/5 = 0.0 over 5 runs | post-run invariant violations (overlapping active claims, >1 current booking per shipment, orphan claims, confirmed booking without claim) per committed booking |
| 4 | Options later found infeasible | 0/2 = 0.0 | selections of a shown option refused at commit (stale / no longer fits) per selection; the connected demo deliberately produces one (SHP1006 vs SHP1012); race: 45 of 50 by design |
| 5 | No-slot escalations handled correctly | 1/1 = 1.0 | conversations with no feasible window that ended in a case with owner and due time and the existing booking kept |
| 6 | Gate-in → dock-in wait after rescheduling | **UNMEASURED** | gate_in_ts and dock_in_ts for trucks whose booking was replaced; the snapshot has dock-in only for SHP1002 (not rescheduled). Measurable on the hosted system from ops.checkins once the gate records dock-in for rebooked trucks. |
| 7 | Warehouse slot utilisation | 1050/4410 = 0.238 | active claimed dock-minutes / published dock-minutes without an outage, Jaipur, snapshot day (morning fixture state); state at 09:36, not an outcome; legacy claims extended to full unload intervals |
| 8 | Priority-policy violations | FCFS 0, priority+ageing 0 | served pairs where a higher-priority job starts after a lower one on a window it could use · seed batch 09:55: SHP1006, SHP1012, SHP1013, SHP1014 |
| 9 | Driver clarification turns | mean 0.67 per conversation (SHP1006 1, SHP1015 0, THR010 2, THR011 0, SHP1013 1, ON_TIME 0) | assistant questions that did not also carry options/confirmation/case, per conversation |
| + | Unnecessary tool calls | 0/25 = 0.0 | repeat of the same tool+args in a turn, unavailable tool, bad arguments, or an options search / booking / hand-off for an on-time message |
| + | LLM errors | 0/13 = 0.0 | assistant turns that fell back to DEGRADED (model unavailable/empty) or raised |
| + | Guard interventions | 0/13 = 0.0 | turns where the reply guard sent a draft back (invented time) or replaced it |
| + | Attempts per successful resolution | 2/2 = 1.0 | select attempts per confirmed booking |
| + | Expected outcome reached | 6/6 = 1.0 | outcome class per conversation vs the labelled expectation |

Authorisation denials: covered by deterministic tests (tests/test_lifecycle.py::test_authorisation, test_auth.py, test_live.py); not a rate in this corpus.

## Per conversation

| Conversation | Expected | Outcome | Driver turns | Model tool calls | Unnecessary | Degraded | Guarded | Questions | Usable after (ms) |
|---|---|---|---|---|---|---|---|---|---|
| SHP1006 | CONFIRMED | CONFIRMED | 5 | 10 | 0 | 0 | 0 | 1 | 19 |
| SHP1015 | ESCALATED | ESCALATED | 2 | 5 | 0 | 0 | 0 | 0 | 14 |
| THR010 | ETA_RECORDED | ETA_RECORDED | 2 | 3 | 0 | 0 | 0 | 2 | 7 |
| THR011 | OPTIONS_ONLY | OPTIONS_ONLY | 1 | 3 | 0 | 0 | 0 | 0 | 13 |
| SHP1013 | ETA_RECORDED | ETA_RECORDED | 2 | 3 | 0 | 0 | 0 | 1 | 10 |
| ON_TIME | ACKNOWLEDGED | ACKNOWLEDGED | 1 | 1 | 0 | 0 | 0 | 0 | 4 |
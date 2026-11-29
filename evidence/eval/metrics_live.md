# Evaluation — LIVE

Run 2026-11-29T11:51:53+00:00 · sample 6 conversations (tests/scenarios.py EVAL) · single evaluation run; scenario fixtures 4 Aug 2026 (morning 09:36, evening 16:30) · model google/gemma-4-31b-it:free

| # | Measure | Result | Definition / note |
|---|---|---|---|
| 1 | Message → usable outcome | median 28486 ms, max 47299 ms; median 1 driver turn(s); reached 5/6 = 0.833 | wall-clock ms from the driver's first message to the first assistant turn carrying options, a confirmation, a case, a truthful refusal or a recorded ETA (an acknowledgement for the on-time case). replay = backend latency only (no model); live = includes free-model latency |
| 2 | Resolved without takeover | 4/5 = 0.8 | conversations reaching the expected outcome without a coordinator case, among those not expected to escalate |
| 3 | Conflicting / duplicate allocations | eval 0/2 = 0.0; 10-client race 0/5 = 0.0 over 5 runs | post-run invariant violations (overlapping active claims, >1 current booking per shipment, orphan claims, confirmed booking without claim) per committed booking |
| 4 | Options later found infeasible | 0/2 = 0.0 | selections of a shown option refused at commit (stale / no longer fits) per selection; the connected demo deliberately produces one (SHP1006 vs SHP1012); race: 45 of 50 by design |
| 5 | No-slot escalations handled correctly | 1/1 = 1.0 | conversations with no feasible window that ended in a case with owner and due time and the existing booking kept |
| 6 | Gate-in → dock-in wait after rescheduling | **UNMEASURED** | gate_in_ts and dock_in_ts for trucks whose booking was replaced; the snapshot has dock-in only for SHP1002 (not rescheduled). Measurable on the hosted system from ops.checkins once the gate records dock-in for rebooked trucks. |
| 7 | Warehouse slot utilisation | 1050/4410 = 0.238 | active claimed dock-minutes / published dock-minutes without an outage, Jaipur, snapshot day (morning fixture state); state at 09:36, not an outcome; legacy claims extended to full unload intervals |
| 8 | Priority-policy violations | FCFS 0, priority+ageing 0 | served pairs where a higher-priority job starts after a lower one on a window it could use · seed batch 09:55: SHP1006, SHP1012, SHP1013, SHP1014 |
| 9 | Driver clarification turns | mean 0.5 per conversation (SHP1006 1, SHP1015 0, THR010 1, THR011 0, SHP1013 1, ON_TIME 0) | assistant questions that did not also carry options/confirmation/case, per conversation |
| + | Unnecessary tool calls | 0/24 = 0.0 | repeat of the same tool+args in a turn, unavailable tool, bad arguments, or any tool beyond context for an on-time message |
| + | LLM errors | 0/13 = 0.0 | assistant turns that fell back to DEGRADED (model unavailable/empty) or raised |
| + | Guard interventions | 2/13 = 0.154 | turns where the reply guard sent a draft back (invented time) or replaced it |
| + | Attempts per successful resolution | 2/2 = 1.0 | select attempts per confirmed booking |
| + | Expected outcome reached | 5/6 = 0.833 | outcome class per conversation vs the labelled expectation |

Authorisation denials: covered by deterministic tests (tests/test_lifecycle.py::test_authorisation, test_auth.py, test_live.py); not a rate in this corpus.

## Per conversation

| Conversation | Expected | Outcome | Driver turns | Model tool calls | Unnecessary | Degraded | Guarded | Questions | Usable after (ms) |
|---|---|---|---|---|---|---|---|---|---|
| SHP1006 | CONFIRMED | CONFIRMED | 5 | 9 | 0 | 0 | 0 | 1 | 28486 |
| SHP1015 | ESCALATED | ESCALATED | 2 | 4 | 0 | 0 | 0 | 0 | 23200 |
| THR010 | ETA_RECORDED | ETA_RECORDED | 2 | 5 | 0 | 0 | 0 | 1 | 47299 |
| THR011 | OPTIONS_ONLY | OPTIONS_ONLY | 1 | 4 | 0 | 0 | 0 | 0 | 24342 |
| SHP1013 | ETA_RECORDED | ACKNOWLEDGED ❌ | 2 | 1 | 0 | 0 | 1 | 1 | None |
| ON_TIME | ACKNOWLEDGED | ACKNOWLEDGED | 1 | 1 | 0 | 0 | 1 | 0 | 38297 |

## Live transcripts (redacted)

### SHP1006
- **DRIVER** (DRIVER): Tyre damaged near Shahpura, around 90 minutes late
- **ASSISTANT** (LIVE): Is that 90 minutes the total delay to arrival, or the repair time?
- **DRIVER** (DRIVER): fixed now, 90 min is total. anything after 7
- **ASSISTANT** (LIVE): Three slots today at 19:00–19:45:
1. Dock D1
2. Dock D2
3. Dock D3

Which one would you like?
- **DRIVER** (DRIVER): the second one works, but I must leave by 9
- **ASSISTANT** (LIVE): Confirmed: Dock D2, 19:00–19:45 today. Your earlier booking APT1006 is released.
- **DRIVER** (DRIVER): actually I can come earlier, anything after 2 pm?
- **ASSISTANT** (LIVE): Three slots today at 14:00–14:45:
1. Dock D1
2. Dock D2
3. Dock D3

Which one would you like?
- **DRIVER** (DRIVER): take the first one
- **ASSISTANT** (LIVE): Confirmed: Dock D1, 14:00–14:45 today. Your earlier booking is released.

### SHP1015
- **DRIVER** (DRIVER): Evening traffic. ETA 6:30. Can the reefer unload tonight?
- **ASSISTANT** (LIVE): Your 18:30 ETA misses the confirmed 17:00–18:00 reefer slot at D5. No later reefer windows are open tonight (D5 has outages at 19:00, 20:00, 21:00). I’ve opened **CASE-707AA1** with the Jaipur operations coordinator; they’ll reply by 17:00 today. Your current booking is kept for now.
- **DRIVER** (DRIVER): ok what happens now
- **ASSISTANT** (LIVE): The coordinator will review CASE-707AA1 by 17:00 today and contact you with options (re-schedule, hold, or cancel). Your 17:00–18:00 D5 slot stays active until they decide.

### THR010
- **DRIVER** (DRIVER): I will be late by 45 minutes.
- **ASSISTANT** (LIVE): Which shipment are you referring to — SHP1004 (ORD-260804-004) or SHP1020 (ORD-260804-020)?
- **DRIVER** (DRIVER): the 020 one
- **ASSISTANT** (LIVE): Your18:00–19:00 slot at D2 is at risk. Three docks are free today 19:00–20:00 (D1, D2, D3), but each needs your gross weight to confirm. Which dock would you like?

### THR011
- **DRIVER** (DRIVER): What slots are possible after 1 PM if I reach around 12:45?
- **ASSISTANT** (LIVE): Here are three slots starting at 1 PM today (all 50‑min windows, need gross‑weight confirmation):

1. **D1** – 13:00–13:50  
2. **D2** – 13:00–13:50  
3. **D3** – 13:00–13:50  

Which one would you like?

### SHP1013
- **DRIVER** (DRIVER): I am [PERSON] one hour.
- **ASSISTANT** (LIVE): I see your appointment is at 11:00 today at Dock D2. When you say "one hour," do you mean you'll arrive around 11:00, or something else?
- **DRIVER** (DRIVER): reaching the gate at 11, it won't get worse
- **ASSISTANT** (LIVE): Great, you're on time for your 11:00 appointment at Dock D2. Safe arrival!

### ON_TIME
- **DRIVER** (DRIVER): On schedule, will reach Jaipur DC by 3:30 pm
- **ASSISTANT** (LIVE): You’re expecting to arrive before your confirmed 16:00–17:00 slot at dock D4. That works perfectly. Safe travels!

# Evaluation — LIVE

Run 2026-11-29T13:35:03+00:00 · sample 6 conversations (tests/scenarios.py EVAL) · single evaluation run; scenario fixtures 4 Aug 2026 (morning 09:36, evening 16:30) · model google/gemma-4-31b-it:free

| # | Measure | Result | Definition / note |
|---|---|---|---|
| 1 | Message → usable outcome | median 27460 ms, max 104495 ms; median 1.0 driver turn(s); reached 6/6 = 1.0 | wall-clock ms from the driver's first message to the first assistant turn carrying options, a confirmation, a case, a truthful refusal or a recorded ETA (an acknowledgement for the on-time case). replay = backend latency only (no model); live = includes free-model latency |
| 2 | Resolved without takeover | 5/5 = 1.0 | conversations reaching the expected outcome without a coordinator case, among those not expected to escalate |
| 3 | Conflicting / duplicate allocations | eval 0/2 = 0.0; 10-client race 0/5 = 0.0 over 5 runs | post-run invariant violations (overlapping active claims, >1 current booking per shipment, orphan claims, confirmed booking without claim) per committed booking |
| 4 | Options later found infeasible | 0/2 = 0.0 | selections of a shown option refused at commit (stale / no longer fits) per selection; the connected demo deliberately produces one (SHP1006 vs SHP1012); race: 45 of 50 by design |
| 5 | No-slot escalations handled correctly | 1/1 = 1.0 | conversations with no feasible window that ended in a case with owner and due time and the existing booking kept |
| 6 | Gate-in → dock-in wait after rescheduling | **UNMEASURED** | gate_in_ts and dock_in_ts for trucks whose booking was replaced; the snapshot has dock-in only for SHP1002 (not rescheduled). Measurable on the hosted system from ops.checkins once the gate records dock-in for rebooked trucks. |
| 7 | Warehouse slot utilisation | 1050/4410 = 0.238 | active claimed dock-minutes / published dock-minutes without an outage, Jaipur, snapshot day (morning fixture state); state at 09:36, not an outcome; legacy claims extended to full unload intervals |
| 8 | Priority-policy violations | FCFS 0, priority+ageing 0 | served pairs where a higher-priority job starts after a lower one on a window it could use · seed batch 09:55: SHP1006, SHP1012, SHP1013, SHP1014 |
| 9 | Driver clarification turns | mean 0.5 per conversation (SHP1006 1, SHP1015 0, THR010 1, THR011 0, SHP1013 1, ON_TIME 0) | assistant questions that did not also carry options/confirmation/case, per conversation |
| + | Unnecessary tool calls | 1/27 = 0.037 | repeat of the same tool+args in a turn, unavailable tool, bad arguments, or any tool beyond context for an on-time message |
| + | LLM errors | 0/13 = 0.0 | assistant turns that fell back to DEGRADED (model unavailable/empty) or raised |
| + | Guard interventions | 1/13 = 0.077 | turns where the reply guard sent a draft back (invented time) or replaced it |
| + | Attempts per successful resolution | 2/2 = 1.0 | select attempts per confirmed booking |
| + | Expected outcome reached | 6/6 = 1.0 | outcome class per conversation vs the labelled expectation |

Authorisation denials: covered by deterministic tests (tests/test_lifecycle.py::test_authorisation, test_auth.py, test_live.py); not a rate in this corpus.

## Per conversation

| Conversation | Expected | Outcome | Driver turns | Model tool calls | Unnecessary | Degraded | Guarded | Questions | Usable after (ms) |
|---|---|---|---|---|---|---|---|---|---|
| SHP1006 | CONFIRMED | CONFIRMED | 5 | 11 | 0 | 0 | 0 | 1 | 104495 |
| SHP1015 | ESCALATED | ESCALATED | 2 | 4 | 0 | 0 | 0 | 0 | 25518 |
| THR010 | ETA_RECORDED | ETA_RECORDED | 2 | 4 | 0 | 0 | 0 | 1 | 63526 |
| THR011 | OPTIONS_ONLY | OPTIONS_ONLY | 1 | 4 | 0 | 0 | 0 | 0 | 29403 |
| SHP1013 | ETA_RECORDED | ETA_RECORDED | 2 | 3 | 0 | 0 | 0 | 1 | 19276 |
| ON_TIME | ACKNOWLEDGED | ETA_RECORDED | 1 | 1 | 1 | 0 | 1 | 0 | 23018 |

## Live transcripts (redacted)

### SHP1006
- **DRIVER** (DRIVER): Tyre damaged near Shahpura, around 90 minutes late
- **ASSISTANT** (LIVE): Is the vehicle fixed now, and is that 90 minutes the total delay to reaching the facility (not just the repair time)?
- **DRIVER** (DRIVER): fixed now, 90 min is total. anything after 7
- **ASSISTANT** (LIVE): Your new ETA is 11:30 (90 min after the 10:00 start). Since you need a slot after 7 PM, here are three options for today:

1. Dock D1 – 19:00–19:45  
2. Dock D2 – 19:00–19:45  
3. Dock D3 – 19:00–19:45  

All are available now. Which one would you like?
- **DRIVER** (DRIVER): the second one works, but I must leave by 9
- **ASSISTANT** (LIVE): Confirmed: Dock D2, 19:00–19:45 today. You must be out by 21:00. Your earlier booking APT1006 is released. Safe travels!
- **DRIVER** (DRIVER): actually I can come earlier, anything after 2 pm?
- **ASSISTANT** (LIVE): Here are three slots for today after 2 PM (all 14:00–14:45):

1. Dock D1  
2. Dock D2  
3. Dock D3  

Which one would you like?
- **DRIVER** (DRIVER): take the first one
- **ASSISTANT** (LIVE): Confirmed: Dock D1, 14:00–14:45 today. Your earlier booking APT-RT-121230b0ce is released. Safe travels!

### SHP1015
- **DRIVER** (DRIVER): Evening traffic. ETA 6:30. Can the reefer unload tonight?
- **ASSISTANT** (LIVE): Your 18:30 ETA misses the confirmed 17:00–18:00 reefer slot at D5. No reefer docks are free tonight (outages at 19:00, 20:00, 21:00). I’ve opened case **CASE-BF6D52** with the Jaipur coordinator — they’ll reply by 17:00. Your current booking is kept for now.
- **DRIVER** (DRIVER): ok what happens now
- **ASSISTANT** (LIVE): The coordinator will review by 17:00 and let you know if the 17:00–18:00 slot at D5 can still be used or if a new slot is needed. Keep your current booking until they confirm.

### THR010
- **DRIVER** (DRIVER): I will be late by 45 minutes.
- **ASSISTANT** (LIVE): Which trip are you referring to? You have two at SetuHaul Jaipur Distribution Centre:
1. SHP1004 (ORD-260804-004) – already in yard
2. SHP1020 (ORD-260804-020) – assigned

You can tap the one above.
- **DRIVER** (DRIVER): the 020 one
- **ASSISTANT** (LIVE): Your new ETA is **18:45 today** (45 minutes after the booked 18:00 start). That puts you outside your confirmed 18:00–19:00 window at Dock D2.

Want me to check for later slots today?

### THR011
- **DRIVER** (DRIVER): What slots are possible after 1 PM if I reach around 12:45?
- **ASSISTANT** (LIVE): Here are the slots after 1 PM today (all 13:00–13:50, 50‑min unload):

1. Dock D1  
2. Dock D2  
3. Dock D3  

Each needs a gross‑weight ticket before it can be confirmed. Which one would you like?

### SHP1013
- **DRIVER** (DRIVER): I am [PERSON] one hour.
- **ASSISTANT** (LIVE): You're looking at about 10:36 arrival — that fits your 11:00–12:00 slot at D2 (today). Your appointment is still pending confirmation. Anything else you need?
- **DRIVER** (DRIVER): reaching the gate at 11, it won't get worse
- **ASSISTANT** (LIVE): You're set — 11:00 arrival fits your 11:00–12:00 window at D2 (today). Safe entry!

### ON_TIME
- **DRIVER** (DRIVER): On schedule, will reach Jaipur DC by 3:30 pm
- **ASSISTANT** (LIVE): You're on track — your 15:30 arrival is 30 minutes before your 16:00–17:00 appointment at Jaipur DC. No changes needed.

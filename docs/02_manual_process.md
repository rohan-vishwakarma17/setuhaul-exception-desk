# 2 · Reconstructed manual process

> **This is a reconstruction, not an observed SOP.** No coordinator interview, measured manual baseline or definitive procedure was supplied. Steps are inferred from the brief (pp 2–4), the database guide and the seeded rows; seed evidence is cited per step. Durations are deliberately not estimated (U07).

## 2.1 Delay: first message → closed case

| # | Step | Actor | Input | Lookup | Decision | External dependency | Pain point (seed evidence) | Driver-facing message | Recorded outcome |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Receive message | Coordinator (chat inbox) | Free text, e.g. MSG001 | Message channel, sender phone | Is this new, a retry or a follow-up? | Messaging provider retries | Retry creates a second thread + exception (A15: THR009/EXC009) | "Got it - checking your trip." | `chat_messages`, `chat_threads` |
| 2 | Identify trip | Coordinator | Sender identity | Driver's assignments in TMS | Which shipment? Ask if > 1 eligible | Carrier dispatcher if assignment is wrong | DRV004 has two trips (THR010); DRV006/DRV007 assignments overlap physically (A11) | "Is this about ORD-…-004 (in Jaipur yard) or ORD-…-020?" | `chat_threads.shipment_id` (nullable) |
| 3 | Is the appointment affected? | Coordinator | Declared ETA | Current appointment, slot, dock | Can the truck still make its window incl. unloading? | - | ETA stored as HIGH from "around" (A03); confirmed bookings stay CONFIRMED when unreachable (A12) | "Your 10:00–11:00 slot at Jaipur D4 can't be met with an 11:20 arrival." | `eta_updates`, `driver_exceptions` |
| 4 | Clarify arrival vs repair, latest finish | Coordinator ↔ driver | "late by one hour", "tyre repaired", "leave before 1:30" | ETA history | Is the number an arrival time, a delay, or a repair duration? Is 1:30 gate-out or start? | Driver availability to reply | Constraint stored before its meaning is known (A16: EXC002); low-confidence ETA used to book (A13: APT1013A) | One focused question at a time | `driver_exceptions.earliest/latest_acceptable_ts` |
| 5 | Check the whole facility | Coordinator (+ planner) | Release time, duration, load, dock type | Slots, other bookings, dock events, rules, yard queue | Which windows are physically feasible? | Warehouse planner's real-time view | Availability view ignores unload spill, outages, weight (A06–A08); D4 12:00 "available" but occupied | - | nothing (today: in the coordinator's head) |
| 6 | Resolve competition | Coordinator (+ shift manager) | Several delayed trucks, same window | Priority, waiting time, commitments | Who gets scarce capacity; who is protected | Shift manager for displacement | SHP1006/1012/1013/1014 chase 11:00–13:00 standard docks; SHP1009 CRITICAL already committed on D4 | - | nothing (no allocation record) |
| 7 | Offer options | Coordinator → driver | Ranked feasible windows | - | Which 2–3 to show | - | Options go stale while the driver decides (brief p4) | "13:00 D1 or 13:00 D2 - both checked at 09:36. Reply 1 or 2." | today: free text |
| 8 | Seek acceptance + warehouse approval | Coordinator → warehouse | Driver's choice | Facility authority / contacts | Does the warehouse need to agree? | Warehouse coordinator email/phone | Email SENT ≠ accepted (OM001); failed/unknown recipient (OM004); missing contact (CON005) | "Requested; waiting for the warehouse (max 30 min)." | `appointments` PENDING, `operational_messages` |
| 9a | Commit | Coordinator / planner | Acceptance | Re-check the window | Is it still free *now*? | - | Two bookings confirmed on one slot (A09) | "Confirmed: D2, 13:00–13:45 today. Old 10:00 slot released." | new appointment CONFIRMED, old CANCELLED (+ link, missing in seed A10) |
| 9b | Hand off | Coordinator → shift manager / ops | No feasible slot / unknown authority / after hours | Contacts, escalation list | Who owns it now? | Night shift | SHP1015: only reefer dock in maintenance; escalation email FAILED, thread ESCALATED with no owner | "No safe slot today. Case is with Jaipur ops (owner: shift manager); you'll hear by 17:00." | `chat_threads.ESCALATED` (no owner field in seed) |
| 10 | Close | Coordinator | Gate-in / unload end / cancellation | Check-ins | Was the promise kept? | Gate system | No-show recorded hours later (APT1018 at 12:35) | - | `facility_checkins`, appointment COMPLETED/NO_SHOW |

## 2.2 Simple on-time acknowledgement

| Step | Actor | What happens |
|---|---|---|
| 1 | Driver | "Running on time, reaching 9:40" (pattern of SHP1007: ETA 09:50 for a 10:00 slot) |
| 2 | Coordinator | Resolve trip; ETA + gate-to-dock allowance + unload still fits the confirmed window and no event touches the dock |
| 3 | Coordinator → driver | "You're on time for D1 10:00–11:00. No change." No capacity read beyond the own booking; no warehouse contact |
| 4 | Recorded | ETA update (driver-declared), no appointment mutation. In the product this is the zero-mutation path tested with THR011. |

## 2.3 THR001 reconstruction (as knowable at 09:34)

Generated trace: [`evidence/audit/trace_MSG001.md`](../evidence/audit/trace_MSG001.md) (`python scripts/trace_message.py MSG001 --earliest 12:00`).

1. **Message** MSG001 from DRV006 via `wa-9001` at 09:34 → THR001 (OPEN, REPORT_DELAY) → bound to SHP1006. DRV006 also holds SHP1021 (Gurugram, same truck VEH015 - A11); the thread binding resolves it without asking.
2. **Facts held by the backend (not asked):** Jaipur DC, STANDARD, 7,800 kg, 45 min, HIGH priority; current APT1006 CONFIRMED D4 10:00–11:00.
3. **ETA evidence at 09:34:** plan 10:20; ETA005 10:50 (recorded 08:50, no matching message - A04); the message says "around 11:20". ETA006 (11:20, HIGH) was recorded at 09:35 → *after* the clock, excluded. Rule: record 11:20 as DRIVER_DECLARED, MEDIUM.
4. **Affected?** 11:20 ≥ 11:00 slot end → APT1006 cannot be met; it is kept until a replacement commits.
5. **Ask only what changes the answer:** the driver already said "after 12". The one missing fact is a latest finish (MSG002 asked exactly this - correct). Browsing may proceed meanwhile with that uncertainty labelled.
6. **Duplicate:** MSG015 (`wa-9009`, 09:35:02, THR009) is the same text → attach to the case; do not open EXC009.
7. **Facility check (pre-check, release 11:35 with a 15-min allowance [A], earliest 12:00):**
   - D1 12:00 - APT1017 CONFIRMED · D2 12:00 - **AVAILABLE in the view but APT1018 is still an active booking at 09:34** (its NO_SHOW was written 12:35; derived) · D3 12:00 - breakdown DEVT001 · D4 12:00 - **AVAILABLE in the view but SHP1009 (CRITICAL, 75 min from 11:00) occupies D4 until 12:15**.
   - First feasible: **13:00 on D1, D2, D3, D4** (D3 only because DEVT001 ends at 13:00 with no REOPENED event - show as lower confidence).
8. **Outcome required from the product:** show 2–3 of these as time-stamped quotes, re-check on selection and commit, then supersede APT1006 in one transaction and notify.

## 2.4 What this reconstruction implies for the product

- Steps 1–4 are language work → LLM with a narrow tool set.
- Steps 5–6 and 9a are deterministic → one feasibility function, a facility batch scheduler, a database transaction.
- Step 8 is an authority question → configuration + sandbox inbox, never "email sent = confirmed".
- Step 9b needs an owner field, a deadline and a bounded follow-up count, which the seed lacks.

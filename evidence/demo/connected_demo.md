# Connected demo (M4-AT2)

Run 2026-11-29T14:26:47+00:00 · fixture morning (09:36 IST, 4 Aug 2026 snapshot) · chat steps **REPLAY** (scripted model words and tool choices; real tools, database, booking service and worker) · invariants after the run: overlapping_active_claims=0, shipments_with_multiple_current_active=0, active_claims_without_live_owner=0, live_appointment_without_claim=0

## 1 · Delay, clarification, later options, comparison
- From 13:00: D1 13:00–13:45, D2 13:00–13:45, D3 13:00–13:45
- From 15:00 (comparison): D1 15:00–15:45, D2 15:00–15:45, D3 15:00–15:45

## 2 · Several requests against Jaipur (plan = proposals only)
| FCFS | Priority + ageing |
|---|---|
| SHP1003 (LOW) → D2 10:00–10:45 | SHP1003 (LOW) → D2 10:00–10:45 · EARLIEST_FEASIBLE, NEEDS_GROSS_WEIGHT |
| SHP1013 (NORMAL) → D2 13:00–14:00 | SHP1006 (HIGH) → D1 13:00–13:45 · EARLIEST_FEASIBLE |
| SHP1004 (NORMAL) → D1 11:00–12:00 | SHP1013 (NORMAL) → D2 13:00–14:00 · EARLIEST_FEASIBLE, NEEDS_ETA_CONFIDENCE |
| SHP1012 (NORMAL) → D1 13:00–13:45 | SHP1004 (NORMAL) → D1 11:00–12:00 · EARLIEST_FEASIBLE, NEEDS_GROSS_WEIGHT |
| SHP1006 (HIGH) → D3 13:00–13:45 | SHP1012 (NORMAL) → D3 13:00–13:45 · EARLIEST_FEASIBLE, NEEDS_DRIVER_LATEST |

## 3 · Two drivers choose the same capacity
- SHP1012: D1 13:00–13:45 CONFIRMED
- SHP1006 chose the same window → `STALE_OPTION`: The 13:00 window on D1 was available when checked at 09:36, but it is no longer free. Your current booking is unchanged.
- SHP1006 then: CONFIRMED D2 13:00–13:45

## 4 · Check-in batched; scheduler recalculates, fixed work kept
- Gate-in SHP1013 at 09:36 → batch window ending 09:40 (events: ETA:SHP1006, CONSTRAINTS:SHP1006, CONSTRAINTS:SHP1006, CONSTRAINTS:SHP1006, CONFIRMED:SHP1012, CONFIRMED:SHP1006, CHECKIN:SHP1013:GATE_IN)
- SHP1013 in the recalculated plan: [{'dock': 'D4', 'local': '10:00–11:00', 'needs': [], 'ready': '09:51', 'start': '2026-08-04T04:30:00+00:00', 'outcome': 'PROPOSED', 'slot_id': 'SLOT-JAI-045', 'position': 2, 'priority': 'NORMAL', 'delay_min': 9, 'requested': '09:19', 'waited_min': 22, 'committable': True, 'shipment_id': 'SHP1013', 'reason_codes': ['EARLIEST_FEASIBLE'], 'changes_current': True, 'effective_priority': 2}]
- APT1002 (SHP1002 unloading) before = after: {'status': 'IN_PROGRESS', 'service': Range(datetime.datetime(2026, 8, 4, 2, 30, tzinfo=datetime.timezone.utc), datetime.datetime(2026, 8, 4, 3, 30, tzinfo=datetime.timezone.utc), '[)')}

## 5 · No safe slot → owned escalation
- Outage OUT-RT-7b416e0e on D6; stale holds [], flagged bookings ['APT1011', 'APT1016A']
- Case CASE-8B41FB: NO_FEASIBLE_SLOT, owner coord:FAC-JAI-01, reply due 10:11

## Transcript · SHP1006 (DRV006)

- **DRIVER** (DRIVER): Tyre damaged near Shahpura, around 90 minutes late
- **ASSISTANT** (REPLAY) [get_trip_context, record_eta]: Sorry about the tyre. Is it fixed now, and is 90 minutes the total delay to reaching Jaipur DC?
- **DRIVER** (DRIVER): fixed now, 90 min is total. anything after 1 pm?
- **ASSISTANT** (REPLAY) [record_eta, set_constraints, get_options]: Thanks — free when I checked, from 13:00: 1) D1 13:00–13:45, 2) D2 13:00–13:45, 3) D3 13:00–13:45. Which one?
- **DRIVER** (DRIVER): and what about after 3?
- **ASSISTANT** (REPLAY) [set_constraints, get_options]: From 15:00: 1) D1 15:00–15:45, 2) D2 15:00–15:45, 3) D3 15:00–15:45. The earlier list started at 13:00.
- **DRIVER** (DRIVER): 13:00 is better, show me those again
- **ASSISTANT** (REPLAY) [set_constraints, get_options]: Checked again: 1) D1 13:00–13:45, 2) D2 13:00–13:45, 3) D3 13:00–13:45.
- **DRIVER** (DRIVER): book the first one
- **ASSISTANT** (REPLAY) [select_option]: That window was just taken while you were deciding. Your current booking is unchanged. Shall I look again and book the next free window?
- **DRIVER** (DRIVER): yes please
- **ASSISTANT** (REPLAY) [get_options, select_option]: Done — it's confirmed. The card shows your dock and time; your earlier booking is released.
- **SYSTEM** (TEMPLATE): Confirmed: D2, 13:00–13:45 today.

## Transcript · SHP1016 (DRV007)

- **DRIVER** (DRIVER): Heavy load, reaching around 12, need a slot today
- **ASSISTANT** (REPLAY) [get_trip_context, get_options, hand_off]: I'm [PERSON] — the only heavy dock is under maintenance for the rest of today, so there is no safe window. A Jaipur coordinator now owns this; the case card shows when they will reply. Your current booking stays on record.

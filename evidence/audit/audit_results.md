# Data audit results (generated)

Generated 2026-11-28T11:21:30+00:00 from `data/build/setuhaul_rebuilt.db` (SQLite 3.53.2) by `python audit/run_audit.py`. Do not edit by hand.

**23 findings, 6 case reproductions, all reproduced.**

## A00 — Every timestamp carries the +05:30 offset, so lexical comparison equals time order

Severity: **info** · Category: time · Result: reproduced

Rows: facility_rules.effective_from = '2026-01-01' (6 rows, date only, no zone)

Operational impact: Safe to compare stored timestamps as text today. The importer must still parse to timestamptz; a single row without the offset would silently mis-sort. Rule effective dates have no zone and are interpreted in the facility timezone (assumption).

<details><summary>SQL</summary>

```sql
SELECT 'appointment_slots' t, COUNT(*) bad FROM appointment_slots WHERE slot_start_ts NOT LIKE '____-__-__T__:__:__+05:30' OR slot_end_ts NOT LIKE '____-__-__T__:__:__+05:30'
UNION ALL SELECT 'appointments', COUNT(*) FROM appointments WHERE booked_at NOT LIKE '%+05:30' OR updated_at NOT LIKE '%+05:30'
UNION ALL SELECT 'shipments', COUNT(*) FROM shipments WHERE original_eta_ts NOT LIKE '%+05:30' OR COALESCE(latest_eta_ts,'+05:30') NOT LIKE '%+05:30'
UNION ALL SELECT 'eta_updates', COUNT(*) FROM eta_updates WHERE declared_eta_ts NOT LIKE '%+05:30' OR created_at NOT LIKE '%+05:30'
UNION ALL SELECT 'chat_messages', COUNT(*) FROM chat_messages WHERE message_ts NOT LIKE '%+05:30'
UNION ALL SELECT 'facility_rules(date-only)', COUNT(*) FROM facility_rules WHERE effective_from NOT LIKE '%T%'
```
</details>

| t | bad |
|---|---|
| appointment_slots | 0 |
| appointments | 0 |
| shipments | 0 |
| eta_updates | 0 |
| chat_messages | 0 |
| facility_rules(date-only) | 6 |

## A01 — The snapshot has no single as-of instant: rows were last written between 07:10 and 16:30

Severity: **high** · Category: time · Result: reproduced

Rows: max write 16:30 (APT1015A, SHP1015); 14 shipments still IN_TRANSIT/WAITING/IN_DOCK more than 3 h after their own ETA

Operational impact: Reading the snapshot 'as of 16:30' would claim SHP1002 has been unloading for 8 h and SHP1006 is still on the road. Replays must inject a clock and derive a per-scenario fixture from rows knowable at that time; the morning wave (~09:15-10:15) and the reefer case (16:24) cannot share one clock.

<details><summary>SQL</summary>

```sql
WITH asof AS (
  SELECT MAX(t) AS max_write FROM (
    SELECT updated_at t FROM appointments UNION ALL SELECT updated_at FROM shipments
    UNION ALL SELECT message_ts FROM chat_messages UNION ALL SELECT created_at FROM eta_updates))
SELECT s.shipment_id, s.current_status, v.effective_eta_ts, s.updated_at AS shipment_last_write,
       a.appointment_id, a.appointment_status, sl.slot_end_ts, asof.max_write
FROM shipments s
JOIN v_latest_eta v USING (shipment_id)
LEFT JOIN appointments a ON a.shipment_id = s.shipment_id AND a.is_current = 1 AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
LEFT JOIN appointment_slots sl ON sl.slot_id = a.slot_id
CROSS JOIN asof
WHERE s.current_status IN ('IN_TRANSIT','WAITING','IN_DOCK')
  AND strftime('%s', substr(asof.max_write,1,19)) - strftime('%s', substr(v.effective_eta_ts,1,19)) > 3*3600
ORDER BY v.effective_eta_ts
```
</details>

| shipment_id | current_status | effective_eta_ts | shipment_last_write | appointment_id | appointment_status | slot_end_ts | max_write |
|---|---|---|---|---|---|---|---|
| SHP1002 | IN_DOCK | 2026-08-04T07:58:00+05:30 | 2026-08-04T08:10:00+05:30 | APT1002 | IN_PROGRESS | 2026-08-04T09:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1003 | WAITING | 2026-08-04T08:20:00+05:30 | 2026-08-04T08:25:00+05:30 | APT1003 | CONFIRMED | 2026-08-04T10:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1005 | WAITING | 2026-08-04T09:05:00+05:30 | 2026-08-04T09:20:00+05:30 | APT1005 | CONFIRMED | 2026-08-04T10:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1004 | WAITING | 2026-08-04T09:20:00+05:30 | 2026-08-04T09:30:00+05:30 | APT1004 | CONFIRMED | 2026-08-04T10:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1007 | IN_TRANSIT | 2026-08-04T09:50:00+05:30 | 2026-08-04T09:00:00+05:30 | APT1007 | CONFIRMED | 2026-08-04T11:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1011 | IN_TRANSIT | 2026-08-04T10:45:00+05:30 | 2026-08-04T08:50:00+05:30 | APT1011 | CONFIRMED | 2026-08-04T12:30:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1009 | IN_TRANSIT | 2026-08-04T10:50:00+05:30 | 2026-08-04T09:10:00+05:30 | APT1009 | CONFIRMED | 2026-08-04T12:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1010 | IN_TRANSIT | 2026-08-04T10:55:00+05:30 | 2026-08-04T09:20:00+05:30 | APT1010 | CONFIRMED | 2026-08-04T12:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1013 | IN_TRANSIT | 2026-08-04T11:00:00+05:30 | 2026-08-04T09:25:00+05:30 | APT1013A | PENDING_CONFIRMATION | 2026-08-04T12:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1012 | IN_TRANSIT | 2026-08-04T11:10:00+05:30 | 2026-08-04T09:35:00+05:30 |  |  |  | 2026-08-04T16:30:00+05:30 |
| SHP1006 | IN_TRANSIT | 2026-08-04T11:20:00+05:30 | 2026-08-04T09:40:00+05:30 | APT1006 | CONFIRMED | 2026-08-04T11:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1014 | IN_TRANSIT | 2026-08-04T11:25:00+05:30 | 2026-08-04T09:50:00+05:30 | APT1014A | PENDING_CONFIRMATION | 2026-08-04T12:00:00+05:30 | 2026-08-04T16:30:00+05:30 |
| SHP1016 | IN_TRANSIT | 2026-08-04T12:00:00+05:30 | 2026-08-04T09:45:00+05:30 |  |  |  | 2026-08-04T16:30:00+05:30 |
| SHP1017 | IN_TRANSIT | 2026-08-04T12:45:00+05:30 | 2026-08-04T10:00:00+05:30 | APT1017 | CONFIRMED | 2026-08-04T13:00:00+05:30 | 2026-08-04T16:30:00+05:30 |

## A02 — v_latest_eta labels a changed latest_eta_ts as ORIGINAL_PLAN with HIGH confidence

Severity: **high** · Category: eta-provenance · Result: reproduced

Rows: SHP1002 07:55->07:58, SHP1009 10:45->10:50, SHP1010 10:50->10:55, SHP1011 10:40->10:45; none has an eta_updates row

Operational impact: The COALESCE fallback reports a value that is not the original plan, from an unknown source, as plan-sourced and high-confidence. SHP1009 is the CRITICAL commitment on D4 11:00; its 10:50 value has no recorded author. Our ETA resolver must label this 'shipment.latest_eta_ts (source unrecorded)'.

<details><summary>SQL</summary>

```sql
SELECT v.shipment_id, s.original_eta_ts, s.latest_eta_ts, v.effective_eta_ts, v.eta_source, v.eta_confidence,
       (SELECT COUNT(*) FROM eta_updates e WHERE e.shipment_id = s.shipment_id) AS eta_update_rows
FROM v_latest_eta v JOIN shipments s USING (shipment_id)
WHERE v.eta_source = 'ORIGINAL_PLAN' AND s.latest_eta_ts IS NOT s.original_eta_ts
```
</details>

| shipment_id | original_eta_ts | latest_eta_ts | effective_eta_ts | eta_source | eta_confidence | eta_update_rows |
|---|---|---|---|---|---|---|
| SHP1002 | 2026-08-04T07:55:00+05:30 | 2026-08-04T07:58:00+05:30 | 2026-08-04T07:58:00+05:30 | ORIGINAL_PLAN | HIGH | 0 |
| SHP1009 | 2026-08-04T10:45:00+05:30 | 2026-08-04T10:50:00+05:30 | 2026-08-04T10:50:00+05:30 | ORIGINAL_PLAN | HIGH | 0 |
| SHP1010 | 2026-08-04T10:50:00+05:30 | 2026-08-04T10:55:00+05:30 | 2026-08-04T10:55:00+05:30 | ORIGINAL_PLAN | HIGH | 0 |
| SHP1011 | 2026-08-04T10:40:00+05:30 | 2026-08-04T10:45:00+05:30 | 2026-08-04T10:45:00+05:30 | ORIGINAL_PLAN | HIGH | 0 |

## A03 — Driver hedges are stored as precise, sometimes HIGH-confidence, point ETAs

Severity: **medium** · Category: eta-provenance · Result: reproduced

Rows: ETA006 'Reaching around 11:20' -> HIGH; ETA012 'between 12:30 and 13:00' -> single 12:45 point

Operational impact: Precision is lost at write time. A range must stay a range [12:30, 13:00] for feasibility (use the late bound for release time, the early bound for 'could arrive before slot'), and 'around' must not become HIGH.

<details><summary>SQL</summary>

```sql
SELECT e.eta_update_id, e.shipment_id, e.declared_eta_ts, e.confidence_code, e.note, m.chat_message_id, m.message_text
FROM eta_updates e
LEFT JOIN chat_threads t ON t.shipment_id = e.shipment_id
LEFT JOIN chat_messages m ON m.thread_id = t.thread_id AND m.sender_type = 'DRIVER' AND m.is_duplicate = 0
                         AND m.extracted_eta_ts = e.declared_eta_ts
WHERE (e.confidence_code = 'HIGH' AND (m.message_text LIKE '%around%' OR m.message_text LIKE '%approx%'))
   OR e.note LIKE '%between%'
```
</details>

| eta_update_id | shipment_id | declared_eta_ts | confidence_code | note | chat_message_id | message_text |
|---|---|---|---|---|---|---|
| ETA006 | SHP1006 | 2026-08-04T11:20:00+05:30 | HIGH | Traffic worsened; latest estimate. | MSG001 | Traffic after Shahpura. Reaching around 11:20. Any slot after 12? |
| ETA012 | SHP1017 | 2026-08-04T12:45:00+05:30 | LOW | Driver expects arrival between 12:30 and 13:00. | MSG018 | What slots are possible after 1 PM if I reach around 12:45? |

## A04 — 5 of 12 driver-declared ETAs have no driver message within 10 min, and one is recorded before its message

Severity: **medium** · Category: eta-provenance · Result: reproduced

Rows: ETA001-ETA005 have no driver chat message (channel unknown); ETA012 recorded 09:55, 7 min BEFORE MSG018 (10:02) that states the same 12:45

Operational impact: eta_updates has one timestamp (created_at). Event time, observation time and recording time are not separable, and channel is not stored. The runtime model keeps event_ts, observed_ts, recorded_ts and source_ref separately.

<details><summary>SQL</summary>

```sql
SELECT e.eta_update_id, e.shipment_id, e.created_at AS recorded_at,
       (SELECT m.chat_message_id FROM chat_messages m JOIN chat_threads t USING (thread_id)
         WHERE t.shipment_id = e.shipment_id AND m.sender_type = 'DRIVER' AND m.is_duplicate = 0
           AND ABS(strftime('%s', substr(m.message_ts,1,19)) - strftime('%s', substr(e.created_at,1,19))) <= 600
         ORDER BY ABS(strftime('%s', substr(m.message_ts,1,19)) - strftime('%s', substr(e.created_at,1,19))) LIMIT 1) AS nearest_driver_msg,
       (SELECT (strftime('%s', substr(e.created_at,1,19)) - strftime('%s', substr(m.message_ts,1,19))) / 60 FROM chat_messages m JOIN chat_threads t USING (thread_id)
         WHERE t.shipment_id = e.shipment_id AND m.sender_type = 'DRIVER' AND m.is_duplicate = 0
           AND ABS(strftime('%s', substr(m.message_ts,1,19)) - strftime('%s', substr(e.created_at,1,19))) <= 600
         ORDER BY ABS(strftime('%s', substr(m.message_ts,1,19)) - strftime('%s', substr(e.created_at,1,19))) LIMIT 1) AS recorded_minus_message_min
FROM eta_updates e
WHERE e.source_type = 'DRIVER_DECLARED'
ORDER BY e.eta_update_id
```
</details>

| eta_update_id | shipment_id | recorded_at | nearest_driver_msg | recorded_minus_message_min |
|---|---|---|---|---|
| ETA001 | SHP1001 | 2026-08-04T07:10:00+05:30 |  |  |
| ETA002 | SHP1003 | 2026-08-04T07:55:00+05:30 |  |  |
| ETA003 | SHP1004 | 2026-08-04T08:30:00+05:30 |  |  |
| ETA004 | SHP1005 | 2026-08-04T08:10:00+05:30 |  |  |
| ETA005 | SHP1006 | 2026-08-04T08:50:00+05:30 |  |  |
| ETA006 | SHP1006 | 2026-08-04T09:35:00+05:30 | MSG001 | 1 |
| ETA007 | SHP1012 | 2026-08-04T09:30:00+05:30 | MSG003 | 1 |
| ETA008 | SHP1013 | 2026-08-04T09:20:00+05:30 | MSG005 | 1 |
| ETA009 | SHP1014 | 2026-08-04T09:45:00+05:30 | MSG007 | 1 |
| ETA010 | SHP1015 | 2026-08-04T16:25:00+05:30 | MSG009 | 1 |
| ETA011 | SHP1016 | 2026-08-04T09:40:00+05:30 | MSG011 | 1 |
| ETA012 | SHP1017 | 2026-08-04T09:55:00+05:30 | MSG018 | -7 |

## A05 — Observed arrival and estimate share one field; the views ignore gate-in

Severity: **medium** · Category: eta-provenance · Result: reproduced

Rows: SHP1002 latest_eta_ts 07:58 == gate_in 07:58 (observation copied into an estimate field); SHP1004 effective ETA 09:20 while gate-in is 09:25

Operational impact: Once a truck has gated in, the release time should come from observed presence plus a gate-to-dock allowance, not from an estimate. v_latest_eta still says SHP1004 'arrives 09:20' after it is in the yard.

<details><summary>SQL</summary>

```sql
SELECT s.shipment_id, s.latest_eta_ts, fc.gate_in_ts, v.effective_eta_ts, v.eta_source, fc.queue_state
FROM shipments s JOIN facility_checkins fc USING (shipment_id) JOIN v_latest_eta v USING (shipment_id)
ORDER BY s.shipment_id
```
</details>

| shipment_id | latest_eta_ts | gate_in_ts | effective_eta_ts | eta_source | queue_state |
|---|---|---|---|---|---|
| SHP1001 | 2026-08-04T07:35:00+05:30 | 2026-08-04T07:35:00+05:30 | 2026-08-04T07:35:00+05:30 | DRIVER_DECLARED | COMPLETED |
| SHP1002 | 2026-08-04T07:58:00+05:30 | 2026-08-04T07:58:00+05:30 | 2026-08-04T07:58:00+05:30 | ORIGINAL_PLAN | IN_DOCK |
| SHP1003 | 2026-08-04T08:20:00+05:30 | 2026-08-04T08:20:00+05:30 | 2026-08-04T08:20:00+05:30 | DRIVER_DECLARED | WAITING_EARLY |
| SHP1004 | 2026-08-04T09:20:00+05:30 | 2026-08-04T09:25:00+05:30 | 2026-08-04T09:20:00+05:30 | DRIVER_DECLARED | WAITING_LATE |
| SHP1005 | 2026-08-04T09:05:00+05:30 | 2026-08-04T09:05:00+05:30 | 2026-08-04T09:05:00+05:30 | DRIVER_DECLARED | WAITING_DOCK_UNAVAILABLE |

## A06 — Two active bookings put a load heavier than the dock's vehicle-weight limit on the dock

Severity: **critical** · Category: compatibility · Result: reproduced

Rows: APT1005 SHP1005 20,500 kg on D3 (20,000); APT1014A SHP1014 21,000 kg on D1 (20,000)

Operational impact: Cargo alone already exceeds a vehicle-weight limit, so both are conclusively infeasible regardless of tare. Nothing in the schema checks weight at booking time. For loads under a limit, gross vehicle weight is unknown (no tare data) - see U03.

<details><summary>SQL</summary>

```sql
SELECT a.appointment_id, a.shipment_id, a.appointment_status, d.dock_code, s.load_weight_kg, d.max_vehicle_weight_kg,
       s.load_weight_kg - d.max_vehicle_weight_kg AS excess_kg
FROM appointments a JOIN shipments s USING (shipment_id)
JOIN appointment_slots sl USING (slot_id) JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') AND s.load_weight_kg > d.max_vehicle_weight_kg
```
</details>

| appointment_id | shipment_id | appointment_status | dock_code | load_weight_kg | max_vehicle_weight_kg | excess_kg |
|---|---|---|---|---|---|---|
| APT1014A | SHP1014 | PENDING_CONFIRMATION | D1 | 21000 | 20000 | 1000 |
| APT1005 | SHP1005 | CONFIRMED | D3 | 20500 | 20000 | 500 |

## A07 — Unload durations exceed their 60-minute slot and spill into the next slot on the same dock

Severity: **critical** · Category: capacity-interval · Result: reproduced

Rows: APT1002->SLOT-JAI-016 (APT1004); APT1005->SLOT-JAI-031 (blocked); APT1009 (SHP1009 CRITICAL, 75 min)->SLOT-JAI-047 shown AVAILABLE; APT1014A->SLOT-JAI-005 (APT1017 CONFIRMED)

Operational impact: Slot-ID uniqueness is not physical exclusivity. v_slot_availability would offer D4 12:00 (SLOT-JAI-047) although SHP1009 occupies D4 until 12:15 even if it starts on time. Occupancy must be a [start, end) service interval per dock, not a slot row.

<details><summary>SQL</summary>

```sql
WITH act AS (
  SELECT a.appointment_id, a.shipment_id, sl.dock_id, sl.slot_id, sl.slot_start_ts, sl.slot_end_ts, s.expected_unload_min,
         strftime('%Y-%m-%dT%H:%M:%S+05:30', substr(sl.slot_start_ts,1,19), '+' || (s.expected_unload_min) || ' minutes') AS service_end_if_on_time
  FROM appointments a JOIN appointment_slots sl USING (slot_id) JOIN shipments s USING (shipment_id)
  WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS'))
SELECT act.appointment_id, act.shipment_id, act.slot_id, substr(act.slot_end_ts,12,5) AS slot_end,
       substr(act.service_end_if_on_time,12,5) AS service_end, nxt.slot_id AS spills_into,
       v.availability_status AS next_slot_view_status, v.appointment_id AS next_slot_appointment
FROM act
JOIN appointment_slots nxt ON nxt.dock_id = act.dock_id AND nxt.slot_start_ts >= act.slot_end_ts
                          AND nxt.slot_start_ts < act.service_end_if_on_time
JOIN v_slot_availability v ON v.slot_id = nxt.slot_id
ORDER BY act.appointment_id
```
</details>

| appointment_id | shipment_id | slot_id | slot_end | service_end | spills_into | next_slot_view_status | next_slot_appointment |
|---|---|---|---|---|---|---|---|
| APT1002 | SHP1002 | SLOT-JAI-015 | 09:00 | 09:10 | SLOT-JAI-016 | OCCUPIED | APT1004 |
| APT1005 | SHP1005 | SLOT-JAI-030 | 10:00 | 10:15 | SLOT-JAI-031 | BLOCKED |  |
| APT1009 | SHP1009 | SLOT-JAI-046 | 12:00 | 12:15 | SLOT-JAI-047 | AVAILABLE |  |
| APT1014A | SHP1014 | SLOT-JAI-004 | 12:00 | 12:15 | SLOT-JAI-005 | OCCUPIED | APT1017 |

## A08 — Dock events are not reflected in slot status, dock status or the bookings they break

Severity: **critical** · Category: capacity-interval · Result: reproduced

Rows: DEVT001 breakdown 09:15-13:00 intersects SLOT-JAI-030 (OPEN, APT1005 CONFIRMED); DEVT003 capacity reduction intersects SLOT-JAI-015/016 (APT1002, APT1004); docks D3/D5 still dock_status ACTIVE

Operational impact: The availability view reads slot_status only. A confirmed booking on a broken dock stays 'OCCUPIED/CONFIRMED' and nothing tells the driver. Our feasibility function must subtract dock-event intervals directly and invalidate quotes immediately.

<details><summary>SQL</summary>

```sql
SELECT e.dock_event_id, e.event_type, d.dock_code, d.dock_status, sl.slot_id, substr(sl.slot_start_ts,12,5) AS slot_start,
       sl.slot_status, v.availability_status, a.appointment_id, a.appointment_status
FROM dock_status_events e
JOIN docks d ON d.dock_id = e.dock_id
JOIN appointment_slots sl ON sl.dock_id = e.dock_id AND sl.slot_start_ts < COALESCE(e.event_end_ts,'9999') AND sl.slot_end_ts > e.event_start_ts
JOIN v_slot_availability v ON v.slot_id = sl.slot_id
LEFT JOIN appointments a ON a.slot_id = sl.slot_id AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
WHERE sl.slot_status = 'OPEN'
```
</details>

| dock_event_id | event_type | dock_code | dock_status | slot_id | slot_start | slot_status | availability_status | appointment_id | appointment_status |
|---|---|---|---|---|---|---|---|---|---|
| DEVT001 | BREAKDOWN | D3 | ACTIVE | SLOT-JAI-030 | 09:00 | OPEN | OCCUPIED | APT1005 | CONFIRMED |
| DEVT003 | CAPACITY_REDUCTION | D2 | ACTIVE | SLOT-JAI-015 | 08:00 | OPEN | OCCUPIED | APT1002 | IN_PROGRESS |
| DEVT003 | CAPACITY_REDUCTION | D2 | ACTIVE | SLOT-JAI-016 | 09:00 | OPEN | OCCUPIED | APT1004 | CONFIRMED |

## A09 — SLOT-JAI-003 carried two confirmed bookings at once (APT1007 and APT1012A) for ~2.9 days

Severity: **high** · Category: capacity-history · Result: reproduced

Rows: APT1007 confirmed 08-01 11:05; APT1012A confirmed 08-01 11:55, cancelled 08-04 09:40

Operational impact: Either the partial unique index was not in force on 1 Aug or status history was overwritten in place. Both mean the snapshot cannot reconstruct past states exactly; the importer keeps both rows as-is and flags the pair rather than 'fixing' it.

<details><summary>SQL</summary>

```sql
SELECT a1.appointment_id AS first, a2.appointment_id AS second, a1.slot_id,
       a1.confirmed_at AS first_confirmed, a2.confirmed_at AS second_confirmed, a2.cancelled_at AS second_cancelled,
       a2.cancellation_reason
FROM appointments a1 JOIN appointments a2 ON a1.slot_id = a2.slot_id AND a1.appointment_id < a2.appointment_id
WHERE a1.confirmed_at IS NOT NULL AND a2.confirmed_at IS NOT NULL
  AND a1.confirmed_at < COALESCE(a2.cancelled_at, '9999') AND a2.confirmed_at < COALESCE(a1.cancelled_at, '9999')
```
</details>

| first | second | slot_id | first_confirmed | second_confirmed | second_cancelled | cancellation_reason |
|---|---|---|---|---|---|---|
| APT1007 | APT1012A | SLOT-JAI-003 | 2026-08-01T11:05:00+05:30 | 2026-08-01T11:55:00+05:30 | 2026-08-04T09:40:00+05:30 | Driver ETA moved beyond slot |

## A10 — replaced_appointment_id is never populated; replacements and their originals are unlinked

Severity: **medium** · Category: capacity-history · Result: reproduced

Rows: 0 of 20 rows set replaced_appointment_id; APT1013A/APT1014A (DRIVER_CHAT) are the only rows for SHP1013/SHP1014 although both had planned ETAs 10:00/10:15

Operational impact: The original bookings of SHP1013 and SHP1014 are missing, so 'retain the old booking until the replacement commits' cannot be audited from seed history. Runtime replacements must set the link and keep the superseded row.

<details><summary>SQL</summary>

```sql
SELECT a.appointment_id, a.shipment_id, a.appointment_status, a.booking_source, a.replaced_appointment_id,
       (SELECT COUNT(*) FROM appointments x WHERE x.shipment_id = a.shipment_id) AS rows_for_shipment
FROM appointments a
WHERE a.appointment_status IN ('CANCELLED','PENDING_CONFIRMATION') AND a.shipment_id IN ('SHP1012','SHP1013','SHP1014','SHP1016')
```
</details>

| appointment_id | shipment_id | appointment_status | booking_source | replaced_appointment_id | rows_for_shipment |
|---|---|---|---|---|---|
| APT1012A | SHP1012 | CANCELLED | PLANNER |  | 1 |
| APT1013A | SHP1013 | PENDING_CONFIRMATION | DRIVER_CHAT |  | 1 |
| APT1014A | SHP1014 | PENDING_CONFIRMATION | DRIVER_CHAT |  | 1 |
| APT1016A | SHP1016 | CANCELLED | PLANNER |  | 1 |

## A11 — Same truck or driver is committed to two trips whose time windows overlap

Severity: **critical** · Category: assignment · Result: reproduced

Rows: VEH001: SHP1001 at Jaipur until gate-out 08:50 vs SHP1017 departed Neemrana 08:15; VEH003: SHP1003 at Jaipur gate 08:20 vs SHP1018 departs Bhiwadi 08:00; VEH015/DRV006: SHP1006 inbound to Jaipur vs SHP1021 departs Noida 10:00; DRV007 drives SHP1007 and SHP1016 simultaneously

Operational impact: Assignment data is not physically consistent. Driver-to-trip resolution cannot rely on 'one driver, one active trip'; SHP1017's 12:45 ETA and SHP1018's whole trip are doubtful. DRV006 (THR001) silently has a second assignment, so THR001 is only unambiguous because the thread already carries shipment_id.

<details><summary>SQL</summary>

```sql
WITH trip AS (
  SELECT s.shipment_id, s.driver_id, s.vehicle_id, s.current_status,
         COALESCE(s.actual_departure_ts, s.planned_departure_ts) AS trip_start,
         COALESCE(fc.gate_out_ts, strftime('%Y-%m-%dT%H:%M:%S+05:30', substr(COALESCE(s.latest_eta_ts, s.original_eta_ts),1,19), '+' || (s.expected_unload_min) || ' minutes')) AS trip_end
  FROM shipments s LEFT JOIN facility_checkins fc USING (shipment_id)
  WHERE s.current_status <> 'CANCELLED')
SELECT CASE WHEN a.vehicle_id = b.vehicle_id THEN 'vehicle ' || a.vehicle_id ELSE 'driver ' || a.driver_id END AS shared,
       a.shipment_id AS trip_a, a.current_status AS a_status, substr(a.trip_start,6,11) AS a_start, substr(a.trip_end,12,5) AS a_end,
       b.shipment_id AS trip_b, b.current_status AS b_status, substr(b.trip_start,12,5) AS b_start
FROM trip a JOIN trip b ON a.shipment_id < b.shipment_id
 AND (a.vehicle_id = b.vehicle_id OR a.driver_id = b.driver_id)
 AND a.trip_start < b.trip_end AND b.trip_start < a.trip_end
ORDER BY a.shipment_id
```
</details>

| shared | trip_a | a_status | a_start | a_end | trip_b | b_status | b_start |
|---|---|---|---|---|---|---|---|
| vehicle VEH001 | SHP1001 | COMPLETED | 08-04T04:45 | 08:50 | SHP1017 | IN_TRANSIT | 08:15 |
| vehicle VEH003 | SHP1003 | WAITING | 08-04T05:05 | 09:05 | SHP1018 | ASSIGNED | 08:00 |
| vehicle VEH015 | SHP1006 | IN_TRANSIT | 08-04T04:20 | 12:05 | SHP1021 | ASSIGNED | 10:00 |
| driver DRV007 | SHP1007 | IN_TRANSIT | 08-04T06:10 | 10:50 | SHP1016 | IN_TRANSIT | 18:20 |

## A12 — Confirmed bookings the truck can no longer reach remain CONFIRMED

Severity: **high** · Category: commitment · Result: reproduced

Rows: APT1006 (SHP1006 slot 10:00-11:00, ETA 11:20); APT1015A (SHP1015 slot 17:00-18:00, ETA 18:30)

Operational impact: The 'current appointment' is stale the moment the ETA is recorded. Our policy keeps it (decision 6: retain until replacement commits or authorised release) but marks it AT_RISK so neither driver nor coordinator reads it as a working promise.

<details><summary>SQL</summary>

```sql
SELECT a.appointment_id, a.shipment_id, a.appointment_status, substr(sl.slot_start_ts,12,5) AS slot_start,
       substr(sl.slot_end_ts,12,5) AS slot_end, substr(v.effective_eta_ts,12,5) AS eta, v.eta_source
FROM appointments a JOIN appointment_slots sl USING (slot_id) JOIN v_latest_eta v USING (shipment_id)
LEFT JOIN facility_checkins fc USING (shipment_id)
WHERE a.appointment_status = 'CONFIRMED' AND fc.gate_in_ts IS NULL AND v.effective_eta_ts >= sl.slot_end_ts
```
</details>

| appointment_id | shipment_id | appointment_status | slot_start | slot_end | eta | eta_source |
|---|---|---|---|---|---|---|
| APT1006 | SHP1006 | CONFIRMED | 10:00 | 11:00 | 11:20 | DRIVER_DECLARED |
| APT1015A | SHP1015 | CONFIRMED | 17:00 | 18:00 | 18:30 | DRIVER_DECLARED |

## A13 — Pending requests were created on unclarified or infeasible inputs

Severity: **high** · Category: commitment · Result: reproduced

Rows: APT1013A booked 09:32 on LOW-confidence ETA while THR003 is WAITING_FOR_DRIVER for clarification; APT1014A requests D1 11:00 for a truck arriving 11:25 that is 1,000 kg over D1's limit and needs 75 min

Operational impact: Capacity was claimed before the facts that decide feasibility were known. In our lifecycle a request requires a validated ETA and a full feasibility pass; ambiguity blocks the command, not just the wording.

<details><summary>SQL</summary>

```sql
SELECT a.appointment_id, a.shipment_id, a.booked_at, d.dock_code, substr(sl.slot_start_ts,12,5) AS slot_start,
       substr(v.effective_eta_ts,12,5) AS eta, v.eta_confidence, t.thread_id, t.thread_status,
       CASE WHEN v.effective_eta_ts > sl.slot_start_ts THEN 'ETA after slot start' ELSE '' END AS timing,
       CASE WHEN s.load_weight_kg > d.max_vehicle_weight_kg THEN 'over weight limit' ELSE '' END AS weight
FROM appointments a JOIN appointment_slots sl USING (slot_id) JOIN docks d ON d.dock_id = sl.dock_id
JOIN shipments s USING (shipment_id) JOIN v_latest_eta v USING (shipment_id)
LEFT JOIN chat_threads t ON t.shipment_id = a.shipment_id
WHERE a.appointment_status = 'PENDING_CONFIRMATION'
```
</details>

| appointment_id | shipment_id | booked_at | dock_code | slot_start | eta | eta_confidence | thread_id | thread_status | timing | weight |
|---|---|---|---|---|---|---|---|---|---|---|
| APT1013A | SHP1013 | 2026-08-04T09:32:00+05:30 | D2 | 11:00 | 11:00 | LOW | THR003 | WAITING_FOR_DRIVER |  |  |
| APT1014A | SHP1014 | 2026-08-04T09:52:00+05:30 | D1 | 11:00 | 11:25 | HIGH | THR004 | WAITING_FOR_WAREHOUSE | ETA after slot start | over weight limit |

## A14 — Warehouse messages failed, queued or went unanswered; none confirms anything

Severity: **high** · Category: communication · Result: reproduced

Rows: OM004 FAILED to night.shift@setuhaul.example (not a facility contact); OM002 QUEUED; OM001 SENT, 0 replies; 0 rows REPLIED; CON005 (GGN night coordinator) email NULL; no Jaipur night-shift contact exists

Operational impact: A sent email is an attempt, not an acceptance (APT1014A is still pending after OM001 was SENT). The SHP1015 escalation reached nobody. The outbox must track delivery and a separately-authenticated reply; a failed delivery re-routes the case to an owner instead of being treated as notified.

<details><summary>SQL</summary>

```sql
SELECT om.operational_message_id, om.shipment_id, om.appointment_id, om.channel, om.recipient_address, om.delivery_status,
       a.appointment_status,
       (SELECT COUNT(*) FROM facility_contacts c WHERE c.email = om.recipient_address) AS recipient_in_contacts,
       (SELECT COUNT(*) FROM operational_messages r WHERE r.reply_to_message_id = om.operational_message_id) AS replies
FROM operational_messages om LEFT JOIN appointments a USING (appointment_id)
ORDER BY om.operational_message_id
```
</details>

| operational_message_id | shipment_id | appointment_id | channel | recipient_address | delivery_status | appointment_status | recipient_in_contacts | replies |
|---|---|---|---|---|---|---|---|---|
| OM001 | SHP1014 | APT1014A | EMAIL | neha.bansal@setuhaul.example | SENT | PENDING_CONFIRMATION | 1 | 0 |
| OM002 | SHP1013 | APT1013A | EMAIL | neha.bansal@setuhaul.example | QUEUED | PENDING_CONFIRMATION | 1 | 0 |
| OM003 | SHP1005 | APT1005 | EMAIL | anita.joshi@setuhaul.example | DELIVERED | CONFIRMED | 1 | 0 |
| OM004 | SHP1015 | APT1015A | EMAIL | night.shift@setuhaul.example | FAILED | CONFIRMED | 0 | 0 |
| OM005 | SHP1019 | APT1019 | SMS | +91-9000010008 | DELIVERED | CANCELLED | 0 | 0 |

## A15 — A messaging retry created a second message, thread and exception for SHP1006

Severity: **medium** · Category: duplicates · Result: reproduced

Rows: MSG001/wa-9001 (THR001, EXC001) vs MSG015/wa-9009 (THR009, EXC009), 62 s apart, both threads OPEN, identical dedupe_key 'DRV006-SHP1006-20260804-0934'

Operational impact: Transport IDs differ, so idempotency on external_message_id would not catch it; dedupe_key has no unique constraint. We dedupe semantically (driver + shipment + same intent/ETA within a window) and keep the retry visible as DUPLICATE; a later genuine ETA revision is still a new event.

<details><summary>SQL</summary>

```sql
SELECT m1.chat_message_id AS original, m2.chat_message_id AS retry, m1.external_message_id AS ext1, m2.external_message_id AS ext2,
       (strftime('%s', substr(m2.message_ts,1,19)) - strftime('%s', substr(m1.message_ts,1,19))) AS seconds_apart, m1.thread_id AS thread1, m2.thread_id AS thread2,
       t1.thread_status AS t1_status, t2.thread_status AS t2_status, m2.is_duplicate,
       x1.exception_id AS exc1, x2.exception_id AS exc2, x1.dedupe_key = x2.dedupe_key AS same_dedupe_key
FROM chat_messages m1
JOIN chat_messages m2 ON m1.message_text = m2.message_text AND m1.sender_reference = m2.sender_reference AND m1.chat_message_id < m2.chat_message_id
JOIN chat_threads t1 ON t1.thread_id = m1.thread_id JOIN chat_threads t2 ON t2.thread_id = m2.thread_id
LEFT JOIN driver_exceptions x1 ON x1.thread_id = m1.thread_id LEFT JOIN driver_exceptions x2 ON x2.thread_id = m2.thread_id
```
</details>

| original | retry | ext1 | ext2 | seconds_apart | thread1 | thread2 | t1_status | t2_status | is_duplicate | exc1 | exc2 | same_dedupe_key |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| MSG001 | MSG015 | wa-9001 | wa-9009 | 62 | THR001 | THR009 | OPEN | OPEN | 1 | EXC001 | EXC009 | 1 |

## A16 — Exception fields are filled before the agent has the answer

Severity: **low** · Category: structuring · Result: reproduced

Rows: EXC002 latest_acceptable 13:30 stored while MSG004 still asks whether 1:30 is gate-out or unloading start

Operational impact: A latest-finish constraint with unresolved meaning was recorded as fact. We store driver constraints with a 'meaning' field (GATE_OUT / UNLOAD_END / UNLOAD_START / UNKNOWN); UNKNOWN blocks commitment but not browsing.

<details><summary>SQL</summary>

```sql
SELECT x.exception_id, x.shipment_id, x.latest_acceptable_ts, t.thread_status, m.chat_message_id, m.parsed_intent, m.message_text
FROM driver_exceptions x JOIN chat_threads t USING (thread_id)
JOIN chat_messages m ON m.thread_id = x.thread_id AND m.sender_type = 'AGENT' AND m.parsed_intent = 'ASK_MISSING_CONSTRAINT'
WHERE x.latest_acceptable_ts IS NOT NULL
```
</details>

| exception_id | shipment_id | latest_acceptable_ts | thread_status | chat_message_id | parsed_intent | message_text |
|---|---|---|---|---|---|---|
| EXC002 | SHP1012 | 2026-08-04T13:30:00+05:30 | WAITING_FOR_DRIVER | MSG004 | ASK_MISSING_CONSTRAINT | Understood. Should 1:30 PM be treated as the latest gate-out time or the latest unloading start time? |

## A17 — Unload overrun is recorded as a dock event with a contradictory reason and no occupancy

Severity: **medium** · Category: operational-state · Result: reproduced

Rows: SHP1002 in D2 since 08:05, unload 08:08 +70 min = 09:18, last update 09:10; DEVT003 says 'overrun from prior shift' though SHP1002 started this shift; APT1004 (SHP1004) holds D2 09:00

Operational impact: There is no actual-occupancy record. A truck in progress must be fixed work with conservative end = max(expected end, now + buffer) until unload_end is observed; the next booking on D2 inherits the delay.

<details><summary>SQL</summary>

```sql
SELECT fc.shipment_id, fc.queue_state, substr(fc.unload_start_ts,12,5) AS unload_start, s.expected_unload_min,
       substr(strftime('%Y-%m-%dT%H:%M:%S+05:30', substr(fc.unload_start_ts,1,19), '+' || (s.expected_unload_min) || ' minutes'),12,5) AS expected_end,
       substr(fc.updated_at,12,5) AS last_update, e.dock_event_id, e.reason,
       nxt.appointment_id AS next_booking, n.shipment_id AS next_shipment, substr(nsl.slot_start_ts,12,5) AS next_start
FROM facility_checkins fc JOIN shipments s USING (shipment_id)
JOIN dock_status_events e ON e.dock_id = fc.actual_dock_id AND e.event_type = 'CAPACITY_REDUCTION'
JOIN appointment_slots nsl ON nsl.dock_id = fc.actual_dock_id AND nsl.slot_start_ts = '2026-08-04T09:00:00+05:30'
JOIN appointments nxt ON nxt.slot_id = nsl.slot_id AND nxt.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
JOIN shipments n ON n.shipment_id = nxt.shipment_id
WHERE fc.queue_state = 'IN_DOCK'
```
</details>

| shipment_id | queue_state | unload_start | expected_unload_min | expected_end | last_update | dock_event_id | reason | next_booking | next_shipment | next_start |
|---|---|---|---|---|---|---|---|---|---|---|
| SHP1002 | IN_DOCK | 08:08 | 70 | 09:18 | 09:10 | DEVT003 | Unload overrun from prior shift reduced turnover speed | APT1004 | SHP1004 | 09:00 |

## A18 — Facility hours, slot grids and local rules disagree or live in two places

Severity: **medium** · Category: rules · Result: reproduced

Rows: JAI opens 06:00 but first slot 08:00; 5 JAI slots start exactly 21:00 (SLOT-JAI-014/028/042/056/070) at the RULE005 boundary; GGN open 07:00-21:00, slots 09:00-18:00, no last-start rule; grace stored in facilities.checkin_grace_min and again in RULE002/RULE006

Operational impact: Whether a 21:00 start is 'after 21:00' changes SHP1015's options. Jaipur's last-start rule and no-show grace must not leak to Gurugram. We read rules per facility, treat 21:00 as permitted (start <= 21:00) pending confirmation, and flag the duplicated grace value.

<details><summary>SQL</summary>

```sql
SELECT f.facility_id, f.open_time, f.close_time,
       MIN(substr(sl.slot_start_ts,12,5)) AS first_slot, MAX(substr(sl.slot_end_ts,12,5)) AS last_slot_end,
       f.checkin_grace_min,
       (SELECT rule_value FROM facility_rules r WHERE r.facility_id = f.facility_id AND r.rule_type = 'NO_SHOW_GRACE_MIN') AS no_show_rule,
       (SELECT rule_value FROM facility_rules r WHERE r.facility_id = f.facility_id AND r.rule_type = 'LAST_NEW_START_TIME') AS last_start_rule,
       SUM(substr(sl.slot_start_ts,12,5) >= '21:00') AS slots_starting_at_or_after_2100,
       SUM(sl.slot_end_ts > substr(sl.slot_start_ts,1,11) || f.close_time || ':00+05:30') AS slots_ending_after_close
FROM facilities f JOIN appointment_slots sl USING (facility_id)
GROUP BY f.facility_id ORDER BY f.facility_id
```
</details>

| facility_id | open_time | close_time | first_slot | last_slot_end | checkin_grace_min | no_show_rule | last_start_rule | slots_starting_at_or_after_2100 | slots_ending_after_close |
|---|---|---|---|---|---|---|---|---|---|
| FAC-GGN-01 | 07:00 | 21:00 | 09:00 | 18:00 | 20 | 20 |  | 0 | 0 |
| FAC-JAI-01 | 06:00 | 22:00 | 08:00 | 22:00 | 30 | 30 | 21:00 | 5 | 0 |

## A19 — Live shipments without any current booking

Severity: **medium** · Category: coverage · Result: reproduced

Rows: SHP1012, SHP1016 (cancelled, no replacement); SHP1018 (NO_SHOW while shipment still ASSIGNED, never departed); SHP1021 (only Gurugram shipment, no appointment ever)

Operational impact: These trucks hold no capacity, so a scheduler that only reads appointments will under-count demand. SHP1018 shows a shipment status that contradicts its appointment status.

<details><summary>SQL</summary>

```sql
SELECT s.shipment_id, s.current_status, s.destination_facility_id,
       (SELECT GROUP_CONCAT(a.appointment_id || ':' || a.appointment_status) FROM appointments a WHERE a.shipment_id = s.shipment_id) AS history
FROM shipments s
WHERE s.current_status NOT IN ('CANCELLED','COMPLETED')
  AND NOT EXISTS (SELECT 1 FROM appointments a WHERE a.shipment_id = s.shipment_id AND a.is_current = 1 AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS'))
```
</details>

| shipment_id | current_status | destination_facility_id | history |
|---|---|---|---|
| SHP1012 | IN_TRANSIT | FAC-JAI-01 | APT1012A:CANCELLED |
| SHP1016 | IN_TRANSIT | FAC-JAI-01 | APT1016A:CANCELLED |
| SHP1018 | ASSIGNED | FAC-JAI-01 | APT1018:NO_SHOW |
| SHP1021 | ASSIGNED | FAC-GGN-01 |  |

## A20 — Priority codes sort lexically, so the guide's starter query 4 would rank CRITICAL last on a tie

Severity: **low** · Category: query-semantics · Result: reproduced

Rows: DESC text order = NORMAL, LOW, HIGH, CRITICAL

Operational impact: Any ORDER BY priority_code must map to an explicit rank (CRITICAL=4 ... LOW=1). In the seed the ETA sort key never ties, so the bug is latent - exactly the kind that surfaces in a disruption spike.

<details><summary>SQL</summary>

```sql
SELECT DISTINCT priority_code FROM shipments ORDER BY priority_code DESC
```
</details>

| priority_code |
|---|
| NORMAL |
| LOW |
| HIGH |
| CRITICAL |

## A21 — Seed volume versus the brief's operating profile

Severity: **info** · Category: scale · Result: reproduced

Rows: 2 facilities / 9 docks / 21 shipments / 20 appointment rows (13 active) / 11 unique driver messages / peak 8 in 30 min (09:19-09:44)

Operational impact: The seed is ~7% of a day's loads and peaks at 8 driver messages per 30 min against a 20-35 spike. Integrity and load tests therefore need a tagged synthetic fixture (10+ contenders); no seed result can be read as a throughput claim.

<details><summary>SQL</summary>

```sql
SELECT 'facilities' AS measure, (SELECT COUNT(*) FROM facilities) AS seed, '6' AS brief
UNION ALL SELECT 'dock doors', (SELECT COUNT(*) FROM docks), '32'
UNION ALL SELECT 'loads on 4 Aug', (SELECT COUNT(*) FROM shipments), '280-360 per day'
UNION ALL SELECT 'appointment rows (any status)', (SELECT COUNT(*) FROM appointments), '190-240 per day'
UNION ALL SELECT 'active appointments', (SELECT COUNT(*) FROM appointments WHERE appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')), '-'
UNION ALL SELECT 'driver messages (non-duplicate)', (SELECT COUNT(*) FROM chat_messages WHERE sender_type = 'DRIVER' AND is_duplicate = 0), '15-25 exception msgs/day'
UNION ALL SELECT 'peak driver msgs in any 30 min', (SELECT MAX(n) FROM (SELECT (SELECT COUNT(*) FROM chat_messages m2 WHERE m2.sender_type = 'DRIVER'
          AND m2.message_ts >= m1.message_ts AND m2.message_ts < strftime('%Y-%m-%dT%H:%M:%S+05:30', substr(m1.message_ts,1,19), '+' || (30) || ' minutes')) AS n
          FROM chat_messages m1 WHERE m1.sender_type = 'DRIVER')), '20-35 in a spike'
UNION ALL SELECT 'live GPS feeds', 0, '0'
```
</details>

| measure | seed | brief |
|---|---|---|
| facilities | 2 | 6 |
| dock doors | 9 | 32 |
| loads on 4 Aug | 21 | 280-360 per day |
| appointment rows (any status) | 20 | 190-240 per day |
| active appointments | 14 | - |
| driver messages (non-duplicate) | 11 | 15-25 exception msgs/day |
| peak driver msgs in any 30 min | 8 | 20-35 in a spike |
| live GPS feeds | 0 | 0 |

## A22 — The two partial unique indexes accept physically conflicting bookings

Severity: **critical** · Category: constraint-gaps · Result: reproduced

Rows: probes run on an in-memory copy inside a rolled-back savepoint

Operational impact: The indexes protect a slot ID and a (shipment, is_current) pair. They do not protect a dock-time interval, block status, compatibility, facility match, shipment state or a status/flag mismatch. Runtime integrity needs an interval exclusion constraint per dock (Postgres EXCLUDE USING gist on tstzrange) plus service-layer validation.

<details><summary>SQL</summary>

```sql
INSERT INTO appointment_slots VALUES('PROBE-SLOT-1','FAC-JAI-01','DOCK-JAI-D1','2026-08-04T11:30:00+05:30','2026-08-04T12:30:00+05:30','OPEN',NULL,'2026-08-04T10:00:00+05:30')
INSERT INTO appointments VALUES('PROBE-A1','SHP1012','PROBE-SLOT-1','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')
INSERT INTO appointments VALUES('PROBE-A2','SHP1006','SLOT-JAI-048','CONFIRMED','DRIVER_CHAT',0,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')
INSERT INTO appointments VALUES('PROBE-A3','SHP1016','SLOT-JAI-031','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')
INSERT INTO appointments VALUES('PROBE-A4','SHP1016','SLOT-JAI-006','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')
INSERT INTO appointments VALUES('PROBE-A5','SHP1021','SLOT-JAI-034','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')
INSERT INTO appointments VALUES('PROBE-A6','SHP1019','SLOT-JAI-035','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')
INSERT INTO appointments VALUES('PROBE-A7','SHP1012','SLOT-JAI-045','PENDING_CONFIRMATION','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')
```
</details>

| probe | accepted | error |
|---|---|---|
| Overlapping slot with a different ID on D1 (11:30-12:30) booked for SHP1012 while APT1014A holds D1 11:00-12:00 | True |  |
| Second CONFIRMED booking for SHP1006 written with is_current = 0 (escapes the per-shipment index) | True |  |
| Booking on a BLOCKED slot (SLOT-JAI-031, D3 breakdown) | True |  |
| 31 t HEAVY load SHP1016 on standard 20 t dock D1 (SLOT-JAI-006) | True |  |
| Gurugram shipment SHP1021 booked onto a Jaipur slot | True |  |
| Booking for a CANCELLED shipment (SHP1019) | True |  |
| Control: a second ACTIVE booking on the same slot ID (SLOT-JAI-045) IS rejected | False | UNIQUE constraint failed: appointments.slot_id |

## C01 — SHP1006: confirmed 10:00-11:00, revised ETA 11:20, wants after noon, duplicate THR001/THR009

Result: reproduced

<details><summary>SQL</summary>

```sql
SELECT s.shipment_id, s.priority_code, s.expected_unload_min, s.load_weight_kg, a.appointment_id, a.appointment_status,
       d.dock_code, substr(sl.slot_start_ts,12,5) || '-' || substr(sl.slot_end_ts,12,5) AS window,
       (SELECT GROUP_CONCAT(eta_update_id || '@' || substr(created_at,12,5) || '=' || substr(declared_eta_ts,12,5) || '/' || confidence_code, ', ')
          FROM (SELECT * FROM eta_updates WHERE shipment_id = s.shipment_id ORDER BY created_at)) AS eta_history,
       (SELECT substr(earliest_acceptable_ts,12,5) FROM driver_exceptions WHERE exception_id = 'EXC001') AS earliest_acceptable,
       (SELECT GROUP_CONCAT(thread_id || ':' || thread_status) FROM chat_threads WHERE shipment_id = s.shipment_id) AS threads
FROM shipments s JOIN appointments a ON a.shipment_id = s.shipment_id AND a.is_current = 1 AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
JOIN appointment_slots sl USING (slot_id) JOIN docks d ON d.dock_id = sl.dock_id
WHERE s.shipment_id = 'SHP1006'
```
</details>

| shipment_id | priority_code | expected_unload_min | load_weight_kg | appointment_id | appointment_status | dock_code | window | eta_history | earliest_acceptable | threads |
|---|---|---|---|---|---|---|---|---|---|---|
| SHP1006 | HIGH | 45 | 7800 | APT1006 | CONFIRMED | D4 | 10:00-11:00 | ETA005@08:50=10:50/MEDIUM, ETA006@09:35=11:20/HIGH | 12:00 | THR001:OPEN,THR009:OPEN |

## C02 — SHP1014: pending D1 11:00-12:00, ETA 11:25, 75-min unload, 21,000 kg vs 20,000 kg

Result: reproduced

<details><summary>SQL</summary>

```sql
SELECT s.shipment_id, s.priority_code, a.appointment_id, a.appointment_status, d.dock_code,
       substr(sl.slot_start_ts,12,5) || '-' || substr(sl.slot_end_ts,12,5) AS window, substr(v.effective_eta_ts,12,5) AS eta,
       s.expected_unload_min, s.load_weight_kg, d.max_vehicle_weight_kg
FROM shipments s JOIN appointments a USING (shipment_id) JOIN appointment_slots sl USING (slot_id)
JOIN docks d ON d.dock_id = sl.dock_id JOIN v_latest_eta v USING (shipment_id)
WHERE s.shipment_id = 'SHP1014'
```
</details>

| shipment_id | priority_code | appointment_id | appointment_status | dock_code | window | eta | expected_unload_min | load_weight_kg | max_vehicle_weight_kg |
|---|---|---|---|---|---|---|---|---|---|
| SHP1014 | CRITICAL | APT1014A | PENDING_CONFIRMATION | D1 | 11:00-12:00 | 11:25 | 75 | 21000 | 20000 |

## C03 — SHP1005: confirmed D3 window intersects breakdown from 09:15

Result: reproduced

<details><summary>SQL</summary>

```sql
SELECT a.appointment_id, a.appointment_status, d.dock_code, substr(sl.slot_start_ts,12,5) || '-' || substr(sl.slot_end_ts,12,5) AS window,
       e.dock_event_id, e.event_type, substr(e.event_start_ts,12,5) || '-' || substr(e.event_end_ts,12,5) AS event_window,
       fc.queue_state, substr(fc.gate_in_ts,12,5) AS gate_in
FROM appointments a JOIN appointment_slots sl USING (slot_id) JOIN docks d ON d.dock_id = sl.dock_id
JOIN dock_status_events e ON e.dock_id = sl.dock_id AND e.event_start_ts < sl.slot_end_ts AND COALESCE(e.event_end_ts,'9999') > sl.slot_start_ts
JOIN facility_checkins fc ON fc.shipment_id = a.shipment_id
WHERE a.shipment_id = 'SHP1005'
```
</details>

| appointment_id | appointment_status | dock_code | window | dock_event_id | event_type | event_window | queue_state | gate_in |
|---|---|---|---|---|---|---|---|---|
| APT1005 | CONFIRMED | D3 | 09:00-10:00 | DEVT001 | BREAKDOWN | 09:15-13:00 | WAITING_DOCK_UNAVAILABLE | 09:05 |

## C04 — SHP1015: reefer arriving 18:30, D5 maintenance to close, OM004 failed

Result: reproduced

<details><summary>SQL</summary>

```sql
SELECT s.shipment_id, s.temperature_control_required, substr(v.effective_eta_ts,12,5) AS eta,
       (SELECT COUNT(*) FROM docks WHERE facility_id = 'FAC-JAI-01' AND supports_refrigerated = 1) AS jaipur_reefer_docks,
       (SELECT substr(event_start_ts,12,5) || '-' || substr(event_end_ts,12,5) FROM dock_status_events WHERE dock_event_id = 'DEVT002') AS maintenance,
       (SELECT close_time FROM facilities WHERE facility_id = 'FAC-JAI-01') AS close_time,
       (SELECT COUNT(*) FROM v_slot_availability WHERE facility_id = 'FAC-JAI-01' AND dock_type = 'REEFER'
          AND availability_status = 'AVAILABLE' AND slot_start_ts >= v.effective_eta_ts) AS reefer_slots_after_eta,
       (SELECT delivery_status FROM operational_messages WHERE operational_message_id = 'OM004') AS om004,
       (SELECT thread_status FROM chat_threads WHERE thread_id = 'THR005') AS thr005
FROM shipments s JOIN v_latest_eta v USING (shipment_id) WHERE s.shipment_id = 'SHP1015'
```
</details>

| shipment_id | temperature_control_required | eta | jaipur_reefer_docks | maintenance | close_time | reefer_slots_after_eta | om004 | thr005 |
|---|---|---|---|---|---|---|---|---|
| SHP1015 | 1 | 18:30 | 1 | 18:00-22:00 | 22:00 | 0 | FAILED | ESCALATED |

## C05 — THR010 / DRV004: two eligible trips, one already at the gate

Result: reproduced

<details><summary>SQL</summary>

```sql
SELECT t.thread_id, t.shipment_id AS thread_shipment, s.shipment_id AS candidate, s.order_reference, s.current_status,
       substr(fc.gate_in_ts,12,5) AS gate_in, substr(s.original_eta_ts,12,5) AS planned_eta, a.appointment_id, a.appointment_status
FROM chat_threads t JOIN shipments s ON s.driver_id = t.driver_id
LEFT JOIN facility_checkins fc ON fc.shipment_id = s.shipment_id
LEFT JOIN appointments a ON a.shipment_id = s.shipment_id AND a.is_current = 1
WHERE t.thread_id = 'THR010' AND s.current_status NOT IN ('CANCELLED','COMPLETED')
ORDER BY s.original_eta_ts
```
</details>

| thread_id | thread_shipment | candidate | order_reference | current_status | gate_in | planned_eta | appointment_id | appointment_status |
|---|---|---|---|---|---|---|---|---|
| THR010 |  | SHP1004 | ORD-260804-004 | WAITING | 09:25 | 08:45 | APT1004 | CONFIRMED |
| THR010 |  | SHP1020 | ORD-260804-020 | ASSIGNED |  | 18:00 | APT1020 | CONFIRMED |

## C06 — THR012 / SHP1019: closed trip, cancelled appointment

Result: reproduced

<details><summary>SQL</summary>

```sql
SELECT t.thread_id, t.thread_status, s.shipment_id, s.current_status, a.appointment_id, a.appointment_status, a.cancellation_reason
FROM chat_threads t JOIN shipments s USING (shipment_id) JOIN appointments a ON a.shipment_id = s.shipment_id
WHERE t.thread_id = 'THR012'
```
</details>

| thread_id | thread_status | shipment_id | current_status | appointment_id | appointment_status | cancellation_reason |
|---|---|---|---|---|---|---|
| THR012 | CLOSED | SHP1019 | CANCELLED | APT1019 | CANCELLED | Shipment cancelled |

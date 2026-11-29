"""Query-backed data audit of the SetuHaul snapshot.

Each finding is executable: SQL, the asserted result (so a changed seed fails
loudly), the row IDs it implicates and the operational impact.

expect forms:
  {"rows": n}                      exact row count
  {"min_rows": n}                  at least n rows
  {"set": {"col": [...]} }         the distinct values of col equal this set
  {"rows_where": ...}              not used; keep checks simple

Probes (kind == "probe") run DML against an in-memory copy inside a savepoint
and report whether SQLite accepted each statement. The source DB is opened
read-only and is never written.
"""

ACTIVE = "('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')"
# naive local wall-clock arithmetic is safe: every timestamp carries +05:30 (A00 asserts this)
EPOCH = "strftime('%s', substr({c},1,19))"
PLUS_MIN = "strftime('%Y-%m-%dT%H:%M:%S+05:30', substr({c},1,19), '+' || ({m}) || ' minutes')"

CHECKS = [
    # ------------------------------------------------------------------ foundation
    {
        "id": "A00", "severity": "info", "category": "time",
        "title": "Every timestamp carries the +05:30 offset, so lexical comparison equals time order",
        "sql": """
SELECT 'appointment_slots' t, COUNT(*) bad FROM appointment_slots WHERE slot_start_ts NOT LIKE '____-__-__T__:__:__+05:30' OR slot_end_ts NOT LIKE '____-__-__T__:__:__+05:30'
UNION ALL SELECT 'appointments', COUNT(*) FROM appointments WHERE booked_at NOT LIKE '%+05:30' OR updated_at NOT LIKE '%+05:30'
UNION ALL SELECT 'shipments', COUNT(*) FROM shipments WHERE original_eta_ts NOT LIKE '%+05:30' OR COALESCE(latest_eta_ts,'+05:30') NOT LIKE '%+05:30'
UNION ALL SELECT 'eta_updates', COUNT(*) FROM eta_updates WHERE declared_eta_ts NOT LIKE '%+05:30' OR created_at NOT LIKE '%+05:30'
UNION ALL SELECT 'chat_messages', COUNT(*) FROM chat_messages WHERE message_ts NOT LIKE '%+05:30'
UNION ALL SELECT 'facility_rules(date-only)', COUNT(*) FROM facility_rules WHERE effective_from NOT LIKE '%T%'""",
        "expect": {"rows": 6},
        "row_ids": "facility_rules.effective_from = '2026-01-01' (6 rows, date only, no zone)",
        "impact": "Safe to compare stored timestamps as text today. The importer must still parse to timestamptz; a single row without the offset would silently mis-sort. Rule effective dates have no zone and are interpreted in the facility timezone (assumption).",
    },
    {
        "id": "A01", "severity": "high", "category": "time",
        "title": "The snapshot has no single as-of instant: rows were last written between 07:10 and 16:30",
        "sql": f"""
WITH asof AS (
  SELECT MAX(t) AS max_write FROM (
    SELECT updated_at t FROM appointments UNION ALL SELECT updated_at FROM shipments
    UNION ALL SELECT message_ts FROM chat_messages UNION ALL SELECT created_at FROM eta_updates))
SELECT s.shipment_id, s.current_status, v.effective_eta_ts, s.updated_at AS shipment_last_write,
       a.appointment_id, a.appointment_status, sl.slot_end_ts, asof.max_write
FROM shipments s
JOIN v_latest_eta v USING (shipment_id)
LEFT JOIN appointments a ON a.shipment_id = s.shipment_id AND a.is_current = 1 AND a.appointment_status IN {ACTIVE}
LEFT JOIN appointment_slots sl ON sl.slot_id = a.slot_id
CROSS JOIN asof
WHERE s.current_status IN ('IN_TRANSIT','WAITING','IN_DOCK')
  AND {EPOCH.format(c='asof.max_write')} - {EPOCH.format(c='v.effective_eta_ts')} > 3*3600
ORDER BY v.effective_eta_ts""",
        "expect": {"set": {"shipment_id": ["SHP1002", "SHP1003", "SHP1004", "SHP1005", "SHP1006", "SHP1007",
                                           "SHP1009", "SHP1010", "SHP1011", "SHP1012", "SHP1013", "SHP1014", "SHP1016", "SHP1017"]}},
        "row_ids": "max write 16:30 (APT1015A, SHP1015); 14 shipments still IN_TRANSIT/WAITING/IN_DOCK more than 3 h after their own ETA",
        "impact": "Reading the snapshot 'as of 16:30' would claim SHP1002 has been unloading for 8 h and SHP1006 is still on the road. Replays must inject a clock and derive a per-scenario fixture from rows knowable at that time; the morning wave (~09:15-10:15) and the reefer case (16:24) cannot share one clock.",
    },
    # ------------------------------------------------------------------ ETA provenance
    {
        "id": "A02", "severity": "high", "category": "eta-provenance",
        "title": "v_latest_eta labels a changed latest_eta_ts as ORIGINAL_PLAN with HIGH confidence",
        "sql": """
SELECT v.shipment_id, s.original_eta_ts, s.latest_eta_ts, v.effective_eta_ts, v.eta_source, v.eta_confidence,
       (SELECT COUNT(*) FROM eta_updates e WHERE e.shipment_id = s.shipment_id) AS eta_update_rows
FROM v_latest_eta v JOIN shipments s USING (shipment_id)
WHERE v.eta_source = 'ORIGINAL_PLAN' AND s.latest_eta_ts IS NOT s.original_eta_ts""",
        "expect": {"set": {"shipment_id": ["SHP1002", "SHP1009", "SHP1010", "SHP1011"]}},
        "row_ids": "SHP1002 07:55->07:58, SHP1009 10:45->10:50, SHP1010 10:50->10:55, SHP1011 10:40->10:45; none has an eta_updates row",
        "impact": "The COALESCE fallback reports a value that is not the original plan, from an unknown source, as plan-sourced and high-confidence. SHP1009 is the CRITICAL commitment on D4 11:00; its 10:50 value has no recorded author. Our ETA resolver must label this 'shipment.latest_eta_ts (source unrecorded)'.",
    },
    {
        "id": "A03", "severity": "medium", "category": "eta-provenance",
        "title": "Driver hedges are stored as precise, sometimes HIGH-confidence, point ETAs",
        "sql": """
SELECT e.eta_update_id, e.shipment_id, e.declared_eta_ts, e.confidence_code, e.note, m.chat_message_id, m.message_text
FROM eta_updates e
LEFT JOIN chat_threads t ON t.shipment_id = e.shipment_id
LEFT JOIN chat_messages m ON m.thread_id = t.thread_id AND m.sender_type = 'DRIVER' AND m.is_duplicate = 0
                         AND m.extracted_eta_ts = e.declared_eta_ts
WHERE (e.confidence_code = 'HIGH' AND (m.message_text LIKE '%around%' OR m.message_text LIKE '%approx%'))
   OR e.note LIKE '%between%'""",
        "expect": {"set": {"eta_update_id": ["ETA006", "ETA012"]}},
        "row_ids": "ETA006 'Reaching around 11:20' -> HIGH; ETA012 'between 12:30 and 13:00' -> single 12:45 point",
        "impact": "Precision is lost at write time. A range must stay a range [12:30, 13:00] for feasibility (use the late bound for release time, the early bound for 'could arrive before slot'), and 'around' must not become HIGH.",
    },
    {
        "id": "A04", "severity": "medium", "category": "eta-provenance",
        "title": "5 of 12 driver-declared ETAs have no driver message within 10 min, and one is recorded before its message",
        "sql": f"""
SELECT e.eta_update_id, e.shipment_id, e.created_at AS recorded_at,
       (SELECT m.chat_message_id FROM chat_messages m JOIN chat_threads t USING (thread_id)
         WHERE t.shipment_id = e.shipment_id AND m.sender_type = 'DRIVER' AND m.is_duplicate = 0
           AND ABS(strftime('%s', substr(m.message_ts,1,19)) - strftime('%s', substr(e.created_at,1,19))) <= 600
         ORDER BY ABS({EPOCH.format(c='m.message_ts')} - {EPOCH.format(c='e.created_at')}) LIMIT 1) AS nearest_driver_msg,
       (SELECT ({EPOCH.format(c='e.created_at')} - {EPOCH.format(c='m.message_ts')}) / 60 FROM chat_messages m JOIN chat_threads t USING (thread_id)
         WHERE t.shipment_id = e.shipment_id AND m.sender_type = 'DRIVER' AND m.is_duplicate = 0
           AND ABS(strftime('%s', substr(m.message_ts,1,19)) - strftime('%s', substr(e.created_at,1,19))) <= 600
         ORDER BY ABS({EPOCH.format(c='m.message_ts')} - {EPOCH.format(c='e.created_at')}) LIMIT 1) AS recorded_minus_message_min
FROM eta_updates e
WHERE e.source_type = 'DRIVER_DECLARED'
ORDER BY e.eta_update_id""",
        "expect": {"rows": 12, "by_key": {"key": "eta_update_id", "rows": {
            "ETA001": {"nearest_driver_msg": None}, "ETA002": {"nearest_driver_msg": None}, "ETA003": {"nearest_driver_msg": None},
            "ETA004": {"nearest_driver_msg": None}, "ETA005": {"nearest_driver_msg": None},
            "ETA006": {"nearest_driver_msg": "MSG001", "recorded_minus_message_min": 1},
            "ETA012": {"nearest_driver_msg": "MSG018", "recorded_minus_message_min": -7}}}},
        "row_ids": "ETA001-ETA005 have no driver chat message (channel unknown); ETA012 recorded 09:55, 7 min BEFORE MSG018 (10:02) that states the same 12:45",
        "impact": "eta_updates has one timestamp (created_at). Event time, observation time and recording time are not separable, and channel is not stored. The runtime model keeps event_ts, observed_ts, recorded_ts and source_ref separately.",
    },
    {
        "id": "A05", "severity": "medium", "category": "eta-provenance",
        "title": "Observed arrival and estimate share one field; the views ignore gate-in",
        "sql": """
SELECT s.shipment_id, s.latest_eta_ts, fc.gate_in_ts, v.effective_eta_ts, v.eta_source, fc.queue_state
FROM shipments s JOIN facility_checkins fc USING (shipment_id) JOIN v_latest_eta v USING (shipment_id)
ORDER BY s.shipment_id""",
        "expect": {"rows": 5},
        "row_ids": "SHP1002 latest_eta_ts 07:58 == gate_in 07:58 (observation copied into an estimate field); SHP1004 effective ETA 09:20 while gate-in is 09:25",
        "impact": "Once a truck has gated in, the release time should come from observed presence plus a gate-to-dock allowance, not from an estimate. v_latest_eta still says SHP1004 'arrives 09:20' after it is in the yard.",
    },
    # ------------------------------------------------------------------ capacity integrity
    {
        "id": "A06", "severity": "critical", "category": "compatibility",
        "title": "Two active bookings put a load heavier than the dock's vehicle-weight limit on the dock",
        "sql": f"""
SELECT a.appointment_id, a.shipment_id, a.appointment_status, d.dock_code, s.load_weight_kg, d.max_vehicle_weight_kg,
       s.load_weight_kg - d.max_vehicle_weight_kg AS excess_kg
FROM appointments a JOIN shipments s USING (shipment_id)
JOIN appointment_slots sl USING (slot_id) JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN {ACTIVE} AND s.load_weight_kg > d.max_vehicle_weight_kg""",
        "expect": {"set": {"appointment_id": ["APT1005", "APT1014A"]}},
        "row_ids": "APT1005 SHP1005 20,500 kg on D3 (20,000); APT1014A SHP1014 21,000 kg on D1 (20,000)",
        "impact": "Cargo alone already exceeds a vehicle-weight limit, so both are conclusively infeasible regardless of tare. Nothing in the schema checks weight at booking time. For loads under a limit, gross vehicle weight is unknown (no tare data) - see U03.",
    },
    {
        "id": "A07", "severity": "critical", "category": "capacity-interval",
        "title": "Unload durations exceed their 60-minute slot and spill into the next slot on the same dock",
        "sql": f"""
WITH act AS (
  SELECT a.appointment_id, a.shipment_id, sl.dock_id, sl.slot_id, sl.slot_start_ts, sl.slot_end_ts, s.expected_unload_min,
         {PLUS_MIN.format(c='sl.slot_start_ts', m='s.expected_unload_min')} AS service_end_if_on_time
  FROM appointments a JOIN appointment_slots sl USING (slot_id) JOIN shipments s USING (shipment_id)
  WHERE a.appointment_status IN {ACTIVE})
SELECT act.appointment_id, act.shipment_id, act.slot_id, substr(act.slot_end_ts,12,5) AS slot_end,
       substr(act.service_end_if_on_time,12,5) AS service_end, nxt.slot_id AS spills_into,
       v.availability_status AS next_slot_view_status, v.appointment_id AS next_slot_appointment
FROM act
JOIN appointment_slots nxt ON nxt.dock_id = act.dock_id AND nxt.slot_start_ts >= act.slot_end_ts
                          AND nxt.slot_start_ts < act.service_end_if_on_time
JOIN v_slot_availability v ON v.slot_id = nxt.slot_id
ORDER BY act.appointment_id""",
        "expect": {"set": {"appointment_id": ["APT1002", "APT1005", "APT1009", "APT1014A"]}},
        "row_ids": "APT1002->SLOT-JAI-016 (APT1004); APT1005->SLOT-JAI-031 (blocked); APT1009 (SHP1009 CRITICAL, 75 min)->SLOT-JAI-047 shown AVAILABLE; APT1014A->SLOT-JAI-005 (APT1017 CONFIRMED)",
        "impact": "Slot-ID uniqueness is not physical exclusivity. v_slot_availability would offer D4 12:00 (SLOT-JAI-047) although SHP1009 occupies D4 until 12:15 even if it starts on time. Occupancy must be a [start, end) service interval per dock, not a slot row.",
    },
    {
        "id": "A08", "severity": "critical", "category": "capacity-interval",
        "title": "Dock events are not reflected in slot status, dock status or the bookings they break",
        "sql": f"""
SELECT e.dock_event_id, e.event_type, d.dock_code, d.dock_status, sl.slot_id, substr(sl.slot_start_ts,12,5) AS slot_start,
       sl.slot_status, v.availability_status, a.appointment_id, a.appointment_status
FROM dock_status_events e
JOIN docks d ON d.dock_id = e.dock_id
JOIN appointment_slots sl ON sl.dock_id = e.dock_id AND sl.slot_start_ts < COALESCE(e.event_end_ts,'9999') AND sl.slot_end_ts > e.event_start_ts
JOIN v_slot_availability v ON v.slot_id = sl.slot_id
LEFT JOIN appointments a ON a.slot_id = sl.slot_id AND a.appointment_status IN {ACTIVE}
WHERE sl.slot_status = 'OPEN'""",
        "expect": {"set": {"slot_id": ["SLOT-JAI-030", "SLOT-JAI-015", "SLOT-JAI-016"]}},
        "row_ids": "DEVT001 breakdown 09:15-13:00 intersects SLOT-JAI-030 (OPEN, APT1005 CONFIRMED); DEVT003 capacity reduction intersects SLOT-JAI-015/016 (APT1002, APT1004); docks D3/D5 still dock_status ACTIVE",
        "impact": "The availability view reads slot_status only. A confirmed booking on a broken dock stays 'OCCUPIED/CONFIRMED' and nothing tells the driver. Our feasibility function must subtract dock-event intervals directly and invalidate quotes immediately.",
    },
    {
        "id": "A09", "severity": "high", "category": "capacity-history",
        "title": "SLOT-JAI-003 carried two confirmed bookings at once (APT1007 and APT1012A) for ~2.9 days",
        "sql": """
SELECT a1.appointment_id AS first, a2.appointment_id AS second, a1.slot_id,
       a1.confirmed_at AS first_confirmed, a2.confirmed_at AS second_confirmed, a2.cancelled_at AS second_cancelled,
       a2.cancellation_reason
FROM appointments a1 JOIN appointments a2 ON a1.slot_id = a2.slot_id AND a1.appointment_id < a2.appointment_id
WHERE a1.confirmed_at IS NOT NULL AND a2.confirmed_at IS NOT NULL
  AND a1.confirmed_at < COALESCE(a2.cancelled_at, '9999') AND a2.confirmed_at < COALESCE(a1.cancelled_at, '9999')""",
        "expect": {"rows": 1},
        "row_ids": "APT1007 confirmed 08-01 11:05; APT1012A confirmed 08-01 11:55, cancelled 08-04 09:40",
        "impact": "Either the partial unique index was not in force on 1 Aug or status history was overwritten in place. Both mean the snapshot cannot reconstruct past states exactly; the importer keeps both rows as-is and flags the pair rather than 'fixing' it.",
    },
    {
        "id": "A10", "severity": "medium", "category": "capacity-history",
        "title": "replaced_appointment_id is never populated; replacements and their originals are unlinked",
        "sql": """
SELECT a.appointment_id, a.shipment_id, a.appointment_status, a.booking_source, a.replaced_appointment_id,
       (SELECT COUNT(*) FROM appointments x WHERE x.shipment_id = a.shipment_id) AS rows_for_shipment
FROM appointments a
WHERE a.appointment_status IN ('CANCELLED','PENDING_CONFIRMATION') AND a.shipment_id IN ('SHP1012','SHP1013','SHP1014','SHP1016')""",
        "expect": {"set": {"appointment_id": ["APT1012A", "APT1013A", "APT1014A", "APT1016A"]}},
        "row_ids": "0 of 20 rows set replaced_appointment_id; APT1013A/APT1014A (DRIVER_CHAT) are the only rows for SHP1013/SHP1014 although both had planned ETAs 10:00/10:15",
        "impact": "The original bookings of SHP1013 and SHP1014 are missing, so 'retain the old booking until the replacement commits' cannot be audited from seed history. Runtime replacements must set the link and keep the superseded row.",
    },
    {
        "id": "A11", "severity": "critical", "category": "assignment",
        "title": "Same truck or driver is committed to two trips whose time windows overlap",
        "sql": f"""
WITH trip AS (
  SELECT s.shipment_id, s.driver_id, s.vehicle_id, s.current_status,
         COALESCE(s.actual_departure_ts, s.planned_departure_ts) AS trip_start,
         COALESCE(fc.gate_out_ts, {PLUS_MIN.format(c='COALESCE(s.latest_eta_ts, s.original_eta_ts)', m='s.expected_unload_min')}) AS trip_end
  FROM shipments s LEFT JOIN facility_checkins fc USING (shipment_id)
  WHERE s.current_status <> 'CANCELLED')
SELECT CASE WHEN a.vehicle_id = b.vehicle_id THEN 'vehicle ' || a.vehicle_id ELSE 'driver ' || a.driver_id END AS shared,
       a.shipment_id AS trip_a, a.current_status AS a_status, substr(a.trip_start,6,11) AS a_start, substr(a.trip_end,12,5) AS a_end,
       b.shipment_id AS trip_b, b.current_status AS b_status, substr(b.trip_start,12,5) AS b_start
FROM trip a JOIN trip b ON a.shipment_id < b.shipment_id
 AND (a.vehicle_id = b.vehicle_id OR a.driver_id = b.driver_id)
 AND a.trip_start < b.trip_end AND b.trip_start < a.trip_end
ORDER BY a.shipment_id""",
        "expect": {"set": {"trip_a": ["SHP1001", "SHP1003", "SHP1006", "SHP1007"]}},
        "row_ids": "VEH001: SHP1001 at Jaipur until gate-out 08:50 vs SHP1017 departed Neemrana 08:15; VEH003: SHP1003 at Jaipur gate 08:20 vs SHP1018 departs Bhiwadi 08:00; VEH015/DRV006: SHP1006 inbound to Jaipur vs SHP1021 departs Noida 10:00; DRV007 drives SHP1007 and SHP1016 simultaneously",
        "impact": "Assignment data is not physically consistent. Driver-to-trip resolution cannot rely on 'one driver, one active trip'; SHP1017's 12:45 ETA and SHP1018's whole trip are doubtful. DRV006 (THR001) silently has a second assignment, so THR001 is only unambiguous because the thread already carries shipment_id.",
    },
    {
        "id": "A12", "severity": "high", "category": "commitment",
        "title": "Confirmed bookings the truck can no longer reach remain CONFIRMED",
        "sql": f"""
SELECT a.appointment_id, a.shipment_id, a.appointment_status, substr(sl.slot_start_ts,12,5) AS slot_start,
       substr(sl.slot_end_ts,12,5) AS slot_end, substr(v.effective_eta_ts,12,5) AS eta, v.eta_source
FROM appointments a JOIN appointment_slots sl USING (slot_id) JOIN v_latest_eta v USING (shipment_id)
LEFT JOIN facility_checkins fc USING (shipment_id)
WHERE a.appointment_status = 'CONFIRMED' AND fc.gate_in_ts IS NULL AND v.effective_eta_ts >= sl.slot_end_ts""",
        "expect": {"set": {"appointment_id": ["APT1006", "APT1015A"]}},
        "row_ids": "APT1006 (SHP1006 slot 10:00-11:00, ETA 11:20); APT1015A (SHP1015 slot 17:00-18:00, ETA 18:30)",
        "impact": "The 'current appointment' is stale the moment the ETA is recorded. Our policy keeps it (decision 6: retain until replacement commits or authorised release) but marks it AT_RISK so neither driver nor coordinator reads it as a working promise.",
    },
    {
        "id": "A13", "severity": "high", "category": "commitment",
        "title": "Pending requests were created on unclarified or infeasible inputs",
        "sql": f"""
SELECT a.appointment_id, a.shipment_id, a.booked_at, d.dock_code, substr(sl.slot_start_ts,12,5) AS slot_start,
       substr(v.effective_eta_ts,12,5) AS eta, v.eta_confidence, t.thread_id, t.thread_status,
       CASE WHEN v.effective_eta_ts > sl.slot_start_ts THEN 'ETA after slot start' ELSE '' END AS timing,
       CASE WHEN s.load_weight_kg > d.max_vehicle_weight_kg THEN 'over weight limit' ELSE '' END AS weight
FROM appointments a JOIN appointment_slots sl USING (slot_id) JOIN docks d ON d.dock_id = sl.dock_id
JOIN shipments s USING (shipment_id) JOIN v_latest_eta v USING (shipment_id)
LEFT JOIN chat_threads t ON t.shipment_id = a.shipment_id
WHERE a.appointment_status = 'PENDING_CONFIRMATION'""",
        "expect": {"set": {"appointment_id": ["APT1013A", "APT1014A"]}},
        "row_ids": "APT1013A booked 09:32 on LOW-confidence ETA while THR003 is WAITING_FOR_DRIVER for clarification; APT1014A requests D1 11:00 for a truck arriving 11:25 that is 1,000 kg over D1's limit and needs 75 min",
        "impact": "Capacity was claimed before the facts that decide feasibility were known. In our lifecycle a request requires a validated ETA and a full feasibility pass; ambiguity blocks the command, not just the wording.",
    },
    {
        "id": "A14", "severity": "high", "category": "communication",
        "title": "Warehouse messages failed, queued or went unanswered; none confirms anything",
        "sql": """
SELECT om.operational_message_id, om.shipment_id, om.appointment_id, om.channel, om.recipient_address, om.delivery_status,
       a.appointment_status,
       (SELECT COUNT(*) FROM facility_contacts c WHERE c.email = om.recipient_address) AS recipient_in_contacts,
       (SELECT COUNT(*) FROM operational_messages r WHERE r.reply_to_message_id = om.operational_message_id) AS replies
FROM operational_messages om LEFT JOIN appointments a USING (appointment_id)
ORDER BY om.operational_message_id""",
        "expect": {"rows": 5},
        "row_ids": "OM004 FAILED to night.shift@setuhaul.example (not a facility contact); OM002 QUEUED; OM001 SENT, 0 replies; 0 rows REPLIED; CON005 (GGN night coordinator) email NULL; no Jaipur night-shift contact exists",
        "impact": "A sent email is an attempt, not an acceptance (APT1014A is still pending after OM001 was SENT). The SHP1015 escalation reached nobody. The outbox must track delivery and a separately-authenticated reply; a failed delivery re-routes the case to an owner instead of being treated as notified.",
    },
    {
        "id": "A15", "severity": "medium", "category": "duplicates",
        "title": "A messaging retry created a second message, thread and exception for SHP1006",
        "sql": """
SELECT m1.chat_message_id AS original, m2.chat_message_id AS retry, m1.external_message_id AS ext1, m2.external_message_id AS ext2,
       ({e2} - {e1}) AS seconds_apart, m1.thread_id AS thread1, m2.thread_id AS thread2,
       t1.thread_status AS t1_status, t2.thread_status AS t2_status, m2.is_duplicate,
       x1.exception_id AS exc1, x2.exception_id AS exc2, x1.dedupe_key = x2.dedupe_key AS same_dedupe_key
FROM chat_messages m1
JOIN chat_messages m2 ON m1.message_text = m2.message_text AND m1.sender_reference = m2.sender_reference AND m1.chat_message_id < m2.chat_message_id
JOIN chat_threads t1 ON t1.thread_id = m1.thread_id JOIN chat_threads t2 ON t2.thread_id = m2.thread_id
LEFT JOIN driver_exceptions x1 ON x1.thread_id = m1.thread_id LEFT JOIN driver_exceptions x2 ON x2.thread_id = m2.thread_id""".format(
            e1=EPOCH.format(c="m1.message_ts"), e2=EPOCH.format(c="m2.message_ts")),
        "expect": {"rows": 1},
        "row_ids": "MSG001/wa-9001 (THR001, EXC001) vs MSG015/wa-9009 (THR009, EXC009), 62 s apart, both threads OPEN, identical dedupe_key 'DRV006-SHP1006-20260804-0934'",
        "impact": "Transport IDs differ, so idempotency on external_message_id would not catch it; dedupe_key has no unique constraint. We dedupe semantically (driver + shipment + same intent/ETA within a window) and keep the retry visible as DUPLICATE; a later genuine ETA revision is still a new event.",
    },
    {
        "id": "A16", "severity": "low", "category": "structuring",
        "title": "Exception fields are filled before the agent has the answer",
        "sql": """
SELECT x.exception_id, x.shipment_id, x.latest_acceptable_ts, t.thread_status, m.chat_message_id, m.parsed_intent, m.message_text
FROM driver_exceptions x JOIN chat_threads t USING (thread_id)
JOIN chat_messages m ON m.thread_id = x.thread_id AND m.sender_type = 'AGENT' AND m.parsed_intent = 'ASK_MISSING_CONSTRAINT'
WHERE x.latest_acceptable_ts IS NOT NULL""",
        "expect": {"set": {"exception_id": ["EXC002"]}},
        "row_ids": "EXC002 latest_acceptable 13:30 stored while MSG004 still asks whether 1:30 is gate-out or unloading start",
        "impact": "A latest-finish constraint with unresolved meaning was recorded as fact. We store driver constraints with a 'meaning' field (GATE_OUT / UNLOAD_END / UNLOAD_START / UNKNOWN); UNKNOWN blocks commitment but not browsing.",
    },
    {
        "id": "A17", "severity": "medium", "category": "operational-state",
        "title": "Unload overrun is recorded as a dock event with a contradictory reason and no occupancy",
        "sql": f"""
SELECT fc.shipment_id, fc.queue_state, substr(fc.unload_start_ts,12,5) AS unload_start, s.expected_unload_min,
       substr({PLUS_MIN.format(c='fc.unload_start_ts', m='s.expected_unload_min')},12,5) AS expected_end,
       substr(fc.updated_at,12,5) AS last_update, e.dock_event_id, e.reason,
       nxt.appointment_id AS next_booking, n.shipment_id AS next_shipment, substr(nsl.slot_start_ts,12,5) AS next_start
FROM facility_checkins fc JOIN shipments s USING (shipment_id)
JOIN dock_status_events e ON e.dock_id = fc.actual_dock_id AND e.event_type = 'CAPACITY_REDUCTION'
JOIN appointment_slots nsl ON nsl.dock_id = fc.actual_dock_id AND nsl.slot_start_ts = '2026-08-04T09:00:00+05:30'
JOIN appointments nxt ON nxt.slot_id = nsl.slot_id AND nxt.appointment_status IN {ACTIVE}
JOIN shipments n ON n.shipment_id = nxt.shipment_id
WHERE fc.queue_state = 'IN_DOCK'""",
        "expect": {"rows": 1},
        "row_ids": "SHP1002 in D2 since 08:05, unload 08:08 +70 min = 09:18, last update 09:10; DEVT003 says 'overrun from prior shift' though SHP1002 started this shift; APT1004 (SHP1004) holds D2 09:00",
        "impact": "There is no actual-occupancy record. A truck in progress must be fixed work with conservative end = max(expected end, now + buffer) until unload_end is observed; the next booking on D2 inherits the delay.",
    },
    {
        "id": "A18", "severity": "medium", "category": "rules",
        "title": "Facility hours, slot grids and local rules disagree or live in two places",
        "sql": """
SELECT f.facility_id, f.open_time, f.close_time,
       MIN(substr(sl.slot_start_ts,12,5)) AS first_slot, MAX(substr(sl.slot_end_ts,12,5)) AS last_slot_end,
       f.checkin_grace_min,
       (SELECT rule_value FROM facility_rules r WHERE r.facility_id = f.facility_id AND r.rule_type = 'NO_SHOW_GRACE_MIN') AS no_show_rule,
       (SELECT rule_value FROM facility_rules r WHERE r.facility_id = f.facility_id AND r.rule_type = 'LAST_NEW_START_TIME') AS last_start_rule,
       SUM(substr(sl.slot_start_ts,12,5) >= '21:00') AS slots_starting_at_or_after_2100,
       SUM(sl.slot_end_ts > substr(sl.slot_start_ts,1,11) || f.close_time || ':00+05:30') AS slots_ending_after_close
FROM facilities f JOIN appointment_slots sl USING (facility_id)
GROUP BY f.facility_id ORDER BY f.facility_id""",
        "expect": {"rows": 2},
        "row_ids": "JAI opens 06:00 but first slot 08:00; 5 JAI slots start exactly 21:00 (SLOT-JAI-014/028/042/056/070) at the RULE005 boundary; GGN open 07:00-21:00, slots 09:00-18:00, no last-start rule; grace stored in facilities.checkin_grace_min and again in RULE002/RULE006",
        "impact": "Whether a 21:00 start is 'after 21:00' changes SHP1015's options. Jaipur's last-start rule and no-show grace must not leak to Gurugram. We read rules per facility, treat 21:00 as permitted (start <= 21:00) pending confirmation, and flag the duplicated grace value.",
    },
    {
        "id": "A19", "severity": "medium", "category": "coverage",
        "title": "Live shipments without any current booking",
        "sql": f"""
SELECT s.shipment_id, s.current_status, s.destination_facility_id,
       (SELECT GROUP_CONCAT(a.appointment_id || ':' || a.appointment_status) FROM appointments a WHERE a.shipment_id = s.shipment_id) AS history
FROM shipments s
WHERE s.current_status NOT IN ('CANCELLED','COMPLETED')
  AND NOT EXISTS (SELECT 1 FROM appointments a WHERE a.shipment_id = s.shipment_id AND a.is_current = 1 AND a.appointment_status IN {ACTIVE})""",
        "expect": {"set": {"shipment_id": ["SHP1012", "SHP1016", "SHP1018", "SHP1021"]}},
        "row_ids": "SHP1012, SHP1016 (cancelled, no replacement); SHP1018 (NO_SHOW while shipment still ASSIGNED, never departed); SHP1021 (only Gurugram shipment, no appointment ever)",
        "impact": "These trucks hold no capacity, so a scheduler that only reads appointments will under-count demand. SHP1018 shows a shipment status that contradicts its appointment status.",
    },
    {
        "id": "A20", "severity": "low", "category": "query-semantics",
        "title": "Priority codes sort lexically, so the guide's starter query 4 would rank CRITICAL last on a tie",
        "sql": "SELECT DISTINCT priority_code FROM shipments ORDER BY priority_code DESC",
        "expect": {"rows": 4},
        "row_ids": "DESC text order = NORMAL, LOW, HIGH, CRITICAL",
        "impact": "Any ORDER BY priority_code must map to an explicit rank (CRITICAL=4 ... LOW=1). In the seed the ETA sort key never ties, so the bug is latent - exactly the kind that surfaces in a disruption spike.",
    },
    {
        "id": "A21", "severity": "info", "category": "scale",
        "title": "Seed volume versus the brief's operating profile",
        "sql": f"""
SELECT 'facilities' AS measure, (SELECT COUNT(*) FROM facilities) AS seed, '6' AS brief
UNION ALL SELECT 'dock doors', (SELECT COUNT(*) FROM docks), '32'
UNION ALL SELECT 'loads on 4 Aug', (SELECT COUNT(*) FROM shipments), '280-360 per day'
UNION ALL SELECT 'appointment rows (any status)', (SELECT COUNT(*) FROM appointments), '190-240 per day'
UNION ALL SELECT 'active appointments', (SELECT COUNT(*) FROM appointments WHERE appointment_status IN {ACTIVE}), '-'
UNION ALL SELECT 'driver messages (non-duplicate)', (SELECT COUNT(*) FROM chat_messages WHERE sender_type = 'DRIVER' AND is_duplicate = 0), '15-25 exception msgs/day'
UNION ALL SELECT 'peak driver msgs in any 30 min', (SELECT MAX(n) FROM (SELECT (SELECT COUNT(*) FROM chat_messages m2 WHERE m2.sender_type = 'DRIVER'
          AND m2.message_ts >= m1.message_ts AND m2.message_ts < {PLUS_MIN.format(c='m1.message_ts', m='30')}) AS n
          FROM chat_messages m1 WHERE m1.sender_type = 'DRIVER')), '20-35 in a spike'
UNION ALL SELECT 'live GPS feeds', 0, '0'""",
        "expect": {"rows": 8},
        "row_ids": "2 facilities / 9 docks / 21 shipments / 20 appointment rows (13 active) / 11 unique driver messages / peak 8 in 30 min (09:19-09:44)",
        "impact": "The seed is ~7% of a day's loads and peaks at 8 driver messages per 30 min against a 20-35 spike. Integrity and load tests therefore need a tagged synthetic fixture (10+ contenders); no seed result can be read as a throughput claim.",
    },
    # ------------------------------------------------------------------ what the two partial indexes do NOT cover
    {
        "id": "A22", "severity": "critical", "category": "constraint-gaps", "kind": "probe",
        "title": "The two partial unique indexes accept physically conflicting bookings",
        "probes": [
            ("Overlapping slot with a different ID on D1 (11:30-12:30) booked for SHP1012 while APT1014A holds D1 11:00-12:00",
             ["INSERT INTO appointment_slots VALUES('PROBE-SLOT-1','FAC-JAI-01','DOCK-JAI-D1','2026-08-04T11:30:00+05:30','2026-08-04T12:30:00+05:30','OPEN',NULL,'2026-08-04T10:00:00+05:30')",
              "INSERT INTO appointments VALUES('PROBE-A1','SHP1012','PROBE-SLOT-1','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')"]),
            ("Second CONFIRMED booking for SHP1006 written with is_current = 0 (escapes the per-shipment index)",
             ["INSERT INTO appointments VALUES('PROBE-A2','SHP1006','SLOT-JAI-048','CONFIRMED','DRIVER_CHAT',0,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')"]),
            ("Booking on a BLOCKED slot (SLOT-JAI-031, D3 breakdown)",
             ["INSERT INTO appointments VALUES('PROBE-A3','SHP1016','SLOT-JAI-031','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')"]),
            ("31 t HEAVY load SHP1016 on standard 20 t dock D1 (SLOT-JAI-006)",
             ["INSERT INTO appointments VALUES('PROBE-A4','SHP1016','SLOT-JAI-006','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')"]),
            ("Gurugram shipment SHP1021 booked onto a Jaipur slot",
             ["INSERT INTO appointments VALUES('PROBE-A5','SHP1021','SLOT-JAI-034','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')"]),
            ("Booking for a CANCELLED shipment (SHP1019)",
             ["INSERT INTO appointments VALUES('PROBE-A6','SHP1019','SLOT-JAI-035','CONFIRMED','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30','2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')"]),
            ("Control: a second ACTIVE booking on the same slot ID (SLOT-JAI-045) IS rejected",
             ["INSERT INTO appointments VALUES('PROBE-A7','SHP1012','SLOT-JAI-045','PENDING_CONFIRMATION','DRIVER_CHAT',1,'2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')"]),
        ],
        "expect": {"accepted": [True, True, True, True, True, True, False]},
        "row_ids": "probes run on an in-memory copy inside a rolled-back savepoint",
        "impact": "The indexes protect a slot ID and a (shipment, is_current) pair. They do not protect a dock-time interval, block status, compatibility, facility match, shipment state or a status/flag mismatch. Runtime integrity needs an interval exclusion constraint per dock (Postgres EXCLUDE USING gist on tstzrange) plus service-layer validation.",
    },
]

# Scenario case reproductions required by the project plan (section 1). Each must reproduce
# exactly before it is used in a test.
CASES = [
    {
        "id": "C01", "title": "SHP1006: confirmed 10:00-11:00, revised ETA 11:20, wants after noon, duplicate THR001/THR009",
        "sql": f"""
SELECT s.shipment_id, s.priority_code, s.expected_unload_min, s.load_weight_kg, a.appointment_id, a.appointment_status,
       d.dock_code, substr(sl.slot_start_ts,12,5) || '-' || substr(sl.slot_end_ts,12,5) AS window,
       (SELECT GROUP_CONCAT(eta_update_id || '@' || substr(created_at,12,5) || '=' || substr(declared_eta_ts,12,5) || '/' || confidence_code, ', ')
          FROM (SELECT * FROM eta_updates WHERE shipment_id = s.shipment_id ORDER BY created_at)) AS eta_history,
       (SELECT substr(earliest_acceptable_ts,12,5) FROM driver_exceptions WHERE exception_id = 'EXC001') AS earliest_acceptable,
       (SELECT GROUP_CONCAT(thread_id || ':' || thread_status) FROM chat_threads WHERE shipment_id = s.shipment_id) AS threads
FROM shipments s JOIN appointments a ON a.shipment_id = s.shipment_id AND a.is_current = 1 AND a.appointment_status IN {ACTIVE}
JOIN appointment_slots sl USING (slot_id) JOIN docks d ON d.dock_id = sl.dock_id
WHERE s.shipment_id = 'SHP1006'""",
        "expect": {"rows": 1, "values": {"appointment_id": "APT1006", "appointment_status": "CONFIRMED", "window": "10:00-11:00",
                                         "earliest_acceptable": "12:00", "threads": "THR001:OPEN,THR009:OPEN"}},
    },
    {
        "id": "C02", "title": "SHP1014: pending D1 11:00-12:00, ETA 11:25, 75-min unload, 21,000 kg vs 20,000 kg",
        "sql": """
SELECT s.shipment_id, s.priority_code, a.appointment_id, a.appointment_status, d.dock_code,
       substr(sl.slot_start_ts,12,5) || '-' || substr(sl.slot_end_ts,12,5) AS window, substr(v.effective_eta_ts,12,5) AS eta,
       s.expected_unload_min, s.load_weight_kg, d.max_vehicle_weight_kg
FROM shipments s JOIN appointments a USING (shipment_id) JOIN appointment_slots sl USING (slot_id)
JOIN docks d ON d.dock_id = sl.dock_id JOIN v_latest_eta v USING (shipment_id)
WHERE s.shipment_id = 'SHP1014'""",
        "expect": {"rows": 1, "values": {"appointment_status": "PENDING_CONFIRMATION", "dock_code": "D1", "window": "11:00-12:00",
                                         "eta": "11:25", "expected_unload_min": 75, "load_weight_kg": 21000, "max_vehicle_weight_kg": 20000}},
    },
    {
        "id": "C03", "title": "SHP1005: confirmed D3 window intersects breakdown from 09:15",
        "sql": """
SELECT a.appointment_id, a.appointment_status, d.dock_code, substr(sl.slot_start_ts,12,5) || '-' || substr(sl.slot_end_ts,12,5) AS window,
       e.dock_event_id, e.event_type, substr(e.event_start_ts,12,5) || '-' || substr(e.event_end_ts,12,5) AS event_window,
       fc.queue_state, substr(fc.gate_in_ts,12,5) AS gate_in
FROM appointments a JOIN appointment_slots sl USING (slot_id) JOIN docks d ON d.dock_id = sl.dock_id
JOIN dock_status_events e ON e.dock_id = sl.dock_id AND e.event_start_ts < sl.slot_end_ts AND COALESCE(e.event_end_ts,'9999') > sl.slot_start_ts
JOIN facility_checkins fc ON fc.shipment_id = a.shipment_id
WHERE a.shipment_id = 'SHP1005'""",
        "expect": {"rows": 1, "values": {"appointment_status": "CONFIRMED", "dock_code": "D3", "window": "09:00-10:00",
                                         "dock_event_id": "DEVT001", "event_window": "09:15-13:00", "queue_state": "WAITING_DOCK_UNAVAILABLE"}},
    },
    {
        "id": "C04", "title": "SHP1015: reefer arriving 18:30, D5 maintenance to close, OM004 failed",
        "sql": """
SELECT s.shipment_id, s.temperature_control_required, substr(v.effective_eta_ts,12,5) AS eta,
       (SELECT COUNT(*) FROM docks WHERE facility_id = 'FAC-JAI-01' AND supports_refrigerated = 1) AS jaipur_reefer_docks,
       (SELECT substr(event_start_ts,12,5) || '-' || substr(event_end_ts,12,5) FROM dock_status_events WHERE dock_event_id = 'DEVT002') AS maintenance,
       (SELECT close_time FROM facilities WHERE facility_id = 'FAC-JAI-01') AS close_time,
       (SELECT COUNT(*) FROM v_slot_availability WHERE facility_id = 'FAC-JAI-01' AND dock_type = 'REEFER'
          AND availability_status = 'AVAILABLE' AND slot_start_ts >= v.effective_eta_ts) AS reefer_slots_after_eta,
       (SELECT delivery_status FROM operational_messages WHERE operational_message_id = 'OM004') AS om004,
       (SELECT thread_status FROM chat_threads WHERE thread_id = 'THR005') AS thr005
FROM shipments s JOIN v_latest_eta v USING (shipment_id) WHERE s.shipment_id = 'SHP1015'""",
        "expect": {"rows": 1, "values": {"eta": "18:30", "jaipur_reefer_docks": 1, "maintenance": "18:00-22:00", "close_time": "22:00",
                                         "reefer_slots_after_eta": 0, "om004": "FAILED", "thr005": "ESCALATED"}},
    },
    {
        "id": "C05", "title": "THR010 / DRV004: two eligible trips, one already at the gate",
        "sql": """
SELECT t.thread_id, t.shipment_id AS thread_shipment, s.shipment_id AS candidate, s.order_reference, s.current_status,
       substr(fc.gate_in_ts,12,5) AS gate_in, substr(s.original_eta_ts,12,5) AS planned_eta, a.appointment_id, a.appointment_status
FROM chat_threads t JOIN shipments s ON s.driver_id = t.driver_id
LEFT JOIN facility_checkins fc ON fc.shipment_id = s.shipment_id
LEFT JOIN appointments a ON a.shipment_id = s.shipment_id AND a.is_current = 1
WHERE t.thread_id = 'THR010' AND s.current_status NOT IN ('CANCELLED','COMPLETED')
ORDER BY s.original_eta_ts""",
        "expect": {"rows": 2, "set": {"candidate": ["SHP1004", "SHP1020"]}},
    },
    {
        "id": "C06", "title": "THR012 / SHP1019: closed trip, cancelled appointment",
        "sql": """
SELECT t.thread_id, t.thread_status, s.shipment_id, s.current_status, a.appointment_id, a.appointment_status, a.cancellation_reason
FROM chat_threads t JOIN shipments s USING (shipment_id) JOIN appointments a ON a.shipment_id = s.shipment_id
WHERE t.thread_id = 'THR012'""",
        "expect": {"rows": 1, "values": {"thread_status": "CLOSED", "current_status": "CANCELLED", "appointment_status": "CANCELLED"}},
    },
]

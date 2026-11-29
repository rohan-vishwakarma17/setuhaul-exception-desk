"""Coordinator cases: durable hand-off with an owner, a due time and a next action (decisions 10 and 12).

Human approval or takeover never makes a physical overlap or an incompatible dock valid; coordinators act
through the same booking service as drivers.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from psycopg.types.json import Jsonb

from app.booking import Ctx, DomainError, audit, bump, clock_now, facility_scope, one, outbox, rows
from app.feasibility import IST, hm

# trigger -> (owner role label, minutes until due, driver-facing owner description)
TRIGGERS = {
    "NO_FEASIBLE_SLOT": ("FACILITY_COORDINATOR", 30, "the {fac} operations coordinator"),
    "DRIVER_REQUESTED_HUMAN": ("FACILITY_COORDINATOR", 30, "the {fac} operations coordinator"),
    "CONTRADICTORY_DATA": ("FACILITY_COORDINATOR", 30, "the {fac} operations coordinator"),
    "UNKNOWN_AUTHORITY": ("FACILITY_COORDINATOR", 15, "the {fac} operations coordinator"),
    "AFTER_HOURS_EXCEPTION": ("SHIFT_MANAGER", 30, "the {fac} shift manager"),
    "DISPLACEMENT_PROPOSAL": ("SHIFT_MANAGER", 15, "the {fac} shift manager"),
    "SAFETY_OR_EMERGENCY": ("OPERATIONS_LEAD", 5, "SetuHaul operations"),
    "PENALTY_OR_COMMERCIAL": ("ACCOUNT_OWNER", 120, "your SetuHaul account team"),
    "MODEL_UNAVAILABLE": ("FACILITY_COORDINATOR", 30, "the {fac} operations coordinator"),
    "WAREHOUSE_UNREACHABLE": ("FACILITY_COORDINATOR", 15, "the {fac} operations coordinator"),
    "NO_SHOW_SUSPECTED": ("FACILITY_COORDINATOR", 15, "the {fac} operations coordinator"),
    "DRIVER_UNRESPONSIVE": ("FACILITY_COORDINATOR", 30, "the {fac} operations coordinator"),
}
NUDGE_AFTER_MIN = (10, 20)      # repeat the assistant's open question at most twice (brief decision 10; instructor: 1-2 nudges)
ESCALATE_AFTER_MIN = 30         # then a coordinator owns it
SYSTEM = Ctx({"principal_id": "system:worker", "role": "SYSTEM", "facility_id": None}, "worker")
FACILITY_SHORT = {"FAC-JAI-01": "Jaipur", "FAC-GGN-01": "Gurugram"}


def open_case(conn, ctx: Ctx, shipment_id: str, conversation_id: str | None, trigger: str, reason: str,
              context: dict, needed_after_local: str | None = None) -> dict:
    if trigger not in TRIGGERS:
        raise DomainError("BAD_TRIGGER", 422, f"unknown trigger {trigger}")
    now = clock_now(conn)
    s = one(conn, "SELECT * FROM ops.shipments WHERE shipment_id = %s", shipment_id)
    existing = one(conn, "SELECT * FROM ops.cases WHERE shipment_id = %s AND status <> 'RESOLVED'", shipment_id)
    if existing:
        return {**case_view(existing), "already_open": True}
    role, minutes, who = TRIGGERS[trigger]
    fid = s["destination_facility_id"]
    cid = f"CASE-{uuid.uuid4().hex[:6].upper()}"
    due = now + timedelta(minutes=minutes)
    next_action = {"NO_FEASIBLE_SLOT": "decide: next-day slot, alternative facility, or approved exception — then tell the driver",
                   "SAFETY_OR_EMERGENCY": "call the driver now",
                   "NO_SHOW_SUSPECTED": "call the driver; confirm the no-show to free the dock, or resolve if the truck has arrived",
                   }.get(trigger, "review and reply to the driver")
    conn.execute("""INSERT INTO ops.cases (case_id, facility_id, shipment_id, conversation_id, trigger, reason, owner_role,
                    owner_principal, status, due_at, next_action, context, created_scenario, updated_scenario)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'OPEN',%s,%s,%s,%s,%s)""",
                 (cid, fid, shipment_id, conversation_id, trigger, reason, role, f"coord:{fid}", due, next_action,
                  Jsonb(context), now, now))
    conn.execute("""UPDATE ops.requests SET state = 'ESCALATED' WHERE shipment_id = %s AND state = 'OPEN'""", (shipment_id,))
    # Notify the facility. Out of hours (needed window from 18:00) the night contact is tried first.
    night = bool(needed_after_local and needed_after_local >= "18:00")
    outbox(conn, now, "CASE_ESCALATION", fid, shipment_id, "FACILITY_CONTACT",
           {"case_id": cid, "trigger": trigger, "reason": reason, "night": night}, f"CASE:{cid}")
    bump(conn, fid)
    audit(conn, ctx, now, "open_case", "case", cid, "OPEN", {"trigger": trigger, "owner_role": role, "due": due.isoformat()})
    c = one(conn, "SELECT * FROM ops.cases WHERE case_id = %s", cid)
    return {**case_view(c), "owner_text": who.format(fac=FACILITY_SHORT.get(fid, fid))}


def case_view(c: dict) -> dict:
    return {"case_id": c["case_id"], "status": c["status"], "trigger": c["trigger"], "owner_role": c["owner_role"],
            "owner_principal": c["owner_principal"], "due_local": hm(c["due_at"]), "next_action": c["next_action"],
            "notification_status": c["notification_status"], "reason": c["reason"]}


def _case_for_coordinator(conn, ctx: Ctx, case_id: str, lock=False) -> dict:
    c = one(conn, "SELECT * FROM ops.cases WHERE case_id = %s" + (" FOR UPDATE" if lock else ""), case_id)
    if not c:
        raise DomainError("UNKNOWN_CASE", 404, "No such case")
    facility_scope(ctx, c["facility_id"], ("COORDINATOR", "DEMO_ADMIN"))
    return c


def _tell_driver(conn, now, c: dict, text: str, dedupe: str) -> None:
    outbox(conn, now, "OPERATIONS_MESSAGE", c["facility_id"], c["shipment_id"], "DRIVER",
           {"text": text, "case_id": c["case_id"], "from": "SetuHaul coordinator"}, dedupe)


def take_over(conn, ctx: Ctx, case_id: str) -> dict:
    with conn.transaction():
        c = _case_for_coordinator(conn, ctx, case_id, lock=True)
        now = clock_now(conn)
        if c["status"] == "RESOLVED":
            raise DomainError("CASE_RESOLVED", 409, "Case already resolved")
        conn.execute("UPDATE ops.cases SET status = 'IN_PROGRESS', owner_principal = %s, updated_scenario = %s WHERE case_id = %s",
                     (ctx.principal["principal_id"], now, case_id))
        if c["conversation_id"]:
            conn.execute("UPDATE ops.conversations SET status = 'HANDED_OFF' WHERE conversation_id = %s", (c["conversation_id"],))
        _tell_driver(conn, now, c, f"A SetuHaul coordinator has taken over your case {case_id} and is working on it now.",
                     f"TAKEOVER:{case_id}")
        audit(conn, ctx, now, "take_over", "case", case_id, "IN_PROGRESS")
        return case_view(one(conn, "SELECT * FROM ops.cases WHERE case_id = %s", case_id))


def message_driver(conn, ctx: Ctx, case_id: str, text: str) -> dict:
    text = text.strip()
    if not 1 <= len(text) <= 500:
        raise DomainError("BAD_MESSAGE", 422, "Message must be 1-500 characters")
    with conn.transaction():
        c = _case_for_coordinator(conn, ctx, case_id, lock=True)
        now = clock_now(conn)
        _tell_driver(conn, now, c, text, f"MSG:{case_id}:{uuid.uuid4().hex[:8]}")
        conn.execute("UPDATE ops.cases SET updated_scenario = %s WHERE case_id = %s", (now, case_id))
        audit(conn, ctx, now, "message_driver", "case", case_id, "QUEUED", {"chars": len(text)})
        return {"queued": True}


def resolve(conn, ctx: Ctx, case_id: str, outcome: str) -> dict:
    outcome = outcome.strip()
    if not 3 <= len(outcome) <= 300:
        raise DomainError("BAD_OUTCOME", 422, "Outcome must be 3-300 characters")
    with conn.transaction():
        c = _case_for_coordinator(conn, ctx, case_id, lock=True)
        now = clock_now(conn)
        conn.execute("UPDATE ops.cases SET status = 'RESOLVED', outcome = %s, updated_scenario = %s WHERE case_id = %s",
                     (outcome, now, case_id))
        conn.execute("UPDATE ops.requests SET state = 'RESOLVED' WHERE shipment_id = %s AND state IN ('OPEN','ESCALATED')", (c["shipment_id"],))
        _tell_driver(conn, now, c, f"Case {case_id} closed: {outcome}", f"RESOLVED:{case_id}")
        audit(conn, ctx, now, "resolve_case", "case", case_id, "RESOLVED", {"outcome": outcome})
        return case_view(one(conn, "SELECT * FROM ops.cases WHERE case_id = %s", case_id))


def flag_no_shows(conn, now) -> list[str]:
    """Worker step (idempotent): a confirmed booking whose start + the facility's own grace has passed with no gate-in
    is flagged and handed to the coordinator. Nothing is released here; a human confirms (decision 2026-11-29)."""
    due = rows(conn, """SELECT a.appointment_id, a.shipment_id, a.facility_id, lower(a.service) AS starts_at, p.no_show_grace_min
                        FROM ops.appointments a
                        JOIN ops.facility_policy p USING (facility_id)
                        JOIN ops.shipments s USING (shipment_id)
                        WHERE a.is_current AND a.status = 'CONFIRMED' AND a.no_show_suspected_at IS NULL
                          AND p.no_show_grace_min IS NOT NULL
                          AND lower(a.service) + p.no_show_grace_min * interval '1 minute' <= %s
                          AND lower(a.service) + p.no_show_grace_min * interval '1 minute' > COALESCE(p.no_show_watch_from, '-infinity')
                          AND s.current_status NOT IN ('CANCELLED','COMPLETED','IN_DOCK')
                          AND NOT EXISTS (SELECT 1 FROM ops.checkins k WHERE k.shipment_id = a.shipment_id
                                          AND k.gate_in_ts IS NOT NULL AND k.gate_in_ts <= %s)
                          -- a truck that has told us it is late is late, not a no-show (it is already flagged at risk)
                          AND NOT EXISTS (SELECT 1 FROM ops.eta_events e WHERE e.shipment_id = a.shipment_id AND e.source_kind <> 'PLAN'
                                          AND e.recorded_ts <= %s AND COALESCE(e.eta_end, e.eta_start) > lower(a.service))
                          -- live mode: the snapshot's trucks have no arrival records after its 09:36 story moment, so their
                          -- absence is unobserved, not evidence; only bookings made at runtime are watched
                          AND (a.provenance = 'RUNTIME' OR (SELECT mode FROM ops.clock WHERE id = 1) = 'SCENARIO')
                        ORDER BY lower(a.service) FOR UPDATE OF a SKIP LOCKED""", now, now, now)
    flagged = []
    for a in due:
        reason = (f"no gate-in by {hm(a['starts_at'] + timedelta(minutes=a['no_show_grace_min']))} "
                  f"(slot {hm(a['starts_at'])} + {a['no_show_grace_min']} min facility grace)")
        conn.execute("""UPDATE ops.appointments SET no_show_suspected_at = %s,
                        at_risk_reason = concat_ws('; ', at_risk_reason, %s::text) WHERE appointment_id = %s""",
                     (now, f"no-show suspected: {reason}", a["appointment_id"]))
        audit(conn, SYSTEM, now, "flag_no_show", "appointment", a["appointment_id"], "NO_SHOW_SUSPECTED", {"reason": reason})
        c = open_case(conn, SYSTEM, a["shipment_id"], None, "NO_SHOW_SUSPECTED", f"No-show suspected: {reason}",
                      {"appointment_id": a["appointment_id"], "grace_min": a["no_show_grace_min"]})
        outbox(conn, now, "OPERATIONS_MESSAGE", a["facility_id"], a["shipment_id"], "DRIVER",
               {"text": f"We haven't seen your truck at the gate for your {hm(a['starts_at'])} booking. Your slot is still held "
                        f"for now; a coordinator will contact you. Reply here if you are on the way.",
                "case_id": c["case_id"], "from": "SetuHaul"}, f"NOSHOW:{a['appointment_id']}")
        flagged.append(a["appointment_id"])
    return flagged


def nudge_silent_drivers(conn, now) -> dict:
    """Worker step (idempotent): the assistant asked the driver something and nobody answered. Repeat that same question
    (model-written, not new text) at 10 and 20 minutes, then hand the trip to a coordinator. Never more than two nudges."""
    out = {"nudged": 0, "escalated": 0}
    for c in rows(conn, """SELECT c.conversation_id, c.shipment_id, c.state, t.text_raw, t.scenario_ts
                           FROM ops.conversations c
                           JOIN LATERAL (SELECT role, text_raw, scenario_ts FROM ops.chat_turns x WHERE x.conversation_id = c.conversation_id
                                         AND x.role IN ('DRIVER','ASSISTANT') ORDER BY turn_id DESC LIMIT 1) t ON true
                           WHERE c.status = 'ACTIVE' AND c.shipment_id IS NOT NULL AND t.role = 'ASSISTANT'
                             AND rtrim(t.text_raw) LIKE '%%?' AND t.scenario_ts <= %s
                           FOR UPDATE OF c SKIP LOCKED""", now - timedelta(minutes=NUDGE_AFTER_MIN[0])):
        st = c["state"] or {}
        asked_at = c["scenario_ts"].isoformat()
        nudges = st.get("nudges", {}) if st.get("nudges", {}).get("asked_at") == asked_at else {"asked_at": asked_at, "count": 0}
        silent = (now - c["scenario_ts"]).total_seconds() / 60
        if nudges["count"] < len(NUDGE_AFTER_MIN) and silent >= NUDGE_AFTER_MIN[nudges["count"]]:
            nudges["count"] += 1
            conn.execute("""INSERT INTO ops.chat_turns (conversation_id, role, text_raw, text_redacted, mode, idem_key, scenario_ts)
                            VALUES (%s,'SYSTEM',%s,%s,'TEMPLATE',%s,%s) ON CONFLICT DO NOTHING""",
                         (c["conversation_id"], f"Reminder: {c['text_raw']}", f"Reminder: {c['text_raw']}",
                          f"nudge:{asked_at}:{nudges['count']}", now))
            out["nudged"] += 1
        elif nudges["count"] >= len(NUDGE_AFTER_MIN) and silent >= ESCALATE_AFTER_MIN and not nudges.get("escalated"):
            case = open_case(conn, SYSTEM, c["shipment_id"], c["conversation_id"], "DRIVER_UNRESPONSIVE",
                             f"No reply for {int(silent)} min after two reminders", {"last_question": c["text_raw"]})
            conn.execute("UPDATE ops.cases SET driver_followups = %s WHERE case_id = %s", (nudges["count"], case["case_id"]))
            nudges["escalated"] = True
            out["escalated"] += 1
        else:
            continue
        conn.execute("UPDATE ops.conversations SET state = state || jsonb_build_object('nudges', %s::jsonb) WHERE conversation_id = %s",
                     (Jsonb(nudges), c["conversation_id"]))
    return out


def confirm_no_show(conn, ctx: Ctx, case_id: str) -> dict:
    """Coordinator decision: mark the flagged booking NO_SHOW and free its dock, in one transaction."""
    with conn.transaction():
        c = _case_for_coordinator(conn, ctx, case_id, lock=True)
        now = clock_now(conn)
        if c["status"] == "RESOLVED":
            raise DomainError("CASE_RESOLVED", 409, "Case already resolved")
        a = one(conn, """SELECT * FROM ops.appointments WHERE appointment_id = %s FOR UPDATE""", c["context"].get("appointment_id"))
        if c["trigger"] != "NO_SHOW_SUSPECTED" or not a or a["no_show_suspected_at"] is None:
            raise DomainError("NOT_A_NO_SHOW_CASE", 409, "This case has no flagged booking to confirm as a no-show")
        if not (a["is_current"] and a["status"] == "CONFIRMED"):
            raise DomainError("BOOKING_CHANGED", 409, f"Booking is now {a['status']}; nothing to confirm", {"status": a["status"]})
        if one(conn, "SELECT 1 AS x FROM ops.checkins WHERE shipment_id = %s AND gate_in_ts IS NOT NULL AND gate_in_ts <= %s",
               a["shipment_id"], now):
            raise DomainError("TRUCK_ARRIVED", 409, "The truck has gated in since the flag; resolve the case instead")
        conn.execute("UPDATE ops.appointments SET status = 'NO_SHOW', is_current = false WHERE appointment_id = %s", (a["appointment_id"],))
        conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE appointment_id = %s AND state = 'ACTIVE'",
                     (a["appointment_id"],))
        bump(conn, a["facility_id"])
        outcome = f"No-show confirmed by {ctx.principal['principal_id']}; dock released. Ask for a new slot when you know your arrival time."
        conn.execute("UPDATE ops.cases SET status = 'RESOLVED', outcome = %s, updated_scenario = %s WHERE case_id = %s",
                     (outcome, now, case_id))
        _tell_driver(conn, now, c, f"Your {hm(a['service'].lower)} booking was marked as a no-show and the dock released. "
                                   f"Message here with your new arrival time and we'll find a slot.", f"NOSHOW-CONFIRMED:{case_id}")
        audit(conn, ctx, now, "confirm_no_show", "appointment", a["appointment_id"], "NO_SHOW", {"case_id": case_id})
        return {**case_view(one(conn, "SELECT * FROM ops.cases WHERE case_id = %s", case_id)), "appointment_status": "NO_SHOW"}


def case_detail(conn, ctx: Ctx, case_id: str) -> dict:
    c = _case_for_coordinator(conn, ctx, case_id)
    sid = c["shipment_id"]
    s = one(conn, """SELECT shipment_id, order_reference, priority_code, load_weight_kg, required_dock_type, temperature_control_required,
                     expected_unload_min, current_status, verified_gvw_kg, gvw_provenance FROM ops.shipments WHERE shipment_id = %s""", sid)
    etas = rows(conn, """SELECT eta_event_id, source_kind, precision, eta_start, eta_end, confidence, event_ts, recorded_ts, source_ref, provenance
                         FROM ops.eta_events WHERE shipment_id = %s ORDER BY recorded_ts""", sid)
    for e in etas:
        for k in ("eta_start", "eta_end", "event_ts", "recorded_ts"):
            e[k] = hm(e[k]) if e[k] else None
    appts = rows(conn, """SELECT appointment_id, status, is_current, d.dock_code,
                          to_char(lower(service) AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') || '–' ||
                          to_char(upper(service) AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') AS local,
                          at_risk_reason, quarantine_reason, a.provenance
                          FROM ops.appointments a JOIN ops.docks d USING (dock_id) WHERE shipment_id = %s ORDER BY booked_at""", sid)
    conv = one(conn, "SELECT state FROM ops.conversations WHERE conversation_id = %s", c["conversation_id"]) if c["conversation_id"] else None
    hist = rows(conn, """SELECT to_char(scenario_ts AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') AS at, actor, action, entity_id, outcome, detail
                         FROM ops.audit_log WHERE entity_id = %s OR detail->>'hold_id' IN (SELECT hold_id FROM ops.holds WHERE shipment_id = %s)
                         OR entity_id IN (SELECT appointment_id FROM ops.appointments WHERE shipment_id = %s)
                         OR (entity = 'shipment' AND entity_id = %s) ORDER BY audit_id""", case_id, sid, sid, sid)
    return {"case": {**case_view(c), "context": c["context"], "outcome": c["outcome"], "facility_id": c["facility_id"],
                     "shipment_id": sid, "conversation_id": c["conversation_id"]},
            "shipment": s, "eta_provenance": etas, "appointments": appts,
            "driver_constraints": (conv or {}).get("state", {}).get("constraints") if conv else None,
            "rejected_options": c["context"].get("blocked", []), "audit": hist}

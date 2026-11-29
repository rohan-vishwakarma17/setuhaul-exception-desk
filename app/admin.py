"""Master data and operations entered at runtime: drivers (+ sign-in link), vehicles, shipments, docks, facility hours,
gate/dock progress and cancellations. Everything is provenance RUNTIME, survives the daily base reload, and goes
through the same feasibility check, booking transaction, audit and worker as the seed data.

Who may do what (decision 2026-11-29): coordinators act for their own facility (shipments, docks, hours, check-ins);
drivers and vehicles are carrier-level and any coordinator may add them; the demo admin may do everything.
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta

from psycopg.types.range import Range

from app import live
from app.booking import Ctx, DomainError, audit, bump, clock_now, facility_scope, one, redact_contact, rows
from app.feasibility import IST, hm

STAFF = ("COORDINATOR", "DEMO_ADMIN")
PRIORITY_RANK = {"CRITICAL": 4, "HIGH": 3, "NORMAL": 2, "LOW": 1}
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _staff(ctx: Ctx) -> None:
    if ctx.principal["role"] not in STAFF + ("REVIEWER",):      # reviewers: reads only (writes refused in api.ctx)
        raise DomainError("FORBIDDEN", 403, "Coordinator or admin only")


def _next_id(conn, table: str, col: str, prefix: str, width: int = 3) -> str:
    """Readable sequential ids (DRV016, VEH016, SHP1022) under a transaction-scoped lock."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"id:{table}",))
    n = conn.execute(f"""SELECT COALESCE(max(substring({col} FROM '^{prefix}([0-9]+)$')::int), 0) + 1 FROM ops.{table}""").fetchone()[0]
    return f"{prefix}{n:0{width}d}"


def _text(v, name, lo=1, hi=120) -> str:
    v = (v or "").strip()
    if not lo <= len(v) <= hi:
        raise DomainError("BAD_FIELD", 422, f"{name} must be {lo}-{hi} characters", {"field": name})
    return v


# ---------------------------------------------------------------------------------------------------- drivers
def list_drivers(conn, ctx: Ctx) -> list[dict]:
    _staff(ctx)
    return [redact_contact(ctx, d) for d in rows(conn, """SELECT d.driver_id, d.carrier_id, d.display_name, d.phone, d.email, d.active, d.provenance,
                         (SELECT count(*) FROM ops.shipments s WHERE s.driver_id = d.driver_id
                          AND s.current_status NOT IN ('CANCELLED','COMPLETED')) AS open_trips
                         FROM ops.drivers d ORDER BY d.driver_id""")]


def create_driver(conn, ctx: Ctx, display_name: str, phone: str, carrier_id: str | None, email: str | None) -> dict:
    _staff(ctx)
    name, phone = _text(display_name, "display_name", 2, 80), _text(phone, "phone", 6, 20)
    email = (email or "").strip().lower() or None
    if email and not EMAIL.match(email):
        raise DomainError("BAD_FIELD", 422, "email is not a valid address", {"field": "email"})
    with conn.transaction():
        if email and one(conn, "SELECT 1 AS x FROM ops.drivers WHERE email = %s", email):
            raise DomainError("DUPLICATE", 409, "A driver with that email already exists")
        did = _next_id(conn, "drivers", "driver_id", "DRV")
        now = clock_now(conn)
        conn.execute("""INSERT INTO ops.drivers (driver_id, carrier_id, provenance, display_name, phone, email)
                        VALUES (%s,%s,'RUNTIME',%s,%s,%s)""", (did, (carrier_id or "").strip() or None, name, phone, email))
        conn.execute("INSERT INTO ops.principals VALUES (%s,'DRIVER',%s,NULL,%s,'RUNTIME')", (f"driver:{did}", did, did))
        if email:      # sign-in: this Supabase account (by verified email) becomes this driver, and only this driver
            conn.execute("""INSERT INTO meta.auth_links (email, template_principal_id) VALUES (%s,%s)
                            ON CONFLICT (email) DO UPDATE SET template_principal_id = EXCLUDED.template_principal_id""",
                         (email, f"driver:{did}"))
        live.add_pii_terms(conn)
        audit(conn, ctx, now, "create_driver", "driver", did, "CREATED", {"email_linked": bool(email)})
    return {"driver_id": did, "principal_id": f"driver:{did}", "sign_in_linked": bool(email)}


def update_driver(conn, ctx: Ctx, driver_id: str, fields: dict) -> dict:
    _staff(ctx)
    with conn.transaction():
        d = one(conn, "SELECT * FROM ops.drivers WHERE driver_id = %s FOR UPDATE", driver_id)
        if not d:
            raise DomainError("UNKNOWN_DRIVER", 404, "No such driver")
        sets, vals = [], []
        if "display_name" in fields:
            sets.append("display_name = %s"); vals.append(_text(fields["display_name"], "display_name", 2, 80))  # noqa: E702
        if "phone" in fields:
            sets.append("phone = %s"); vals.append(_text(fields["phone"], "phone", 6, 20))  # noqa: E702
        if "active" in fields:
            sets.append("active = %s"); vals.append(bool(fields["active"]))  # noqa: E702
        if "email" in fields and fields["email"]:
            email = fields["email"].strip().lower()
            if not EMAIL.match(email):
                raise DomainError("BAD_FIELD", 422, "email is not a valid address", {"field": "email"})
            sets.append("email = %s"); vals.append(email)  # noqa: E702
            conn.execute("""INSERT INTO meta.auth_links (email, template_principal_id) VALUES (%s,%s)
                            ON CONFLICT (email) DO UPDATE SET template_principal_id = EXCLUDED.template_principal_id""",
                         (email, f"driver:{driver_id}"))
        if not sets:
            raise DomainError("NOTHING_TO_UPDATE", 422, "No editable fields given")
        prov = "RUNTIME" if d["provenance"] == "RUNTIME" else "RUNTIME_EDITED"
        conn.execute(f"UPDATE ops.drivers SET {', '.join(sets)}, provenance = %s WHERE driver_id = %s", (*vals, prov, driver_id))
        live.add_pii_terms(conn)
        audit(conn, ctx, clock_now(conn), "update_driver", "driver", driver_id, "UPDATED", {"fields": sorted(fields)})
    return {"driver_id": driver_id, "updated": sorted(fields)}


# ---------------------------------------------------------------------------------------------------- vehicles
def list_vehicles(conn, ctx: Ctx) -> list[dict]:
    _staff(ctx)
    return rows(conn, "SELECT * FROM ops.vehicles ORDER BY vehicle_id")


def create_vehicle(conn, ctx: Ctx, registration: str, vehicle_type: str, max_gvw_kg: int | None, refrigerated: bool,
                   carrier_id: str | None) -> dict:
    _staff(ctx)
    reg = re.sub(r"\s+", "", _text(registration, "registration", 4, 15)).upper()
    if max_gvw_kg is not None and not 1000 <= max_gvw_kg <= 60000:
        raise DomainError("BAD_FIELD", 422, "max_gvw_kg must be 1,000-60,000", {"field": "max_gvw_kg"})
    with conn.transaction():
        if one(conn, "SELECT 1 AS x FROM ops.vehicles WHERE registration = %s", reg):
            raise DomainError("DUPLICATE", 409, "A vehicle with that registration already exists")
        vid = _next_id(conn, "vehicles", "vehicle_id", "VEH")
        conn.execute("""INSERT INTO ops.vehicles (vehicle_id, carrier_id, registration, vehicle_type, max_gvw_kg, refrigerated, provenance)
                        VALUES (%s,%s,%s,%s,%s,%s,'RUNTIME')""",
                     (vid, (carrier_id or "").strip() or None, reg, _text(vehicle_type, "vehicle_type", 2, 30), max_gvw_kg, refrigerated))
        live.add_pii_terms(conn)
        audit(conn, ctx, clock_now(conn), "create_vehicle", "vehicle", vid, "CREATED")
    return {"vehicle_id": vid, "registration": reg}


# ---------------------------------------------------------------------------------------------------- shipments
def list_shipments(conn, ctx: Ctx, facility_id: str) -> list[dict]:
    facility_scope(ctx, facility_id, STAFF)
    out = rows(conn, """SELECT s.shipment_id, s.order_reference, s.driver_id, d.display_name AS driver_name, s.vehicle_id,
                        s.priority_code, s.load_weight_kg, s.required_dock_type, s.temperature_control_required, s.expected_unload_min,
                        s.current_status, s.original_eta_ts, s.verified_gvw_kg, s.provenance,
                        a.appointment_id, a.status AS appointment_status, k.dock_code, lower(a.service) AS appt_start, upper(a.service) AS appt_end,
                        c.gate_in_ts, c.dock_in_ts, c.gate_out_ts, a.at_risk_reason,
                        le.eta AS latest_eta_ts, le.source_kind AS latest_eta_source, r.earliest_start AS req_earliest,
                        r.latest_finish AS req_latest
                        FROM ops.shipments s JOIN ops.drivers d USING (driver_id)
                        LEFT JOIN LATERAL (SELECT COALESCE(e.eta_end, e.eta_start) AS eta, e.source_kind FROM ops.eta_events e
                                           WHERE e.shipment_id = s.shipment_id AND e.source_kind <> 'PLAN'
                                           ORDER BY e.recorded_ts DESC LIMIT 1) le ON true
                        LEFT JOIN LATERAL (SELECT earliest_start, latest_finish FROM ops.requests x WHERE x.shipment_id = s.shipment_id
                                           AND x.state IN ('OPEN','ESCALATED') ORDER BY requested_at DESC LIMIT 1) r ON true
                        LEFT JOIN ops.appointments a ON a.shipment_id = s.shipment_id AND a.is_current
                             AND a.status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
                        LEFT JOIN ops.docks k ON k.dock_id = a.dock_id
                        LEFT JOIN ops.checkins c ON c.shipment_id = s.shipment_id
                        WHERE s.destination_facility_id = %s ORDER BY s.original_eta_ts""", facility_id)
    for s in out:
        for k in ("original_eta_ts", "appt_start", "appt_end", "gate_in_ts", "dock_in_ts", "gate_out_ts", "latest_eta_ts", "req_earliest", "req_latest"):
            s[k + "_local"] = s[k].astimezone(IST).strftime("%d %b %H:%M") if s[k] else None
    return out


def create_shipment(conn, ctx: Ctx, f: dict) -> dict:
    """A new trip. Validated against the driver, vehicle and facility; a planned arrival becomes a PLAN ETA event.
    Booking a dock is a separate step through the normal options → select path (same rules as everyone else)."""
    fid = f.get("destination_facility_id")
    facility_scope(ctx, fid, STAFF)
    weight, unload = int(f.get("load_weight_kg") or 0), int(f.get("expected_unload_min") or 0)
    if not 100 <= weight <= 45000:
        raise DomainError("BAD_FIELD", 422, "load_weight_kg must be 100-45,000", {"field": "load_weight_kg"})
    if not 15 <= unload <= 240:
        raise DomainError("BAD_FIELD", 422, "expected_unload_min must be 15-240", {"field": "expected_unload_min"})
    prio = f.get("priority_code") or "NORMAL"
    if prio not in PRIORITY_RANK:
        raise DomainError("BAD_FIELD", 422, "priority_code must be CRITICAL, HIGH, NORMAL or LOW", {"field": "priority_code"})
    eta = f.get("planned_arrival")
    if not isinstance(eta, datetime):
        raise DomainError("BAD_FIELD", 422, "planned_arrival is required", {"field": "planned_arrival"})
    reefer = bool(f.get("temperature_control_required"))
    with conn.transaction():
        now = clock_now(conn)
        if eta < now - timedelta(hours=12):
            raise DomainError("BAD_FIELD", 422, "planned_arrival is more than 12 hours in the past", {"field": "planned_arrival"})
        d = one(conn, "SELECT * FROM ops.drivers WHERE driver_id = %s", f.get("driver_id"))
        if not d or not d["active"]:
            raise DomainError("BAD_FIELD", 422, "driver not found or inactive", {"field": "driver_id"})
        v = one(conn, "SELECT * FROM ops.vehicles WHERE vehicle_id = %s", f.get("vehicle_id"))
        if not v or not v["active"]:
            raise DomainError("BAD_FIELD", 422, "vehicle not found or inactive", {"field": "vehicle_id"})
        if reefer and not v["refrigerated"]:
            raise DomainError("BAD_FIELD", 422, f"{v['registration']} is not refrigerated", {"field": "vehicle_id"})
        if v["max_gvw_kg"] and weight > v["max_gvw_kg"]:
            raise DomainError("BAD_FIELD", 422, f"load {weight:,} kg exceeds the vehicle's {v['max_gvw_kg']:,} kg capacity", {"field": "load_weight_kg"})
        heavy = one(conn, "SELECT heavy_threshold_kg AS h FROM ops.facility_policy WHERE facility_id = %s", fid)["h"]
        dock_type = "REEFER" if reefer else ("HEAVY" if heavy and weight > heavy else (f.get("required_dock_type") or "STANDARD"))
        if dock_type not in ("STANDARD", "REEFER", "HEAVY"):
            raise DomainError("BAD_FIELD", 422, "required_dock_type must be STANDARD, REEFER or HEAVY", {"field": "required_dock_type"})
        gvw = f.get("verified_gvw_kg")
        sid = _next_id(conn, "shipments", "shipment_id", "SHP", 4)
        ref = (f.get("order_reference") or "").strip() or f"ORD-{now.astimezone(IST):%y%m%d}-{sid[3:]}"
        if one(conn, "SELECT 1 AS x FROM ops.shipments WHERE order_reference = %s", ref):
            raise DomainError("DUPLICATE", 409, "That order reference already exists")
        status = "IN_TRANSIT" if f.get("departed") else "ASSIGNED"
        conn.execute("""INSERT INTO ops.shipments VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'RUNTIME')""",
                     (sid, ref, d["driver_id"], v["vehicle_id"], fid, weight, dock_type, reefer, prio, PRIORITY_RANK[prio], unload,
                      status, eta, int(gvw) if gvw else None,
                      f"OPERATOR_ENTERED by {ctx.principal['principal_id']} at {hm(now)}" if gvw else None))
        conn.execute("""INSERT INTO ops.eta_events VALUES (%s,%s,'PLAN','POINT',%s,%s,'MEDIUM',NULL,%s,%s,'coordinator entry','planned arrival','RUNTIME')""",
                     (f"PLAN-{sid}", sid, eta, eta, now, now))
        bump(conn, fid)
        from app.worker import enqueue_batch
        enqueue_batch(conn, fid, now, f"NEW_SHIPMENT:{sid}")
        audit(conn, ctx, now, "create_shipment", "shipment", sid, "CREATED", {"driver_id": d["driver_id"], "dock_type": dock_type})
    return {"shipment_id": sid, "order_reference": ref, "required_dock_type": dock_type, "status": status}


def cancel_shipment(conn, ctx: Ctx, sid: str, reason: str) -> dict:
    reason = _text(reason, "reason", 3, 200)
    with conn.transaction():
        s = one(conn, "SELECT * FROM ops.shipments WHERE shipment_id = %s FOR UPDATE", sid)
        if not s:
            raise DomainError("UNKNOWN_SHIPMENT", 404, "No such shipment")
        facility_scope(ctx, s["destination_facility_id"], STAFF)
        if s["current_status"] in ("CANCELLED", "COMPLETED"):
            raise DomainError("TRIP_CLOSED", 409, f"Shipment is already {s['current_status'].lower()}")
        now = clock_now(conn)
        conn.execute("UPDATE ops.shipments SET current_status = 'CANCELLED' WHERE shipment_id = %s", (sid,))
        for a in rows(conn, """UPDATE ops.appointments SET status = 'CANCELLED', is_current = false, cancelled_at = %s, cancellation_reason = %s
                               WHERE shipment_id = %s AND is_current AND status IN ('PENDING_CONFIRMATION','CONFIRMED') RETURNING appointment_id""",
                      now, reason, sid):
            conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE appointment_id = %s AND state = 'ACTIVE'", (a["appointment_id"],))
        for h in rows(conn, """UPDATE ops.holds SET state = 'RELEASED', decided_at = %s, decided_by = %s WHERE shipment_id = %s
                               AND state IN ('HELD','AWAITING_WAREHOUSE') RETURNING hold_id""", now, ctx.principal["principal_id"], sid):
            conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE hold_id = %s AND state = 'ACTIVE'", (h["hold_id"],))
        bump(conn, s["destination_facility_id"])
        audit(conn, ctx, now, "cancel_shipment", "shipment", sid, "CANCELLED", {"reason": reason})
    return {"shipment_id": sid, "status": "CANCELLED"}


def checkin(conn, ctx: Ctx, sid: str, step: str, dock_id: str | None) -> dict:
    if step not in live.CHECKIN_COL:
        raise DomainError("BAD_FIELD", 422, "step must be GATE_IN, DOCK_IN, UNLOAD_START, UNLOAD_END or GATE_OUT", {"field": "step"})
    with conn.transaction():
        s = one(conn, "SELECT destination_facility_id AS f FROM ops.shipments WHERE shipment_id = %s", sid)
        if not s:
            raise DomainError("UNKNOWN_SHIPMENT", 404, "No such shipment")
        facility_scope(ctx, s["f"], STAFF)
        if step == "DOCK_IN":
            appt = one(conn, """SELECT dock_id FROM ops.appointments WHERE shipment_id = %s AND is_current
                                AND status IN ('CONFIRMED','PENDING_CONFIRMATION','IN_PROGRESS')""", sid)
            dock_id = dock_id or (appt and appt["dock_id"])
            if not dock_id or not one(conn, "SELECT 1 AS x FROM ops.docks WHERE dock_id = %s AND facility_id = %s", dock_id, s["f"]):
                raise DomainError("BAD_FIELD", 422, "dock_id required (no current booking) and must belong to this facility", {"field": "dock_id"})
        from app.worker import enqueue_batch
        now = clock_now(conn)
        result = live.record_checkin(conn, ctx, sid, step, now, dock_id=dock_id, enqueue=enqueue_batch)
    return {"shipment_id": sid, "step": step, "result": result, "at_local": hm(now)}


# ---------------------------------------------------------------------------------------------------- docks, hours
def facility_setup(conn, ctx: Ctx, facility_id: str) -> dict:
    facility_scope(ctx, facility_id, STAFF)
    f = one(conn, "SELECT * FROM ops.facilities WHERE facility_id = %s", facility_id)
    docks = rows(conn, "SELECT * FROM ops.docks WHERE facility_id = %s ORDER BY dock_code", facility_id)
    out = rows(conn, """SELECT o.outage_id, d.dock_code, o.kind, lower(o.during) AS s, upper(o.during) AS e, o.reason, o.provenance
                        FROM ops.outages o JOIN ops.docks d USING (dock_id) WHERE d.facility_id = %s AND upper(o.during) > %s
                        ORDER BY lower(o.during)""", facility_id, clock_now(conn))
    for o in out:
        o["local"] = f"{o['s'].astimezone(IST):%d %b %H:%M}–{o['e'].astimezone(IST):%H:%M}"
    return {"facility": {k: (v.strftime("%H:%M") if isinstance(v, time) else v) for k, v in f.items()}, "docks": docks, "outages": out}


def create_dock(conn, ctx: Ctx, facility_id: str, dock_code: str, dock_type: str, refrigerated: bool, max_weight: int) -> dict:
    facility_scope(ctx, facility_id, STAFF)
    code = _text(dock_code, "dock_code", 1, 8).upper()
    if not re.fullmatch(r"[A-Z0-9]+", code):
        raise DomainError("BAD_FIELD", 422, "dock_code: letters and digits only", {"field": "dock_code"})
    if dock_type not in ("STANDARD", "REEFER", "HEAVY"):
        raise DomainError("BAD_FIELD", 422, "dock_type must be STANDARD, REEFER or HEAVY", {"field": "dock_type"})
    if not 1000 <= int(max_weight) <= 80000:
        raise DomainError("BAD_FIELD", 422, "max_vehicle_weight_kg must be 1,000-80,000", {"field": "max_vehicle_weight_kg"})
    short = facility_id.split("-")[1] if facility_id.count("-") >= 2 else facility_id
    did = f"DOCK-{short}-{code}"
    with conn.transaction():
        if one(conn, "SELECT 1 AS x FROM ops.docks WHERE dock_id = %s OR (facility_id = %s AND dock_code = %s)", did, facility_id, code):
            raise DomainError("DUPLICATE", 409, "That dock already exists")
        conn.execute("INSERT INTO ops.docks VALUES (%s,%s,%s,%s,%s,%s,'RUNTIME')",
                     (did, facility_id, code, dock_type, bool(refrigerated or dock_type == "REEFER"), int(max_weight)))
        now = clock_now(conn)
        added = live.ensure_slots(conn, live.today_ist(now), live.today_ist(now) + timedelta(days=live.SLOT_DAYS_AHEAD), facility_id)
        bump(conn, facility_id)
        audit(conn, ctx, now, "create_dock", "dock", did, "CREATED", {"slots": added})
    return {"dock_id": did, "slots_published": added}


def update_hours(conn, ctx: Ctx, facility_id: str, first_slot: time, last_slot_start: time, slot_minutes: int) -> dict:
    facility_scope(ctx, facility_id, STAFF)
    if not 15 <= slot_minutes <= 240:
        raise DomainError("BAD_FIELD", 422, "slot_minutes must be 15-240", {"field": "slot_minutes"})
    if last_slot_start < first_slot:
        raise DomainError("BAD_FIELD", 422, "last slot must start after the first", {"field": "last_slot_start"})
    with conn.transaction():
        f = one(conn, "SELECT * FROM ops.facilities WHERE facility_id = %s FOR UPDATE", facility_id)
        prov = "RUNTIME" if f["provenance"] == "RUNTIME" else "RUNTIME_EDITED"
        conn.execute("""UPDATE ops.facilities SET first_slot = %s, last_slot_start = %s, slot_minutes = %s, provenance = %s
                        WHERE facility_id = %s""", (first_slot, last_slot_start, slot_minutes, prov, facility_id))
        r = live.regenerate_future_slots(conn, facility_id)
        bump(conn, facility_id)
        audit(conn, ctx, clock_now(conn), "update_hours", "facility", facility_id, "UPDATED",
              {"first": first_slot.isoformat(), "last": last_slot_start.isoformat(), "minutes": slot_minutes, **r})
    return {"facility_id": facility_id, **r}


def outage(conn, ctx: Ctx, dock_id: str, start: datetime, end: datetime, reason: str, kind: str) -> dict:
    from app import booking
    if kind not in ("BREAKDOWN", "MAINTENANCE", "CAPACITY_REDUCTION"):
        raise DomainError("BAD_FIELD", 422, "kind must be BREAKDOWN, MAINTENANCE or CAPACITY_REDUCTION", {"field": "kind"})
    with conn.transaction():
        d = one(conn, "SELECT * FROM ops.docks WHERE dock_id = %s", dock_id)
        if not d:
            raise DomainError("UNKNOWN_DOCK", 404, "No such dock")
        facility_scope(ctx, d["facility_id"], STAFF)
        return booking.record_outage(conn, ctx, d, Range(start, end, "[)"), _text(reason, "reason", 3, 200), kind=kind)

"""Presentation cast: 13 extra drivers (each with a vehicle) and 14 trips covering every situation the desk handles,
rebuilt for today on every base reload when SETUHAUL_DEMO_CAST=1 (set on the hosted deployment; off locally and in tests).

Everything goes through the product's own services (create driver/vehicle/shipment, get_options → select_option,
record_eta, gate check-ins), so bookings obey the same rules and audit as a real driver. Drivers and vehicles are created
once and reused (matched by phone / registration). The trips (order reference ORD-DX-*) and the cast drivers' chats are
deleted and rebuilt relative to the story clock on each reload, so — like the seed drivers — a visitor's activity is reset
nightly. Verified gross weights are estimated (tare by vehicle type + load), as the seed does for its committable trips.
Product decision 2026-12-05 (docs/03 addendum).
"""
from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta

import psycopg

from app import admin, booking
from app.booking import Ctx, DomainError, clock_now, one
from app.feasibility import IST, Constraints
from app.settings import pg_kwargs, settings

ADMIN = Ctx({"principal_id": "admin", "role": "DEMO_ADMIN", "facility_id": None}, "demo-cast")
JAI, GGN = "FAC-JAI-01", "FAC-GGN-01"
REF = "ORD-DX-"

# name, phone, carrier, (registration, vehicle type, max GVW kg, refrigerated)
CAST = [
    ("Suresh Bairwa",      "+919000010018", "CAR001", ("RJ14DX5118", "32FT_SXL", 15000, False)),
    ("Harpreet Kaur",      "+919000010019", "CAR003", ("PB65DX5119", "32FT_MXL", 21500, False)),
    ("Faizan Qureshi",     "+919000010020", "CAR002", ("RJ14DX5120", "REEFER_32", 18000, True)),
    ("Bhupendra Rathore",  "+919000010021", "CAR004", ("RJ19DX5121", "HEAVY_40", 32000, False)),
    ("Lokesh Meghwal",     "+919000010022", "CAR001", ("RJ32DX5122", "20FT", 9000, False)),
    ("Anil Kumawat",       "+919000010023", "CAR002", ("RJ14DX5123", "32FT_MXL", 21000, False)),
    ("Sunita Devi",        "+919000010024", "CAR003", ("HR26DX5124", "32FT_SXL", 14800, False)),
    ("Rakesh Tanwar",      "+919000010025", "CAR004", ("HR55DX5125", "32FT_SXL", 15000, False)),
    ("Javed Ansari",       "+919000010026", "CAR001", ("UP14DX5126", "32FT_MXL", 22000, False)),
    ("Dinesh Godara",      "+919000010027", "CAR002", ("RJ07DX5127", "32FT_SXL", 14500, False)),
    ("Prakash Verma",      "+919000010028", "CAR003", ("RJ14DX5128", "32FT_SXL", 15000, False)),
    ("Naveen Shekhawat",   "+919000010029", "CAR004", ("RJ23DX5129", "32FT_SXL", 15000, False)),
    ("Om Prakash Saini",   "+919000010030", "CAR001", ("RJ14DX5130", "32FT_SXL", 14800, False)),
]
PHONES = [c[1] for c in CAST]

# estimated tare by vehicle type: verified GVW = tare + load, entered as an operator would; without it a booking can
# only be held, never confirmed (GROSS_WEIGHT unresolved)
TARE = {"20FT": 4000, "32FT_SXL": 5500, "32FT_MXL": 7000, "REEFER_32": 7500, "HEAVY_40": 6500}


def enabled() -> bool:
    return os.environ.get("SETUHAUL_DEMO_CAST") == "1"


def _at(now: datetime, minutes: int) -> datetime:
    """now + minutes, rounded down to 5 minutes."""
    t = now + timedelta(minutes=minutes)
    return t.replace(second=0, microsecond=0) - timedelta(minutes=t.minute % 5)


def _day(now: datetime, plus: int, hh: int, mm: int = 0) -> datetime:
    d = now.astimezone(IST).date() + timedelta(days=plus)
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)


def trips(now: datetime) -> list[dict]:
    """d = index into CAST. steps: "book" (earliest window from the planned arrival), "eta:<min>" (driver-declared delay
    after the planned arrival), "range:<from>-<to>" (low-confidence range from now), "gate" / "dock" / "unload"."""
    return [
        dict(d=0, f=JAI, kg=13000, unload=60, prio="NORMAL", dep=True, eta=_at(now, 50), steps=["book"],
             story="On time, confirmed window", ask="Where is my slot and which gate do I use?"),
        dict(d=1, f=JAI, kg=18000, unload=70, prio="HIGH", dep=True, eta=_at(now, 40), steps=["book", "eta:150"],
             story="Booked, now 2.5 h late: booking at risk", ask="Traffic jam at Shahpura, I will be about 2 hours late. Can you move my slot?"),
        dict(d=2, f=JAI, kg=14000, unload=55, prio="HIGH", reefer=True, dep=True, eta=_at(now, 90), steps=["book"],
             story="Reefer load, booked on the refrigerated dock", ask="Mera reefer load hai, dock D5 confirm hai kya?"),
        dict(d=3, f=JAI, kg=28000, unload=90, prio="NORMAL", dep=True, eta=_at(now, 165), steps=[],
             story="28 t heavy load, no booking yet (only the heavy dock fits)", ask="I have 28 tonnes, reaching around 12:30. Give me a slot."),
        dict(d=5, f=JAI, kg=16000, unload=60, prio="NORMAL", dep=True, eta=_at(now, -20), steps=["book", "gate", "dock", "unload"],
             story="In the dock, unloading", ask="How long until unloading is finished?"),
        dict(d=4, f=JAI, kg=9000, unload=45, prio="LOW", dep=True, eta=_at(now, -10), steps=["book", "gate"],
             story="At the gate early, booked for later", ask="I am at the gate since 10 minutes, how long will it take?"),
        dict(d=6, f=GGN, kg=10000, unload=45, prio="NORMAL", dep=True, eta=_at(now, 120), steps=["book"],
             story="Gurugram (third-party): request sent for warehouse approval", ask="Has the warehouse accepted my slot?"),
        dict(d=7, f=GGN, kg=12000, unload=50, prio="HIGH", dep=True, eta=_at(now, 240), steps=[],
             story="Gurugram, no booking yet", ask="Reaching Gurugram cross-dock around 2 pm, need an unloading slot."),
        dict(d=8, f=JAI, kg=17000, unload=75, prio="CRITICAL", dep=True, eta=_at(now, 80), steps=[],
             story="CRITICAL priority, no booking yet", ask="Urgent pharma load, arriving in about one hour. Earliest slot please."),
        dict(d=9, f=JAI, kg=11000, unload=50, prio="NORMAL", dep=False, eta=_day(now, 0, 18, 30), steps=[],
             story="Not departed yet; evening arrival, no booking", ask="Leaving at 3 pm, reaching 6:30 pm. Is there a slot before 8?"),
        dict(d=10, f=JAI, kg=12500, unload=60, prio="NORMAL", dep=True, eta=_at(now, 210), steps=["book"],
             story="Two trips (Jaipur today, booked; Gurugram tomorrow, open): which one?", ask="I will be late by one hour."),
        dict(d=10, f=GGN, kg=9500, unload=45, prio="LOW", dep=False, eta=_day(now, 1, 10), steps=[],
             story="(second trip of the same driver, tomorrow)", ask=""),
        dict(d=11, f=JAI, kg=15000, unload=60, prio="NORMAL", dep=False, eta=_day(now, 1, 8, 30), steps=["book"],
             story="Booked for tomorrow morning", ask="Can I come tomorrow at 11 instead?"),
        dict(d=12, f=JAI, kg=12000, unload=55, prio="NORMAL", dep=True, eta=_at(now, 60), steps=["range:90-150"],
             story="Unsure delay (low-confidence range), no booking", ask="Stuck at the toll plaza, don't know how long, maybe 2 hours."),
    ]


def clear(conn) -> int:
    """Delete the cast's trips and the cast drivers' chats with everything hanging off them (foreign-key order).
    Runs in the caller's transaction, as the owner (the app role has no DELETE)."""
    sids = [r[0] for r in conn.execute("SELECT shipment_id FROM ops.shipments WHERE order_reference LIKE %s", (REF + "%",)).fetchall()]
    conn.execute("CREATE TEMP TABLE dx ON COMMIT DROP AS SELECT unnest(%s::text[]) AS sid", (sids,))
    conn.execute("""CREATE TEMP TABLE dx_conv ON COMMIT DROP AS SELECT conversation_id FROM ops.conversations
                    WHERE shipment_id IN (SELECT sid FROM dx)
                       OR driver_id IN (SELECT driver_id FROM ops.drivers WHERE phone = ANY(%s))""", (PHONES,))
    conn.execute("DELETE FROM ops.outbox WHERE shipment_id IN (SELECT sid FROM dx)")
    conn.execute("DELETE FROM ops.cases WHERE shipment_id IN (SELECT sid FROM dx) OR conversation_id IN (SELECT conversation_id FROM dx_conv)")
    conn.execute("DELETE FROM ops.chat_turns WHERE conversation_id IN (SELECT conversation_id FROM dx_conv)")
    conn.execute("DELETE FROM ops.conversations WHERE conversation_id IN (SELECT conversation_id FROM dx_conv)")
    conn.execute("DELETE FROM ops.claims WHERE shipment_id IN (SELECT sid FROM dx)")
    conn.execute("UPDATE ops.holds SET result_appointment_id = NULL, replaces_appointment_id = NULL WHERE shipment_id IN (SELECT sid FROM dx)")
    conn.execute("UPDATE ops.appointments SET superseded_by = NULL, replaced_appointment_id = NULL WHERE shipment_id IN (SELECT sid FROM dx)")
    for t in ("holds", "appointments", "quotes", "requests", "checkins", "eta_events", "shipments"):
        conn.execute(f"DELETE FROM ops.{t} WHERE shipment_id IN (SELECT sid FROM dx)")
    return len(sids)


def _ensure_cast(conn) -> list[dict]:
    out = []
    for name, phone, carrier, (reg, vtype, gvw, reefer) in CAST:
        d = one(conn, "SELECT driver_id FROM ops.drivers WHERE phone = %s", phone)
        did = d["driver_id"] if d else admin.create_driver(conn, ADMIN, name, phone, carrier, None)["driver_id"]
        v = one(conn, "SELECT vehicle_id FROM ops.vehicles WHERE registration = %s", reg)
        vid = v["vehicle_id"] if v else admin.create_vehicle(conn, ADMIN, reg, vtype, gvw, reefer, carrier)["vehicle_id"]
        conn.execute("UPDATE ops.drivers SET active = true WHERE driver_id = %s", (did,))
        out.append({"driver_id": did, "vehicle_id": vid, "name": name, "phone": phone, "reg": reg, "tare": TARE[vtype]})
    return out


def _driver(did: str) -> Ctx:
    return Ctx({"principal_id": f"driver:{did}", "role": "DRIVER", "driver_id": did, "facility_id": None}, f"demo-cast-{did}")


class _OwnerPool:
    """select_option takes a pool; give it fresh owner connections (the app's pool may not exist in a script)."""
    @contextmanager
    def connection(self):
        with psycopg.connect(settings.admin_database_url, **pg_kwargs(settings.admin_database_url)) as c:
            yield c


def _book(conn, did: str, sid: str, earliest: datetime) -> str:
    c = _driver(did)
    opts = booking.get_options(conn, c, sid, Constraints(earliest, None, "UNKNOWN"), 3)["options"]
    if not opts:
        return "no feasible window"
    r = booking.select_option(_OwnerPool(), c, opts[0]["quote_id"], uuid.uuid4().hex, True)
    r = r.get("body", r)                                   # idempotency envelope {http, body}
    if r.get("outcome") in (None, "REFUSED"):
        return f"booking refused: {r.get('code') or r.get('message')}"
    return f"{r['outcome']} {r.get('dock', '')} {r.get('local', '')} {r.get('day', '')}".strip()


def build() -> dict:
    """Create the cast (once) and today's trips. Call right after live.load_base() with the old trips cleared."""
    report = []
    with psycopg.connect(settings.admin_database_url, autocommit=True, **pg_kwargs(settings.admin_database_url)) as conn:
        cast = _ensure_cast(conn)
        now = clock_now(conn)
        for seq, t in enumerate(trips(now), start=1):
            p = cast[t["d"]]
            s = admin.create_shipment(conn, ADMIN, {
                "destination_facility_id": t["f"], "driver_id": p["driver_id"], "vehicle_id": p["vehicle_id"],
                "load_weight_kg": t["kg"], "expected_unload_min": t["unload"], "priority_code": t["prio"],
                "temperature_control_required": t.get("reefer", False), "planned_arrival": t["eta"], "departed": t["dep"],
                "verified_gvw_kg": t["kg"] + p["tare"], "order_reference": f"{REF}{now.astimezone(IST):%m%d}-{seq:02d}"})
            sid, notes = s["shipment_id"], []
            for step in t["steps"]:
                try:
                    if step == "book":
                        notes.append(_book(conn, p["driver_id"], sid, max(t["eta"], now)))
                    elif step.startswith("eta:"):
                        late = _at(t["eta"], int(step[4:]))
                        booking.record_eta(conn, _driver(p["driver_id"]), sid, late, None, "MEDIUM", "POINT", "traffic jam")
                        notes.append(f"ETA now {late.astimezone(IST):%H:%M}")
                    elif step.startswith("range:"):
                        a, b = (_at(now, int(x)) for x in step[6:].split("-"))
                        booking.record_eta(conn, _driver(p["driver_id"]), sid, a, b, "LOW", "RANGE", "stuck at toll")
                        notes.append(f"ETA {a.astimezone(IST):%H:%M}–{b.astimezone(IST):%H:%M} (low confidence)")
                    else:
                        step_name = {"gate": "GATE_IN", "dock": "DOCK_IN", "unload": "UNLOAD_START"}[step]
                        admin.checkin(conn, ADMIN, sid, step_name, None)
                        notes.append(step_name)
                except DomainError as e:
                    notes.append(f"{step} refused: {e.code}")
            report.append({**{k: v for k, v in t.items() if k != "steps"}, "sid": sid, "driver": p, "notes": notes,
                           "dock_type": s["required_dock_type"]})
    return {"drivers": [c["driver_id"] for c in cast], "trips": report, "clock": now}

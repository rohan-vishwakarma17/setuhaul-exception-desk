"""Reset to today and add a presentation cast: 13 extra drivers (each with a vehicle) and 14 trips covering every
situation the desk handles. Everything goes through the product's own services (create driver/vehicle/shipment,
get_options → select_option, record_eta, gate check-ins), so bookings obey the same rules and audit as a real driver.

  python scripts/demo_extras.py            # local dev database
  python scripts/demo_extras.py --hosted   # hosted Supabase database (+ registers the drivers' test phone numbers)

Re-runnable: drivers and vehicles are reused (matched by phone / registration); this script's earlier trips
(order reference ORD-DX-*) are deleted and rebuilt relative to the clock at the moment of the run, right after the
base reload. Run it shortly before presenting: the live clock restarts at the snapshot's 09:36.
Driver test codes are written to data/private/driver_test_logins.csv (git-ignored); nothing secret is printed.
"""
from __future__ import annotations

import csv
import os
import secrets
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
HOSTED = "--hosted" in sys.argv
if HOSTED:
    from scripts.deploy import dotenv, urls
    _session, _, _ = urls(dotenv())
    os.environ["ADMIN_DATABASE_URL"] = os.environ["DATABASE_URL"] = _session

import psycopg  # noqa: E402
from psycopg_pool import ConnectionPool  # noqa: E402

from app import admin, booking, live  # noqa: E402
from app.booking import Ctx, DomainError, clock_now, one  # noqa: E402
from app.feasibility import IST, Constraints  # noqa: E402
from app.settings import pg_kwargs, settings  # noqa: E402

ADMIN = Ctx({"principal_id": "admin", "role": "DEMO_ADMIN", "facility_id": None}, "demo-extras")
JAI, GGN = "FAC-JAI-01", "FAC-GGN-01"
LOGINS = ROOT / "data" / "private" / "driver_test_logins.csv"
CHEATSHEET = ROOT / "data" / "private" / "demo_cast.md"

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


# estimated tare by vehicle type: verified GVW = tare + load, entered as an operator would (the seed does the same
# for its committable trips, marked SYNTHETIC); without it a booking can only be held, never confirmed
TARE = {"20FT": 4000, "32FT_SXL": 5500, "32FT_MXL": 7000, "REEFER_32": 7500, "HEAVY_40": 6500}


def at(now: datetime, minutes: int) -> datetime:
    """now + minutes, rounded to 5 minutes."""
    t = now + timedelta(minutes=minutes)
    return t.replace(second=0, microsecond=0) - timedelta(minutes=t.minute % 5)


def tomorrow(now: datetime, hh: int, mm: int = 0) -> datetime:
    d = now.astimezone(IST).date() + timedelta(days=1)
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)


def today(now: datetime, hh: int, mm: int = 0) -> datetime:
    d = now.astimezone(IST).date()
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)


# (driver index, facility, kg, unload min, priority, reefer, departed, planned arrival(now), steps, story, try in chat)
# steps: "book" (earliest slot from planned arrival), "eta:<minutes>" (driver-declared delay),
#        "range:<from>-<to>" (low-confidence range), "gate" / "dock" / "unload" (gate progress)
def trips(now: datetime) -> list[dict]:
    return [
        dict(d=0, f=JAI, kg=13000, unload=60, prio="NORMAL", dep=True, eta=at(now, 50), steps=["book"],
             story="On time, confirmed window", ask="Where is my slot and which gate do I use?"),
        dict(d=1, f=JAI, kg=18000, unload=70, prio="HIGH", dep=True, eta=at(now, 40), steps=["book", "eta:150"],
             story="Booked, now 2.5 h late: booking at risk", ask="Traffic jam at Shahpura, I will be about 2 hours late. Can you move my slot?"),
        dict(d=2, f=JAI, kg=14000, unload=55, prio="HIGH", reefer=True, dep=True, eta=at(now, 90), steps=["book"],
             story="Reefer load, booked on the refrigerated dock", ask="Mera reefer load hai, dock D5 confirm hai kya?"),
        dict(d=3, f=JAI, kg=28000, unload=90, prio="NORMAL", dep=True, eta=at(now, 165), steps=[],
             story="28 t heavy load, no booking yet (needs the HEAVY dock)", ask="I have 28 tonnes, reaching around 12:30. Give me a slot."),
        dict(d=5, f=JAI, kg=16000, unload=60, prio="NORMAL", dep=True, eta=at(now, -20), steps=["book", "gate", "dock", "unload"],
             story="In the dock, unloading", ask="How long until unloading is finished?"),
        dict(d=4, f=JAI, kg=9000, unload=45, prio="LOW", dep=True, eta=at(now, -10), steps=["book", "gate"],
             story="At the gate, waiting for the dock", ask="I am at the gate since 10 minutes, how long will it take?"),
        dict(d=6, f=GGN, kg=10000, unload=45, prio="NORMAL", dep=True, eta=at(now, 120), steps=["book"],
             story="Gurugram (third-party): request waiting for warehouse approval", ask="Has the warehouse accepted my slot?"),
        dict(d=7, f=GGN, kg=12000, unload=50, prio="HIGH", dep=True, eta=at(now, 240), steps=[],
             story="Gurugram, no booking yet", ask="Reaching Gurugram cross-dock around 2 pm, need an unloading slot."),
        dict(d=8, f=JAI, kg=17000, unload=75, prio="CRITICAL", dep=True, eta=at(now, 80), steps=[],
             story="CRITICAL priority, no booking yet", ask="Urgent pharma load, arriving in about one hour. Earliest slot please."),
        dict(d=9, f=JAI, kg=11000, unload=50, prio="NORMAL", dep=False, eta=today(now, 18, 30), steps=[],
             story="Not departed yet; evening arrival, no booking", ask="Leaving at 3 pm, reaching 6:30 pm. Is there a slot before 8?"),
        dict(d=10, f=JAI, kg=12500, unload=60, prio="NORMAL", dep=True, eta=at(now, 210), steps=["book"],
             story="Two trips (today Jaipur, booked; tomorrow Gurugram, open): which one?", ask="I will be late by one hour."),
        dict(d=10, f=GGN, kg=9500, unload=45, prio="LOW", dep=False, eta=tomorrow(now, 10), steps=[],
             story="(second trip of the same driver, tomorrow)", ask=""),
        dict(d=11, f=JAI, kg=15000, unload=60, prio="NORMAL", dep=False, eta=tomorrow(now, 8, 30), steps=["book"],
             story="Booked for tomorrow morning", ask="Can I come tomorrow at 11 instead?"),
        dict(d=12, f=JAI, kg=12000, unload=55, prio="NORMAL", dep=True, eta=at(now, 60), steps=["range:90-150"],
             story="Unsure delay (low-confidence 1.5-2.5 h range), no booking", ask="Stuck at the toll plaza, don't know how long, maybe 2 hours."),
    ]


def delete_previous(conn) -> int:
    """Remove this script's earlier trips and everything hanging off them (reverse of live.KEEP's order)."""
    sids = [r[0] for r in conn.execute("SELECT shipment_id FROM ops.shipments WHERE order_reference LIKE 'ORD-DX-%%'").fetchall()]
    if not sids:
        return 0
    conn.execute("CREATE TEMP TABLE dx ON COMMIT DROP AS SELECT unnest(%s::text[]) AS sid", (sids,))
    conn.execute("CREATE TEMP TABLE dx_conv ON COMMIT DROP AS SELECT conversation_id FROM ops.conversations WHERE shipment_id IN (SELECT sid FROM dx)")
    for t in ("outbox", "cases"):
        conn.execute(f"DELETE FROM ops.{t} WHERE shipment_id IN (SELECT sid FROM dx)")
    conn.execute("DELETE FROM ops.chat_turns WHERE conversation_id IN (SELECT conversation_id FROM dx_conv)")
    conn.execute("DELETE FROM ops.conversations WHERE conversation_id IN (SELECT conversation_id FROM dx_conv)")
    conn.execute("DELETE FROM ops.claims WHERE shipment_id IN (SELECT sid FROM dx)")
    conn.execute("UPDATE ops.appointments SET superseded_by = NULL, replaced_appointment_id = NULL WHERE shipment_id IN (SELECT sid FROM dx)")
    conn.execute("UPDATE ops.holds SET result_appointment_id = NULL WHERE shipment_id IN (SELECT sid FROM dx)")
    for t in ("holds", "appointments", "quotes", "requests", "checkins", "eta_events", "shipments"):
        conn.execute(f"DELETE FROM ops.{t} WHERE shipment_id IN (SELECT sid FROM dx)")
    return len(sids)


def ensure_cast(conn) -> list[dict]:
    out = []
    for name, phone, carrier, (reg, vtype, gvw, reefer) in CAST:
        d = one(conn, "SELECT driver_id FROM ops.drivers WHERE phone = %s", phone)
        did = d["driver_id"] if d else admin.create_driver(conn, ADMIN, name, phone, carrier, None)["driver_id"]
        v = one(conn, "SELECT vehicle_id FROM ops.vehicles WHERE registration = %s", reg)
        vid = v["vehicle_id"] if v else admin.create_vehicle(conn, ADMIN, reg, vtype, gvw, reefer, carrier)["vehicle_id"]
        conn.execute("UPDATE ops.drivers SET active = true WHERE driver_id = %s", (did,))
        out.append({"driver_id": did, "vehicle_id": vid, "name": name, "phone": phone, "reg": reg, "tare": TARE[vtype]})
    return out


def driver_ctx(did: str) -> Ctx:
    return Ctx({"principal_id": f"driver:{did}", "role": "DRIVER", "driver_id": did, "facility_id": None}, f"demo-extras-{did}")


def book(conn, pool, did: str, sid: str, earliest: datetime) -> str:
    c = driver_ctx(did)
    opts = booking.get_options(conn, c, sid, Constraints(earliest, None, "UNKNOWN"), 3)["options"]
    if not opts:
        return "no feasible window"
    r = booking.select_option(pool, c, opts[0]["quote_id"], uuid.uuid4().hex, True)
    r = r.get("body", r)                                   # idempotency envelope {http, body}
    if "outcome" not in r or r["outcome"] == "REFUSED":
        return f"booking refused: {r.get('code') or r.get('message') or r}"
    return f"{r['outcome']} {r.get('dock', '')} {r.get('local', '')} {r.get('day', '')}".strip()


def main() -> None:
    kw = pg_kwargs(settings.admin_database_url)
    print(f"target: {'HOSTED Supabase' if HOSTED else 'local dev database'}")
    with psycopg.connect(settings.admin_database_url, **kw) as conn, conn.transaction():
        print(f"1/4 removed {delete_previous(conn)} earlier demo trip(s)")
    out = live.load_base()
    print(f"2/4 base reloaded for {out['day']} · clock {out['story_clock_now']} · {out['feed_items']} seed events queued for later today")
    pool = ConnectionPool(settings.admin_database_url, min_size=1, max_size=2, kwargs=kw, open=True)
    report = []
    with psycopg.connect(settings.admin_database_url, autocommit=True, **kw) as conn:   # each service call commits
        cast = ensure_cast(conn)
        now = clock_now(conn)
        print(f"3/4 {len(cast)} drivers + vehicles ready ({cast[0]['driver_id']}–{cast[-1]['driver_id']}); clock now {now.astimezone(IST):%H:%M}")
        seq = 0
        for t in trips(now):
            p = cast[t["d"]]
            seq += 1
            s = admin.create_shipment(conn, ADMIN, {
                "destination_facility_id": t["f"], "driver_id": p["driver_id"], "vehicle_id": p["vehicle_id"],
                "load_weight_kg": t["kg"], "expected_unload_min": t["unload"], "priority_code": t["prio"],
                "temperature_control_required": t.get("reefer", False), "planned_arrival": t["eta"], "departed": t["dep"],
                "verified_gvw_kg": t["kg"] + p["tare"],
                "order_reference": f"ORD-DX-{now.astimezone(IST):%m%d}-{seq:02d}"})
            sid, notes = s["shipment_id"], []
            for step in t["steps"]:
                try:
                    if step == "book":
                        notes.append(book(conn, pool, p["driver_id"], sid, max(t["eta"], now)))
                    elif step.startswith("eta:"):
                        late = at(t["eta"], int(step[4:]))
                        booking.record_eta(conn, driver_ctx(p["driver_id"]), sid, late, None, "MEDIUM", "POINT", "traffic jam")
                        notes.append(f"ETA now {late.astimezone(IST):%H:%M}")
                    elif step.startswith("range:"):
                        a, b = (int(x) for x in step[6:].split("-"))
                        booking.record_eta(conn, driver_ctx(p["driver_id"]), sid, at(now, a), at(now, b), "LOW", "RANGE", "stuck at toll")
                        notes.append(f"ETA {at(now, a).astimezone(IST):%H:%M}–{at(now, b).astimezone(IST):%H:%M} (low confidence)")
                    else:
                        api_step = {"gate": "GATE_IN", "dock": "DOCK_IN", "unload": "UNLOAD_START"}[step]
                        admin.checkin(conn, ADMIN, sid, api_step, None)
                        notes.append(api_step)
                except DomainError as e:
                    notes.append(f"{step} refused: {e.code}")
            report.append({**t, "sid": sid, "driver": p, "notes": notes, "dock_type": s["required_dock_type"]})
            print(f"    {sid} {p['driver_id']} {p['name']:<18} {t['f'][4:7]} {t['kg']:>6,} kg {t['prio']:<8} "
                  f"ETA {t['eta'].astimezone(IST):%d %b %H:%M} · {'; '.join(notes) or 'no booking'}")
    pool.close()
    codes = register_logins(cast)
    write_cheatsheet(report, now, codes)
    print(f"    cheat sheet: {CHEATSHEET.relative_to(ROOT)} (git-ignored)")


def register_logins(cast: list[dict]) -> dict:
    """Hosted only: add the cast to the driver test-login list and push all test numbers to Supabase phone auth."""
    if not HOSTED:
        print("4/4 local run: test logins and Supabase phone auth not touched")
        return {}
    rows =list(csv.DictReader(LOGINS.open())) if LOGINS.exists() else []
    have = {r["driver_id"]: r for r in rows}
    for p in cast:
        if p["driver_id"] not in have or have[p["driver_id"]]["phone_for_login"] != p["phone"]:
            have[p["driver_id"]] = {"driver_id": p["driver_id"], "name": p["name"], "phone_for_login": p["phone"],
                                    "otp_code": f"{secrets.randbelow(900000) + 100000}"}
    rows = sorted(have.values(), key=lambda r: r["driver_id"])
    with LOGINS.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["driver_id", "name", "phone_for_login", "otp_code"])
        w.writeheader()
        w.writerows(rows)
    import httpx
    env = dotenv()
    token, url = env.get("SUPABASE_ACCESS_TOKEN"), env["SUPABASE_URL"].rstrip("/")
    if not token:
        print("4/4 SUPABASE_ACCESS_TOKEN not set: new drivers cannot sign in by phone until supabase_phone_setup.py runs")
        return have
    ref = url.split("//")[1].split(".")[0]
    patch = {"sms_test_otp": ",".join(f"{r['phone_for_login'].lstrip('+')}={r['otp_code']}" for r in rows),
             "sms_test_otp_valid_until": (datetime.now(IST) + timedelta(days=90)).isoformat(timespec="seconds")}
    r = httpx.patch(f"https://api.supabase.com/v1/projects/{ref}/config/auth", json=patch,
                    headers={"Authorization": f"Bearer {token}"}, timeout=30)
    print(f"4/4 Supabase phone test numbers: {len(rows)} registered -> HTTP {r.status_code}" + ("" if r.status_code == 200 else f" {r.text[:200]}"))
    return have


def write_cheatsheet(report: list[dict], now: datetime, codes: dict) -> None:
    lines = [f"# Presentation cast (built {now.astimezone(IST):%d %b %Y}, clock {now.astimezone(IST):%H:%M})", "",
             "Sign in at /driver with the phone number; the code is in data/private/driver_test_logins.csv.", "",
             "| Driver | Phone | Trip | Facility | Load | Situation | State after build | Try saying |", "|---|---|---|---|---|---|---|---|"]
    for r in report:
        p = r["driver"]
        lines.append(f"| {p['driver_id']} {p['name']} | {p['phone']} | {r['sid']} | {r['f']} | {r['kg']:,} kg {r['dock_type']} {r['prio']} | "
                     f"{r['story']} | {'; '.join(r['notes']) or 'no booking'} | {r['ask']} |")
    CHEATSHEET.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()

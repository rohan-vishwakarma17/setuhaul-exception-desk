"""Live operation: the seed as base data moved onto today, seed events fed in at their time, and data added at runtime
(drivers, vehicles, shipments, docks, hours, check-ins) working through the same booking rules and surviving a reload."""
import uuid
from datetime import datetime, timedelta

import psycopg
import pytest

from app import fixture, live
from app.feasibility import IST
from app.settings import settings
from tests.conftest import assert_invariants, client, q


def key():
    return {"Idempotency-Key": uuid.uuid4().hex}


def at(day_offset: int, hhmm: str) -> datetime:
    d = datetime.now(IST).date() + timedelta(days=day_offset)
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


@pytest.fixture
def live_base(server):
    out = live.load_base()
    yield out
    fixture.build("morning")             # leave the shared test database in scenario mode for other tests


def test_seed_moved_to_today_and_fed_in_at_its_time(server, db):
    """Load the base as if it were 07:00 today, then let the feed run to 10:00: the seed's morning happens through the
    same paths new data uses (ETA events, gate-ins, the D3 breakdown, legacy requests)."""
    try:
        r = live.load_base(now=at(0, "07:00"), anchor=False)
        assert r["offset_days"] == (datetime.now(IST).date() - live.BASE_DAY).days and r["feed_items"] > 10
        clock = q(db, "SELECT mode, base_day FROM ops.clock")[0]
        assert clock["mode"] == "LIVE" and clock["base_day"] == datetime.now(IST).date()
        assert q(db, "SELECT count(*) n FROM ops.slots WHERE provenance = 'GENERATED'")[0]["n"] > 0
        assert not q(db, "SELECT 1 FROM ops.outages WHERE outage_id = 'DEVT001'")              # recorded 09:16: not yet
        with psycopg.connect(settings.admin_database_url) as conn, conn.transaction():
            n = live.apply_feed(conn, at(0, "10:00"), limit=200)
        assert n > 0
        errors = q(db, "SELECT feed_id, result FROM ops.seed_feed WHERE result LIKE 'ERROR%%'")
        assert not errors, errors
        out = q(db, "SELECT lower(during) s, provenance FROM ops.outages WHERE outage_id = 'DEVT001'")[0]
        assert out["provenance"] == "SEED_FEED" and out["s"].astimezone(IST).strftime("%H:%M") == "09:15"
        assert "outage" in q(db, "SELECT at_risk_reason FROM ops.appointments WHERE appointment_id = 'APT1005'")[0]["at_risk_reason"]
        gate = q(db, "SELECT gate_in_ts FROM ops.checkins WHERE shipment_id = 'SHP1004'")[0]["gate_in_ts"]
        assert gate.astimezone(IST).date() == datetime.now(IST).date() and gate.astimezone(IST).strftime("%H:%M") == "09:25"
        assert q(db, "SELECT eta_start FROM ops.eta_events WHERE eta_event_id = 'ETA006'")[0]["eta_start"].astimezone(IST).strftime("%H:%M") == "11:20"
        assert q(db, "SELECT state FROM ops.requests WHERE request_id = 'EXC009'")[0]["state"] == "DUPLICATE"
        assert not q(db, "SELECT 1 FROM ops.seed_feed WHERE feed_id LIKE 'APT%%:APT1018'")      # snapshot NO_SHOW not replayed
        assert_invariants(db)
    finally:
        fixture.build("morning")


def test_coordinator_adds_driver_vehicle_shipment_and_books(live_base, db):
    coord = client("coord:FAC-JAI-01")
    drv = coord.post("/api/admin/drivers", json={"display_name": "Test Driver Kumar", "phone": "+91 98000 11111",
                                                 "carrier_id": "CAR001", "email": f"t{uuid.uuid4().hex[:6]}@example.com"})
    assert drv.status_code == 200, drv.text
    did = drv.json()["driver_id"]
    assert drv.json()["sign_in_linked"] and q(db, "SELECT count(*) n FROM meta.auth_links WHERE template_principal_id = %s", f"driver:{did}")[0]["n"] == 1
    assert q(db, "SELECT 1 FROM ops.pii_terms WHERE term = 'kumar'")                       # masked before any model call
    veh = coord.post("/api/admin/vehicles", json={"registration": f"RJ14 TT {uuid.uuid4().int % 9000 + 1000}",
                                                  "vehicle_type": "32FT_SXL", "max_gvw_kg": 18000})
    assert veh.status_code == 200, veh.text
    too_heavy = coord.post("/api/admin/shipments", json={"driver_id": did, "vehicle_id": veh.json()["vehicle_id"],
                                                         "destination_facility_id": "FAC-JAI-01", "load_weight_kg": 19000,
                                                         "expected_unload_min": 45, "planned_arrival": at(1, "10:00").isoformat()})
    assert too_heavy.status_code == 422 and "capacity" in too_heavy.json()["message"]
    shp = coord.post("/api/admin/shipments", json={"driver_id": did, "vehicle_id": veh.json()["vehicle_id"],
                                                   "destination_facility_id": "FAC-JAI-01", "load_weight_kg": 9000,
                                                   "expected_unload_min": 45, "planned_arrival": at(1, "10:00").isoformat(),
                                                   "verified_gvw_kg": 15000, "priority_code": "HIGH"})
    assert shp.status_code == 200, shp.text
    sid = shp.json()["shipment_id"]
    assert client("coord:FAC-GGN-01").post("/api/admin/shipments", json={"driver_id": did,
        "vehicle_id": veh.json()["vehicle_id"], "destination_facility_id": "FAC-JAI-01", "load_weight_kg": 9000,
        "expected_unload_min": 45, "planned_arrival": at(1, "10:00").isoformat()}).status_code == 403
    opts = coord.post(f"/api/driver/trips/{sid}/options", json={"limit": 3}).json()
    assert opts["options"], opts
    first = opts["options"][0]
    assert datetime.fromisoformat(first["start"]) >= at(1, "10:15")                       # planned arrival + gate allowance
    sel = coord.post(f"/api/driver/quotes/{first['quote_id']}/select", json={"commit": True}, headers=key())
    assert sel.status_code == 200 and sel.json()["outcome"] == "CONFIRMED", sel.text
    # the new driver signs in and sees exactly this trip and booking
    me = client(f"driver:{did}")
    trips = me.get("/api/driver/trips").json()["trips"]
    assert [t["shipment_id"] for t in trips] == [sid]
    assert me.get(f"/api/driver/trips/{sid}/status").json()["appointment"]["status"] == "CONFIRMED"
    assert client("driver:DRV006").get(f"/api/driver/trips/{sid}/status").status_code == 403
    assert client("driver:DRV006").get("/api/admin/drivers").status_code == 403
    assert_invariants(db)

    # gate and dock progress closes the booking and frees the dock
    for step in ("GATE_IN", "DOCK_IN", "UNLOAD_START", "UNLOAD_END", "GATE_OUT"):
        r = coord.post(f"/api/admin/shipments/{sid}/checkin", json={"step": step})
        assert r.status_code == 200, r.text
    appt = q(db, "SELECT status FROM ops.appointments WHERE appointment_id = %s", sel.json()["appointment_id"])[0]
    assert appt["status"] == "COMPLETED"
    assert q(db, "SELECT state FROM ops.claims WHERE appointment_id = %s", sel.json()["appointment_id"])[0]["state"] == "RELEASED"
    assert q(db, "SELECT current_status FROM ops.shipments WHERE shipment_id = %s", sid)[0]["current_status"] == "COMPLETED"


def test_runtime_data_survives_base_reload(live_base, db):
    coord = client("coord:FAC-JAI-01")
    did = coord.post("/api/admin/drivers", json={"display_name": "Reload Keeper", "phone": "9800022222"}).json()["driver_id"]
    vid = coord.post("/api/admin/vehicles", json={"registration": f"HR55X{uuid.uuid4().int % 9000 + 1000}", "vehicle_type": "32FT_MXL",
                                                  "max_gvw_kg": 21000}).json()["vehicle_id"]
    sid = coord.post("/api/admin/shipments", json={"driver_id": did, "vehicle_id": vid, "destination_facility_id": "FAC-JAI-01",
                                                   "load_weight_kg": 8000, "expected_unload_min": 60,
                                                   "planned_arrival": at(2, "09:00").isoformat(), "verified_gvw_kg": 14000}).json()["shipment_id"]
    q1 = coord.post(f"/api/driver/trips/{sid}/options", json={}).json()["options"][0]
    aid = coord.post(f"/api/driver/quotes/{q1['quote_id']}/select", json={"commit": True}, headers=key()).json()["appointment_id"]
    dock = coord.post("/api/admin/facilities/FAC-JAI-01/docks", json={"dock_code": "D9", "dock_type": "STANDARD",
                                                                     "max_vehicle_weight_kg": 25000})
    assert dock.status_code == 200 and dock.json()["slots_published"] > 0
    hours = coord.put("/api/admin/facilities/FAC-JAI-01/hours", json={"first_slot": "07:00", "last_slot_start": "21:00", "slot_minutes": 60})
    assert hours.status_code == 200 and hours.json()["added"] > 0
    out = coord.post("/api/admin/outages", json={"dock_id": "DOCK-JAI-D9", "start": at(3, "10:00").isoformat(),
                                                 "end": at(3, "12:00").isoformat(), "reason": "leveller service", "kind": "MAINTENANCE"})
    assert out.status_code == 200, out.text

    # found on the hosted reload: give the runtime claim an id the rebuilt seed claims will reuse (seed claim 3 moves aside)
    db.execute("UPDATE ops.claims SET claim_id = 900000 WHERE claim_id = 3")
    db.execute("UPDATE ops.claims SET claim_id = 3 WHERE appointment_id = %s", (aid,))
    r = live.load_base()                                                                   # the daily reload
    assert r["kept_runtime_rows"]["shipments"] >= 1 and r["kept_runtime_rows"]["appointments"] >= 1
    assert q(db, "SELECT provenance FROM ops.drivers WHERE driver_id = %s", did)[0]["provenance"] == "RUNTIME"
    a = q(db, "SELECT status, is_current FROM ops.appointments WHERE appointment_id = %s", aid)[0]
    assert a == {"status": "CONFIRMED", "is_current": True}
    assert q(db, "SELECT state FROM ops.claims WHERE appointment_id = %s", aid)[0]["state"] == "ACTIVE"
    assert q(db, "SELECT 1 FROM ops.docks WHERE dock_id = 'DOCK-JAI-D9'")
    assert q(db, "SELECT first_slot::text f, provenance FROM ops.facilities WHERE facility_id = 'FAC-JAI-01'")[0] == {"f": "07:00:00", "provenance": "RUNTIME_EDITED"}
    assert q(db, "SELECT 1 FROM ops.outages WHERE dock_id = 'DOCK-JAI-D9'")
    assert q(db, "SELECT count(*) n FROM ops.appointments WHERE appointment_id = 'APT1006'")[0]["n"] == 1   # seed rebuilt
    assert client(f"driver:{did}").get("/api/driver/trips").json()["trips"][0]["shipment_id"] == sid
    assert_invariants(db)


def test_anchor_to_now_story_clock(server, db):
    """'Anchor to now': after a load the live clock reads 09:36 on today's date (the snapshot's story moment) and runs in
    real time; seed events after 09:36 (e.g. SHP1014's chat request APT1014A at 09:52) are fed in when story time reaches them."""
    try:
        r = live.load_base()
        assert r["story_clock_now"] == "09:36"
        now = q(db, "SELECT now() - live_lag AS t FROM ops.clock")[0]["t"].astimezone(IST)
        assert now.date() == datetime.now(IST).date() and now.strftime("%H:%M") in ("09:36", "09:37")
        assert q(db, "SELECT count(*) n FROM ops.outages WHERE outage_id = 'DEVT001'")[0]["n"] == 1     # 09:16: already known
        assert not q(db, "SELECT 1 FROM ops.appointments WHERE appointment_id = 'APT1014A'")           # 09:52: not yet
        with psycopg.connect(settings.admin_database_url) as conn, conn.transaction():
            live.apply_feed(conn, at(0, "10:00"), limit=200)
        a = q(db, "SELECT provenance, status, quarantine_reason FROM ops.appointments WHERE appointment_id = 'APT1014A'")[0]
        assert a["provenance"] == "SEED_FEED" and a["status"] == "PENDING_CONFIRMATION" and "WEIGHT" in a["quarantine_reason"]
        assert q(db, "SELECT phone FROM ops.drivers WHERE driver_id = 'DRV006'")[0]["phone"] == "+919000010006"
        assert_invariants(db)
    finally:
        fixture.build("morning")


def test_live_clock_cannot_be_advanced(live_base, db):
    r = client("admin").post("/api/demo/clock/advance", json={"minutes": 5})
    assert r.status_code == 409 and r.json()["code"] == "LIVE_CLOCK"


def test_public_demo_drivers_are_reset_by_the_nightly_reload(live_base, db):
    """The demo driver logins are published in the README. Whatever a visitor does as a seed driver (chat, ETA, booking,
    case) is discarded by the daily reload; data coordinators add is kept."""
    drv = client("driver:DRV006")
    cid = drv.post("/api/chat/conversations", json={"shipment_id": "SHP1006"}).json()["conversation_id"]
    drv.post(f"/api/chat/conversations/{cid}/actions", json={"action": "ask_coordinator"}, headers=key())
    q1 = drv.post("/api/driver/trips/SHP1006/options", json={}).json()["options"][0]
    drv.post(f"/api/driver/quotes/{q1['quote_id']}/select", json={"commit": True}, headers=key())
    unbound = drv.post("/api/chat/conversations", json={}).json()["conversation_id"]                # chat with no trip yet
    assert q(db, "SELECT count(*) n FROM ops.cases WHERE shipment_id = 'SHP1006' AND status <> 'RESOLVED'")[0]["n"] == 1
    assert q(db, "SELECT count(*) n FROM ops.appointments WHERE shipment_id = 'SHP1006' AND provenance = 'RUNTIME'")[0]["n"] >= 1
    kept = client("coord:FAC-JAI-01").post("/api/admin/drivers", json={"display_name": "Kept Person", "phone": "9800033333"}).json()["driver_id"]

    live.load_base()                                                                           # 00:05 IST cron
    for cid_ in (cid, unbound):
        assert not q(db, "SELECT 1 FROM ops.conversations WHERE conversation_id = %s", cid_)
    assert q(db, "SELECT count(*) n FROM ops.cases WHERE shipment_id = 'SHP1006'")[0]["n"] == 0
    assert q(db, "SELECT count(*) n FROM ops.appointments WHERE shipment_id = 'SHP1006' AND provenance = 'RUNTIME'")[0]["n"] == 0
    assert q(db, "SELECT status FROM ops.appointments WHERE appointment_id = 'APT1006'")[0]["status"] == "CONFIRMED"   # seed state back
    assert q(db, "SELECT 1 FROM ops.drivers WHERE driver_id = %s", kept)
    assert_invariants(db)


def test_presentation_cast_is_rebuilt_for_today_on_each_reload(server, db, monkeypatch):
    """Hosted (SETUHAUL_DEMO_CAST=1): the daily reload also rebuilds the 13-driver presentation cast and its 14 trips around
    the new story clock, through the normal booking services. A visitor's chat as a cast driver is reset like a seed
    driver's; a second reload replaces the trips instead of duplicating them; a reload that finds today loaded does nothing."""
    from app import demo_cast
    monkeypatch.setenv("SETUHAUL_DEMO_CAST", "1")
    try:
        r = live.reload_day()
        assert r["story_clock_now"] == "09:36" and r["demo_cast"]["trips"] == 14 and r["demo_cast"]["drivers"] == 13
        assert r["demo_cast"]["booked"] >= 6
        trips = q(db, """SELECT s.shipment_id, s.driver_id, s.original_eta_ts, s.provenance, a.status FROM ops.shipments s
                         LEFT JOIN ops.appointments a ON a.shipment_id = s.shipment_id AND a.is_current WHERE s.order_reference LIKE 'ORD-DX-%%'""")
        assert len(trips) == 14 and {t["provenance"] for t in trips} == {"RUNTIME"}
        assert min(t["original_eta_ts"] for t in trips).astimezone(IST).date() == datetime.now(IST).date()
        assert {"CONFIRMED", "IN_PROGRESS"} <= {t["status"] for t in trips}
        assert q(db, "SELECT count(*) n FROM ops.holds WHERE state = 'AWAITING_WAREHOUSE' AND shipment_id IN (SELECT shipment_id FROM ops.shipments WHERE order_reference LIKE 'ORD-DX-%%')")[0]["n"] == 1
        assert_invariants(db)

        did = q(db, "SELECT driver_id FROM ops.drivers WHERE phone = %s", demo_cast.PHONES[8])[0]["driver_id"]
        drv = client(f"driver:{did}")
        assert len(drv.get("/api/driver/trips").json()["trips"]) == 1
        cid = drv.post("/api/chat/conversations", json={}).json()["conversation_id"]

        r2 = live.reload_day()
        assert r2["demo_cast"]["cleared_trips"] == 14 and r2["demo_cast"]["trips"] == 14
        assert q(db, "SELECT count(*) n FROM ops.shipments WHERE order_reference LIKE 'ORD-DX-%%'")[0]["n"] == 14
        assert q(db, "SELECT count(*) n FROM ops.drivers WHERE phone = ANY(%s)", demo_cast.PHONES)[0]["n"] == 13
        assert not q(db, "SELECT 1 FROM ops.conversations WHERE conversation_id = %s", cid)
        assert live.reload_day(only_if_stale=True) == {}
        assert_invariants(db)
    finally:
        fixture.build("morning")

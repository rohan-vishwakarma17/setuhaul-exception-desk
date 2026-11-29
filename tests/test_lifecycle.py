"""Milestone 2 gate, from the real HTTP entry point: confirm a valid derived case, reject blocked ones,
preserve the old appointment after every failure, authorisation, idempotency, expiry, warehouse approval."""
import uuid
from datetime import datetime

import pytest

from app import fixture
from tests.conftest import assert_invariants, client, q

T = lambda h: datetime.fromisoformat(f"2026-08-04T{h}:00+05:30").isoformat()  # noqa: E731


def key():
    return {"Idempotency-Key": uuid.uuid4().hex}


def current(db, sid):
    return q(db, """SELECT appointment_id, status, replaced_appointment_id FROM ops.appointments
                    WHERE shipment_id = %s AND is_current AND status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')""", sid)


@pytest.fixture
def morning(server):
    fixture.build("morning")
    return server


def test_confirm_valid_derived_case_shp1006(morning, db):
    drv = client("driver:DRV006")
    opts = drv.post("/api/driver/trips/SHP1006/options", json={"earliest_start": T("12:00")}).json()
    assert opts["current_appointment"]["appointment_id"] == "APT1006"
    assert [(o["dock"], o["local"]) for o in opts["options"]] == [("D1", "13:00–13:45"), ("D2", "13:00–13:45"), ("D3", "13:00–13:45")]
    assert {b["local"] for b in opts["earlier_windows_blocked"]} == {"12:00"}       # D1/D2/D4 12:00 taken, D3 outage
    r = drv.post(f"/api/driver/quotes/{opts['options'][1]['quote_id']}/select", json={"commit": True}, headers=key())
    body = r.json()
    assert r.status_code == 200 and body["outcome"] == "CONFIRMED", body
    assert body["replaced_appointment_id"] == "APT1006" and body["dock"] == "D2"
    cur = current(db, "SHP1006")
    assert len(cur) == 1 and cur[0]["appointment_id"] == body["appointment_id"] and cur[0]["replaced_appointment_id"] == "APT1006"
    old = q(db, "SELECT status, is_current, superseded_by FROM ops.appointments WHERE appointment_id = 'APT1006'")[0]
    assert old == {"status": "CANCELLED", "is_current": False, "superseded_by": body["appointment_id"]}
    assert q(db, "SELECT count(*) n FROM ops.outbox WHERE kind = 'BOOKING_CONFIRMED' AND shipment_id = 'SHP1006'")[0]["n"] == 1
    assert q(db, "SELECT outcome FROM ops.audit_log WHERE action = 'confirm' AND entity_id = %s", body["appointment_id"])[0]["outcome"] == "CONFIRMED"
    assert_invariants(db)


def test_stale_option_refused_old_kept(morning, db):
    drv, coord = client("driver:DRV006"), client("coord:FAC-JAI-01")
    opts = drv.post("/api/driver/trips/SHP1006/options", json={"earliest_start": T("12:00")}).json()
    first = opts["options"][0]                                                       # D1 13:00
    r = coord.post("/api/coordinator/outages", json={"dock_id": "DOCK-JAI-D1", "start": T("12:50"), "end": T("14:00"),
                                                     "reason": "leveller fault"}, headers=key())
    assert r.status_code == 200
    r = drv.post(f"/api/driver/quotes/{first['quote_id']}/select", json={"commit": True}, headers=key())
    body = r.json()
    assert r.status_code == 409 and body["code"] == "STALE_OPTION", body
    assert "no longer free" in body["message"] and "unchanged" in body["message"]
    assert body["next_option"] and body["next_option"]["dock"] == "D2"
    assert current(db, "SHP1006")[0]["appointment_id"] == "APT1006"                 # old appointment preserved
    assert_invariants(db)


def test_incompatible_capacity_refused_old_kept(server, db):
    """A D1 quote for SHP1014 can never be offered; a forged/old quote must still be refused at commit."""
    fixture.build("batch0955")
    db.execute("""INSERT INTO ops.quotes SELECT 'Q-FORGED', 'SHP1014', 'FAC-JAI-01', 'DOCK-JAI-D1', 'SLOT-JAI-006',
                  tstzrange(%s, %s, '[)'), %s, 1, '{}'::jsonb, '{}'::jsonb, 'driver:DRV014', now()""",
               (T("13:00"), T("14:15"), T("09:55")))
    r = client("driver:DRV014").post("/api/driver/quotes/Q-FORGED/select", json={"commit": True}, headers=key())
    body = r.json()
    assert r.status_code == 409 and body["code"] == "INCOMPATIBLE_DOCK", body
    assert "21,000 kg" in body["message"] and "20,000 kg" in body["message"]
    assert current(db, "SHP1014")[0]["appointment_id"] == "APT1014A"
    assert_invariants(db)


def test_unresolved_gross_weight_holds_but_does_not_confirm(server, db):
    fixture.build("batch0955")
    drv = client("driver:DRV014")
    opts = drv.post("/api/driver/trips/SHP1014/options", json={}).json()
    assert all(o["dock"] in ("D2", "D4") for o in opts["options"]) and all("GROSS_WEIGHT" in o["needs"] for o in opts["options"])
    r = drv.post(f"/api/driver/quotes/{opts['options'][0]['quote_id']}/select", json={"commit": True}, headers=key()).json()
    assert r["outcome"] == "HELD" and r["needs"] == ["GROSS_WEIGHT"]
    assert current(db, "SHP1014")[0]["appointment_id"] == "APT1014A"
    assert_invariants(db)


def test_authorisation(morning, db):
    other = client("driver:DRV001")
    r = other.post("/api/driver/trips/SHP1006/options", json={})
    assert r.status_code == 403 and r.json()["code"] == "NOT_YOUR_TRIP" and "SHP1006" not in r.text
    r2 = other.post("/api/driver/trips/SHP9999/options", json={})
    assert r2.status_code == 403 and r2.json()["code"] == "NOT_YOUR_TRIP"             # same answer: no enumeration
    assert client("coord:FAC-GGN-01").get("/api/coordinator/facilities/FAC-JAI-01/plan").status_code == 403
    assert client("driver:DRV006").post("/api/demo/clock/advance", json={"minutes": 5}).status_code == 403
    import httpx
    assert httpx.get(morning + "/api/driver/trips").status_code == 401
    assert httpx.get(morning + "/api/driver/trips", headers={"Authorization": "Bearer forged.token.value"}).status_code == 401
    trips = client("driver:DRV004").get("/api/driver/trips").json()["trips"]          # THR010: two trips, one in the yard
    assert [(t["shipment_id"], t["in_yard"]) for t in trips] == [("SHP1004", True), ("SHP1020", False)]


def test_closed_trip_status_only(server, db):
    fixture.build("evening")
    drv = client("driver:DRV008")
    st = drv.get("/api/driver/trips/SHP1019/status").json()
    assert st["trip_status"] == "CANCELLED" and st["appointment"] is None and "Contact dispatch" in st["message"]
    r = drv.post("/api/driver/trips/SHP1019/options", json={})
    assert r.status_code == 409 and r.json()["code"] == "TRIP_CLOSED"


def test_idempotent_retry_after_lost_response(morning, db):
    drv = client("driver:DRV006")
    opts = drv.post("/api/driver/trips/SHP1006/options", json={"earliest_start": T("12:00")}).json()
    k = key()
    first = drv.post(f"/api/driver/quotes/{opts['options'][0]['quote_id']}/select", json={"commit": True}, headers=k).json()
    # pretend the response was lost; the client retries with the same key
    again = drv.post(f"/api/driver/quotes/{opts['options'][0]['quote_id']}/select", json={"commit": True}, headers=k).json()
    assert again["appointment_id"] == first["appointment_id"] and again["replayed"] is True
    assert q(db, "SELECT count(*) n FROM ops.appointments WHERE shipment_id = 'SHP1006' AND provenance = 'RUNTIME'")[0]["n"] == 1
    changed = drv.post(f"/api/driver/quotes/{opts['options'][1]['quote_id']}/select", json={"commit": True}, headers=k)
    assert changed.status_code == 422 and changed.json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert drv.post(f"/api/driver/quotes/{opts['options'][1]['quote_id']}/select", json={"commit": True}).status_code == 400
    assert q(db, "SELECT count(*) n FROM ops.outbox WHERE kind = 'BOOKING_CONFIRMED' AND shipment_id = 'SHP1006'")[0]["n"] == 1
    assert_invariants(db)


def test_hold_expiry_preserves_old(morning, db):
    drv, admin = client("driver:DRV006"), client("admin")
    opts = drv.post("/api/driver/trips/SHP1006/options", json={"earliest_start": T("12:00")}).json()
    held = drv.post(f"/api/driver/quotes/{opts['options'][0]['quote_id']}/select", json={"commit": False}, headers=key()).json()
    assert held["outcome"] == "HELD"
    other = client("driver:DRV012").post("/api/driver/trips/SHP1012/options", json={"earliest_start": T("13:00")}).json()
    assert ("D1", "13:00–13:45") not in [(o["dock"], o["local"]) for o in other["options"]]   # held capacity is exclusive
    adv = admin.post("/api/demo/clock/advance", json={"minutes": 6}).json()
    assert held["hold_id"] in adv["expired_holds"]
    r = drv.post(f"/api/driver/holds/{held['hold_id']}/confirm", headers=key())
    assert r.status_code == 409 and r.json()["code"] == "HOLD_EXPIRED"
    assert current(db, "SHP1006")[0]["appointment_id"] == "APT1006"
    assert_invariants(db)


def test_warehouse_approval_reject_expiry_duplicate(morning, db):
    drv, wh, wrong_wh, admin = client("driver:DRV006"), client("wh:FAC-GGN-01"), client("wh:FAC-JAI-01"), client("admin")

    def request():
        opts = drv.post("/api/driver/trips/SHP1021/options", json={}).json()
        r = drv.post(f"/api/driver/quotes/{opts['options'][0]['quote_id']}/select", json={"commit": True}, headers=key())
        assert r.status_code == 202 and r.json()["outcome"] == "AWAITING_WAREHOUSE", r.json()
        return r.json()["hold_id"]

    h = request()                                                     # reject keeps the trip without a new booking
    assert wrong_wh.post(f"/api/warehouse/holds/{h}/respond", json={"decision": "APPROVE"}, headers=key()).status_code == 403
    assert wh.post(f"/api/warehouse/holds/{h}/respond", json={"decision": "REJECT"}, headers=key()).json()["outcome"] == "REJECTED"
    assert current(db, "SHP1021") == []

    h = request()                                                     # expiry: approval after 30 min is not applied
    admin.post("/api/demo/clock/advance", json={"minutes": 31})
    r = wh.post(f"/api/warehouse/holds/{h}/respond", json={"decision": "APPROVE"}, headers=key())
    assert r.status_code == 409 and r.json()["code"] == "REQUEST_EXPIRED"
    assert current(db, "SHP1021") == []

    h = request()                                                     # approval confirms; duplicate callback changes nothing
    ok = wh.post(f"/api/warehouse/holds/{h}/respond", json={"decision": "APPROVE"}, headers=key()).json()
    assert ok["outcome"] == "CONFIRMED"
    dup = wh.post(f"/api/warehouse/holds/{h}/respond", json={"decision": "APPROVE"}, headers=key())
    assert dup.status_code == 409 and dup.json()["code"] == "ALREADY_DECIDED"
    assert len(current(db, "SHP1021")) == 1
    assert_invariants(db)

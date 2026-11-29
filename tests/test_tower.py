"""Workbench pages: Control Tower slot check + booking, case history, live integrity check, docs — and their scoping."""
from __future__ import annotations

import uuid

from app import fixture
from tests.conftest import assert_invariants, client


def _board(c, fid="FAC-JAI-01"):
    r = c.get(f"/api/coordinator/facilities/{fid}/board")
    assert r.status_code == 200, r.text
    return r.json()


def test_slot_check_uses_the_booking_rules_and_a_pass_books_through_select(db, server):
    fixture.build("morning")
    coord = client("coord:FAC-JAI-01")
    b = _board(coord)
    assert b["slots"] and {"slot_id", "dock_id", "s", "e", "status", "past"} <= set(b["slots"][0])
    assert all("driver_name" in c for c in b["claims"])

    past = next(s for s in b["slots"] if s["past"])
    r = coord.post(f"/api/coordinator/facilities/FAC-JAI-01/slots/{past['slot_id']}/check", json={"shipment_id": "SHP1006"}).json()
    assert r["showable"] is False and r["quote_id"] is None
    assert any(x["code"] == "NOT_IN_PAST" and x["status"] == "FAIL" for x in r["rules"])

    ok = None
    for s in [s for s in b["slots"] if not s["past"]][:60]:
        r = coord.post(f"/api/coordinator/facilities/FAC-JAI-01/slots/{s['slot_id']}/check", json={"shipment_id": "shp1006"})
        assert r.status_code == 200, r.text
        if r.json()["showable"]:
            ok = r.json()
            break
    assert ok and ok["quote_id"] and ok["shipment_id"] == "SHP1006"
    sel = coord.post(f"/api/driver/quotes/{ok['quote_id']}/select", json={"commit": True},
                     headers={"Idempotency-Key": str(uuid.uuid4())})
    assert sel.status_code in (200, 202, 409), sel.text
    assert sel.json()["outcome"] in ("CONFIRMED", "HELD", "AWAITING_WAREHOUSE", "REFUSED")
    assert_invariants(db)


def test_slot_check_is_facility_scoped(db, server):
    fixture.build("morning")
    slot = _board(client("coord:FAC-JAI-01"))["slots"][0]["slot_id"]
    path = f"/api/coordinator/facilities/FAC-JAI-01/slots/{slot}/check"
    assert client("coord:FAC-GGN-01").post(path, json={"shipment_id": "SHP1006"}).status_code == 403
    assert client("driver:DRV006").post(path, json={"shipment_id": "SHP1006"}).status_code == 403
    # a Gurugram shipment cannot be checked against a Jaipur window
    ggn = db.execute("SELECT shipment_id FROM ops.shipments WHERE destination_facility_id = 'FAC-GGN-01' LIMIT 1").fetchone()[0]
    r = client("admin").post(path, json={"shipment_id": ggn})
    assert r.status_code in (403, 409), r.text


def test_cases_integrity_and_docs_for_staff_only(db, server):
    fixture.build("morning")
    coord = client("coord:FAC-JAI-01")
    cs = coord.get("/api/coordinator/facilities/FAC-JAI-01/cases")
    assert cs.status_code == 200 and isinstance(cs.json()["cases"], list)

    it = coord.get("/api/coordinator/facilities/FAC-JAI-01/integrity").json()
    assert it["all_pass"] is True and len(it["checks"]) == 4
    assert it["race_evidence"] and it["race_evidence"]["all_passed"] is True

    idx = coord.get("/api/coordinator/docs").json()["docs"]
    assert {"decisions", "readout"} <= {d["key"] for d in idx}
    d = coord.get("/api/coordinator/docs/decisions").json()
    assert d["markdown"].startswith("#")
    assert coord.get("/api/coordinator/docs/..%2F.env").status_code == 404

    drv = client("driver:DRV006")
    for p in ("/api/coordinator/docs", "/api/coordinator/docs/decisions", "/api/coordinator/facilities/FAC-JAI-01/cases",
              "/api/coordinator/facilities/FAC-JAI-01/integrity"):
        assert drv.get(p).status_code == 403, p

"""Brief p7 "ladder of situations" items not covered elsewhere, and the p10 scheduling tool used by the agent."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from app import fixture
from app.feasibility import IST, Snapshot
from tests.conftest import assert_invariants, client


def test_level3_reefer_shp1010_is_offered_only_reefer_docks(db, server):
    fixture.build("morning")
    opts = client("coord:FAC-JAI-01").post("/api/driver/trips/SHP1010/options", json={"limit": 6}).json()["options"]
    assert opts, "SHP1010 should have feasible reefer windows"
    reefer = {r[0] for r in db.execute("SELECT dock_code FROM ops.docks WHERE facility_id = 'FAC-JAI-01' AND supports_refrigerated")}
    assert {o["dock"] for o in opts} <= reefer


def test_level3_rule005_no_new_unloading_start_after_2100_in_jaipur(db, server):
    fixture.build("morning")
    with db.transaction():
        clock = db.execute("SELECT scenario_now FROM ops.clock WHERE id = 1").fetchone()[0]
        snap = Snapshot(db, "FAC-JAI-01", clock)
        dock = next(d for d, v in snap.docks.items() if v["dock_type"] == "STANDARD")
        day = clock.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
        late = snap.check("SHP1017", dock, day + timedelta(hours=21, minutes=15))
        ok = snap.check("SHP1017", dock, day + timedelta(hours=20))
    rule = {r.code: r.status for r in late.rules}
    assert rule["LAST_NEW_START"] == "FAIL" and not late.showable
    assert {r.code: r.status for r in ok.rules}["LAST_NEW_START"] == "PASS"


def test_agent_consults_the_facility_plan_and_only_trusts_it_after_a_fresh_check(db, server):
    """Brief p10: the scheduling tool is called by the agent as a controlled tool and returns ranked options."""
    fixture.build("morning")
    db.execute("""INSERT INTO ops.jobs (kind, facility_id, run_at, payload, dedupe_key)
                  VALUES ('FACILITY_BATCH','FAC-JAI-01', '2026-08-04T09:35:00+05:30', '{"events":["eta"]}', 'BATCH:ladder')""")
    client("coord:FAC-JAI-01").get("/api/coordinator/facilities/FAC-JAI-01/board")   # wakes the worker: the batch runs
    row = db.execute("SELECT result FROM ops.batch_runs WHERE facility_id = 'FAC-JAI-01' ORDER BY batch_id DESC LIMIT 1").fetchone()
    assert row, "a facility batch should have run"
    proposed = {j["shipment_id"]: j for j in row[0]["priority_ageing"]["jobs"] if j["outcome"] == "PROPOSED"}
    sid = next(s for s in ("SHP1006", "SHP1012", "SHP1013", "SHP1004") if s in proposed)
    driver = {"SHP1006": "DRV006", "SHP1012": "DRV012", "SHP1013": "DRV013", "SHP1004": "DRV004"}[sid]
    drv = client(f"driver:{driver}")
    cid = drv.post("/api/chat/conversations", json={"shipment_id": sid}).json()["conversation_id"]
    v = drv.post(f"/api/chat/conversations/{cid}/actions", json={"action": "show_options"}, headers={"Idempotency-Key": str(uuid.uuid4())}).json()
    card = next(c for t in reversed(v["turns"]) for c in t["cards"] if c["type"] == "options")
    picks = [o for o in card["options"] if o.get("plan")]
    job = proposed[sid]
    if any(o["dock"] == job["dock"] and o["local"] == job["local"] for o in card["options"]):
        assert card["options"][0]["plan"] is True and len(picks) == 1          # still feasible → ranked first
        assert (card["options"][0]["dock"], card["options"][0]["local"]) == (job["dock"], job["local"])
    else:
        assert not picks                                                      # stale proposal is never shown as a pick
    assert_invariants(db)

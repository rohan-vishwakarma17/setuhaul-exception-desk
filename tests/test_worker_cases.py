"""Durable jobs (5-minute facility batches, outbox), restart safety, and coordinator actions reaching the driver."""
import uuid

from psycopg_pool import ConnectionPool

from app import fixture, worker
from app.settings import settings
from tests.conftest import client, q


def key():
    return {"Idempotency-Key": uuid.uuid4().hex}


def test_eta_events_batch_into_one_five_minute_run(server, db):
    fixture.build("morning")
    drv = client("driver:DRV006")
    for t in ("11:40", "11:45"):     # two revisions in the same window -> one batch job, two events
        drv.post("/api/driver/trips/SHP1006/eta", json={"eta_start": f"2026-08-04T{t}:00+05:30", "confidence": "MEDIUM"})
    jobs = q(db, "SELECT run_at, payload, state FROM ops.jobs WHERE kind = 'FACILITY_BATCH'")
    assert len(jobs) == 1 and len(jobs[0]["payload"]["events"]) == 2 and jobs[0]["state"] == "PENDING"
    assert jobs[0]["run_at"].astimezone().minute % 5 == 0
    st = client("coord:FAC-JAI-01").get("/api/coordinator/ops-status").json()   # not due yet (clock 09:36, due 09:40)
    assert st["pending_jobs"] == 1 and st["last_batch"] is None
    client("admin").post("/api/demo/clock/advance", json={"minutes": 5})          # wake past the window
    st = client("coord:FAC-JAI-01").get("/api/coordinator/ops-status").json()
    assert st["pending_jobs"] == 0 and st["last_batch"]["trigger_events"] == 2 and st["last_batch"]["window_start"] == "09:35"
    assert q(db, "SELECT count(*) n FROM ops.appointments WHERE provenance = 'RUNTIME'")[0]["n"] == 0     # batching never books


def test_worker_restart_is_safe(db):
    fixture.build("morning")
    db.execute("""INSERT INTO ops.jobs (kind, facility_id, run_at, payload, dedupe_key)
                  VALUES ('FACILITY_BATCH','FAC-JAI-01', '2026-08-04T09:35:00+05:30', '{"events":["x"]}', 'BATCH:test')""")
    with ConnectionPool(settings.database_url, min_size=1, max_size=2) as pool:
        worker.tick(pool)
        # simulate a crash after the effect committed but before the job was marked done
        db.execute("UPDATE ops.jobs SET state = 'PENDING' WHERE dedupe_key = 'BATCH:test'")
        worker.tick(pool)
    assert q(db, "SELECT count(*) n FROM ops.batch_runs")[0]["n"] == 1          # effect applied once
    assert q(db, "SELECT state FROM ops.jobs WHERE dedupe_key = 'BATCH:test'")[0]["state"] == "DONE"


def test_coordinator_takeover_and_message_reach_driver_view(server, db):
    fixture.build("evening")
    drv = client("driver:DRV015")
    conv = drv.post("/api/chat/conversations", json={}).json()
    cid = conv["conversation_id"]
    r = drv.post(f"/api/chat/conversations/{cid}/actions", json={"action": "show_options"}, headers=key()).json()   # no options -> case
    assert r["status"] == "HANDED_OFF" and q(db, "SELECT trigger FROM ops.cases WHERE case_id = %s", r["case"]["case_id"])[0]["trigger"] == "NO_FEASIBLE_SLOT"
    assert set(r["case"]) == {"case_id", "status", "due_local"}           # the driver never sees owner ids, next action or contacts
    coord = client("coord:FAC-JAI-01")
    board = coord.get("/api/coordinator/facilities/FAC-JAI-01/board").json()
    item = next(i for i in board["needs_decision"] if i["kind"] == "CASE" and i["shipment_id"] == "SHP1015")
    detail = coord.get(f"/api/coordinator/cases/{item['case_id']}").json()
    assert detail["rejected_options"] and detail["eta_provenance"] and detail["audit"]
    assert coord.post(f"/api/coordinator/cases/{item['case_id']}/take-over").json()["status"] == "IN_PROGRESS"
    coord.post(f"/api/coordinator/cases/{item['case_id']}/message", json={"text": "Unload at 07:00 tomorrow on D5. Park at gate 2."})
    view = drv.get(f"/api/chat/conversations/{cid}").json()
    ops = [t for t in view["turns"] if t["role"] == "OPERATIONS"]
    assert [t["text"] for t in ops][-2:] == [f"A SetuHaul coordinator has taken over your case {item['case_id']} and is working on it now.",
                                             "Unload at 07:00 tomorrow on D5. Park at gate 2."]
    assert view["case"]["status"] == "IN_PROGRESS"
    again = drv.post("/api/chat/conversations", json={}).json()          # re-opening the app returns the same handed-off chat
    assert again["conversation_id"] == cid and again["status"] == "HANDED_OFF"
    assert client("coord:FAC-GGN-01").post(f"/api/coordinator/cases/{item['case_id']}/take-over").status_code == 403


def test_warehouse_bounce_opens_case_and_tells_driver(server, db):
    fixture.build("morning")
    drv = client("driver:DRV006")
    cid = drv.post("/api/chat/conversations", json={"shipment_id": "SHP1021"}).json()["conversation_id"]
    opts = drv.post("/api/driver/trips/SHP1021/options", json={}).json()["options"]
    hold = drv.post(f"/api/driver/quotes/{opts[0]['quote_id']}/select", json={"commit": True}, headers=key()).json()["hold_id"]
    wh = client("wh:FAC-GGN-01")
    inbox = wh.get("/api/warehouse/inbox").json()
    assert inbox["label"].startswith("SIMULATED") and inbox["items"][0]["hold_id"] == hold
    out = wh.post(f"/api/warehouse/requests/{hold}/simulate-delivery-failure").json()
    assert out["failed"] and q(db, "SELECT trigger FROM ops.cases WHERE case_id = %s", out["case_id"])[0]["trigger"] == "WAREHOUSE_UNREACHABLE"
    texts = [t["text"] for t in drv.get(f"/api/chat/conversations/{cid}").json()["turns"] if t["role"] == "OPERATIONS"]
    assert any("couldn't reach the warehouse" in t for t in texts)

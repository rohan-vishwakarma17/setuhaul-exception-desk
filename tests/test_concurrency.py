"""Decision 13 and the concurrency drills. Independent clients, real server, real constraints."""
import json
import threading
import uuid
from datetime import datetime

import psycopg
import pytest

from app import booking, fixture
from app.booking import Ctx
from app.settings import settings
from tests import race_lib
from tests.conftest import ROOT, assert_invariants, client, q

T = lambda h: datetime.fromisoformat(f"2026-08-04T{h}:00+05:30").isoformat()  # noqa: E731
RUNS = 5


def parallel(*calls):
    out = [None] * len(calls)
    gate = threading.Barrier(len(calls))

    def run(i):
        gate.wait()
        out[i] = calls[i]()
    ts = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    return out


def key():
    return {"Idempotency-Key": uuid.uuid4().hex}


def test_ten_client_race_repeated(server):
    runs = [race_lib.run_once(i) for i in range(1, RUNS + 1)]
    out = ROOT / "evidence" / "integrity"
    out.mkdir(parents=True, exist_ok=True)
    (out / "race_results.json").write_text(json.dumps({"runs": runs, "clients_per_run": race_lib.N, "server_workers": 4,
                                                       "all_passed": all(r["passed"] for r in runs)}, indent=2, default=str))
    failed = [(r["run"], {k: v for k, v in r["checks"].items() if not v}) for r in runs if not r["passed"]]
    assert not failed, failed
    assert len({r["responses"][0]["correlation_id"] for r in runs}) == RUNS


def _options(c, sid, earliest, limit=6):
    return c.post(f"/api/driver/trips/{sid}/options", json={"earliest_start": T(earliest), "limit": limit}).json()["options"]


def test_same_shipment_two_slots_concurrently(server, db):
    fixture.build("morning")
    c1, c2 = client("driver:DRV006"), client("driver:DRV006")
    opts = _options(c1, "SHP1006", "12:00")
    a, b = opts[0], opts[1]
    ra, rb = parallel(lambda: c1.post(f"/api/driver/quotes/{a['quote_id']}/select", json={"commit": True}, headers=key()),
                      lambda: c2.post(f"/api/driver/quotes/{b['quote_id']}/select", json={"commit": True}, headers=key()))
    outcomes = sorted([ra.json()["outcome"], rb.json()["outcome"]])
    # serialised by the shipment lock: the second either supersedes the first (a changed preference) or is refused
    cur = q(db, """SELECT appointment_id FROM ops.appointments WHERE shipment_id = 'SHP1006' AND is_current
                   AND status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')""")
    assert len(cur) == 1, (outcomes, cur)
    chain = q(db, "SELECT appointment_id, replaced_appointment_id, superseded_by FROM ops.appointments WHERE shipment_id = 'SHP1006' ORDER BY booked_at, appointment_id")
    assert chain[0]["appointment_id"] == "APT1006" and chain[0]["superseded_by"]
    assert_invariants(db)


def test_adjacent_window_overlap_on_one_dock(server, db):
    """A 75-min unload from 13:00 and a 45-min unload from 14:00 on D1 overlap at 14:00-14:15: one must lose."""
    fixture.build("morning", ("race10",))
    db.execute("UPDATE ops.shipments SET expected_unload_min = 75 WHERE shipment_id = 'SHP-SYN-01'")   # test setup, documented
    c1, c2 = client("driver:DRV-SYN-01"), client("driver:DRV-SYN-02")
    q1 = next(o for o in _options(c1, "SHP-SYN-01", "13:00") if o["dock"] == "D1" and o["local"].startswith("13:00"))
    q2 = next(o for o in _options(c2, "SHP-SYN-02", "14:00") if o["dock"] == "D1" and o["local"].startswith("14:00"))
    r1, r2 = parallel(lambda: c1.post(f"/api/driver/quotes/{q1['quote_id']}/select", json={"commit": True}, headers=key()),
                      lambda: c2.post(f"/api/driver/quotes/{q2['quote_id']}/select", json={"commit": True}, headers=key()))
    assert sorted([r1.json()["outcome"], r2.json()["outcome"]]) == ["CONFIRMED", "REFUSED"], (r1.json(), r2.json())
    assert_invariants(db)


def test_outage_races_booking(server, db):
    for _ in range(5):
        fixture.build("morning")
        drv, coord = client("driver:DRV006"), client("coord:FAC-JAI-01")
        qd2 = next(o for o in _options(drv, "SHP1006", "12:00") if o["dock"] == "D2")
        rb, ro = parallel(lambda: drv.post(f"/api/driver/quotes/{qd2['quote_id']}/select", json={"commit": True}, headers=key()),
                          lambda: coord.post("/api/coordinator/outages", json={"dock_id": "DOCK-JAI-D2", "start": T("13:00"),
                                                                                "end": T("14:00"), "reason": "drill"}, headers=key()))
        new = q(db, """SELECT appointment_id, at_risk_reason FROM ops.appointments WHERE shipment_id = 'SHP1006'
                       AND provenance = 'RUNTIME' AND is_current""")
        if rb.json()["outcome"] == "CONFIRMED":
            assert new and "outage" in (new[0]["at_risk_reason"] or ""), "booking committed first must be flagged by the outage"
        else:
            assert rb.json()["code"] == "STALE_OPTION" and not new
        assert ro.status_code == 200
        assert_invariants(db)


def test_approval_races_expiry(server, db):
    import time
    outcomes = []
    for i in range(12):
        fixture.build("morning")
        drv, wh, admin = client("driver:DRV006"), client("wh:FAC-GGN-01"), client("admin")
        opts = drv.post("/api/driver/trips/SHP1021/options", json={}).json()["options"]
        h = drv.post(f"/api/driver/quotes/{opts[0]['quote_id']}/select", json={"commit": True}, headers=key()).json()["hold_id"]
        admin.post("/api/demo/clock/advance", json={"minutes": 29})
        ra, rc = parallel(lambda: wh.post(f"/api/warehouse/holds/{h}/respond", json={"decision": "APPROVE"}, headers=key()),
                          lambda: (time.sleep(0.004 * (i % 6)), admin.post("/api/demo/clock/advance", json={"minutes": 2}))[1])
        state = q(db, "SELECT state FROM ops.holds WHERE hold_id = %s", h)[0]["state"]
        appts = q(db, """SELECT count(*) n FROM ops.appointments WHERE shipment_id = 'SHP1021' AND is_current
                         AND status = 'CONFIRMED'""")[0]["n"]
        assert (state, appts) in (("CONFIRMED", 1), ("EXPIRED", 0)), (state, appts, ra.json())
        outcomes.append(state)
        assert_invariants(db)
    print("approval-vs-expiry terminal states:", outcomes)
    (ROOT / "evidence" / "integrity").mkdir(parents=True, exist_ok=True)
    (ROOT / "evidence" / "integrity" / "approval_vs_expiry.json").write_text(json.dumps({"terminal_states": outcomes}))


def test_concurrent_replay_same_key(server, db):
    fixture.build("morning")
    c1, c2 = client("driver:DRV006"), client("driver:DRV006")
    qid = _options(c1, "SHP1006", "12:00")[0]["quote_id"]
    k = key()
    r1, r2 = parallel(lambda: c1.post(f"/api/driver/quotes/{qid}/select", json={"commit": True}, headers=k),
                      lambda: c2.post(f"/api/driver/quotes/{qid}/select", json={"commit": True}, headers=k))
    assert r1.json()["appointment_id"] == r2.json()["appointment_id"]
    assert q(db, "SELECT count(*) n FROM ops.appointments WHERE shipment_id = 'SHP1006' AND provenance = 'RUNTIME'")[0]["n"] == 1
    assert_invariants(db)


def test_transaction_rollback_restores_original(server, db, monkeypatch):
    """Fault injected after the supersede writes, before commit: nothing may persist."""
    fixture.build("morning")
    qid = _options(client("driver:DRV006"), "SHP1006", "12:00")[0]["quote_id"]
    real = booking._confirm

    def boom(*a, **kw):
        real(*a, **kw)
        raise RuntimeError("injected fault after supersede, before commit")
    monkeypatch.setattr(booking, "_confirm", boom)
    from psycopg_pool import ConnectionPool
    with ConnectionPool(settings.database_url, min_size=1, max_size=2) as pool:
        ctx = Ctx(q(db, "SELECT * FROM ops.principals WHERE principal_id = 'driver:DRV006'")[0], "rollback-drill")
        with pytest.raises(RuntimeError, match="injected fault"):
            booking.select_option(pool, ctx, qid, "rollback-key", True)
    assert q(db, "SELECT appointment_id FROM ops.appointments WHERE shipment_id = 'SHP1006' AND is_current")[0]["appointment_id"] == "APT1006"
    for table, where in [("holds", "shipment_id = 'SHP1006'"), ("appointments", "provenance = 'RUNTIME'"),
                         ("idempotency", "idem_key = 'rollback-key'"), ("outbox", "shipment_id = 'SHP1006'")]:
        assert q(db, f"SELECT count(*) n FROM ops.{table} WHERE {where}")[0]["n"] == 0, table
    assert_invariants(db)


def test_database_rejects_overlap_even_without_service(db):
    """The EXCLUDE constraint is the last line: a direct insert of an overlapping ACTIVE claim fails."""
    fixture.build("morning")
    with pytest.raises(psycopg.errors.ExclusionViolation):
        db.execute("""INSERT INTO ops.claims (facility_id, dock_id, during, kind, state, shipment_id)
                      VALUES ('FAC-JAI-01','DOCK-JAI-D4', tstzrange(%s, %s, '[)'), 'HOLD', 'ACTIVE', 'SHP1012')""", (T("12:00"), T("12:45")))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("""INSERT INTO ops.appointments (appointment_id, shipment_id, facility_id, dock_id, service, status, is_current,
                      booking_source, booked_at, provenance) VALUES ('X1','SHP1006','FAC-JAI-01','DOCK-JAI-D4',
                      tstzrange(%s, %s, '[)'), 'CONFIRMED', false, 'TEST', now(), 'TEST')""", (T("16:00"), T("16:45")))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with psycopg.connect(settings.database_url) as app_conn:
            app_conn.execute("SELECT driver_name FROM source.drivers")


def test_db_constraint_alone_under_ten_connections(db):
    """Without the service (and its dock lock): ten independent connections insert the same interval at once."""
    fixture.build("morning")
    results = [None] * 10
    gate = threading.Barrier(10)

    def ins(i):
        with psycopg.connect(settings.database_url) as c:
            gate.wait()
            try:
                with c.transaction():
                    c.execute("""INSERT INTO ops.claims (facility_id, dock_id, during, kind, state, shipment_id)
                                 VALUES ('FAC-JAI-01','DOCK-JAI-D2', tstzrange(%s, %s, '[)'), 'HOLD', 'ACTIVE', 'SHP1012')""",
                              (T("14:00"), T("14:45") if i % 2 else T("14:30")))
                results[i] = "inserted"
            except psycopg.errors.ExclusionViolation:
                results[i] = "exclusion_violation"
            except psycopg.errors.DeadlockDetected:
                results[i] = "deadlock_detected"     # Postgres may abort concurrent exclusion checks this way; still a rejection
    ts = [threading.Thread(target=ins, args=(i,)) for i in range(10)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert results.count("inserted") == 1 and all(r in ("inserted", "exclusion_violation", "deadlock_detected") for r in results), results
    with psycopg.connect(settings.admin_database_url) as c:
        n = c.execute("""SELECT count(*) FROM ops.claims WHERE dock_id = 'DOCK-JAI-D2' AND state = 'ACTIVE'
                         AND during && tstzrange(%s, %s, '[)')""", (T("14:00"), T("14:45"))).fetchone()[0]
    assert n == 1
    p = ROOT / "evidence" / "integrity" / "db_only_race.json"
    runs = json.loads(p.read_text())["runs"] if p.exists() else []
    p.write_text(json.dumps({"runs": (runs + [{r: results.count(r) for r in set(results)}])[-20:]}, indent=1))


def test_expiry_sweep_in_flight_cannot_be_overwritten_by_approval(server, db):
    """Regression for a lost update seen once in the full suite: the sweep had marked the hold EXPIRED (uncommitted)
    while the approval, having read it as AWAITING, later overwrote it with CONFIRMED — leaving a confirmed
    appointment with no dock claim. Forced interleaving: hold the sweep's row locks open, then approve."""
    import time
    fixture.build("morning")
    drv, wh = client("driver:DRV006"), client("wh:FAC-GGN-01")
    opts = drv.post("/api/driver/trips/SHP1021/options", json={}).json()["options"]
    h = drv.post(f"/api/driver/quotes/{opts[0]['quote_id']}/select", json={"commit": True}, headers=key()).json()["hold_id"]
    sweeper = psycopg.connect(settings.admin_database_url)
    sweeper.execute("UPDATE ops.holds SET state = 'EXPIRED', decided_by = 'system:expiry' WHERE hold_id = %s", (h,))
    sweeper.execute("UPDATE ops.claims SET state = 'RELEASED' WHERE hold_id = %s AND state = 'ACTIVE'", (h,))
    sweeper.execute("UPDATE ops.clock SET scenario_now = scenario_now + interval '31 minutes'")
    out = {}
    t = threading.Thread(target=lambda: out.update(r=wh.post(f"/api/warehouse/holds/{h}/respond", json={"decision": "APPROVE"}, headers=key())))
    t.start()
    time.sleep(0.5)                      # approval is now blocked behind the sweep's locks
    sweeper.commit()
    sweeper.close()
    t.join(30)
    state = q(db, "SELECT state FROM ops.holds WHERE hold_id = %s", h)[0]["state"]
    assert state == "EXPIRED", (state, out["r"].json())
    assert out["r"].status_code == 409 and out["r"].json()["code"] == "REQUEST_EXPIRED"
    assert_invariants(db)

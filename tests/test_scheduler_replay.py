"""Decision 8 replay and decision 7 starvation bound.

Before/after: the same facility planned at 08:25 (SHP1003 early in the yard, SHP1002 unloading) and at 09:36 (SHP1004 has
gated in late, SHP1002 is overrunning). Planning is proposals only: no booking is created; work in progress stays fixed with a
conservative end that grows while the unload overruns. Evidence: evidence/scheduler/replay.md.
"""
import json
from datetime import datetime, timezone

import psycopg

from app import fixture, scheduler
from app.feasibility import IST, Snapshot, hm
from app.settings import settings
from tests.conftest import ROOT, q

TRUCKS = ["SHP1002", "SHP1003", "SHP1004"]


def snapshot(name):
    clock = fixture.build(name)
    with psycopg.connect(settings.database_url) as conn:
        counts = conn.execute("SELECT (SELECT count(*) FROM ops.appointments), (SELECT count(*) FROM ops.holds)").fetchone()
        result = scheduler.compare(conn, "FAC-JAI-01")
        after = conn.execute("SELECT (SELECT count(*) FROM ops.appointments), (SELECT count(*) FROM ops.holds)").fetchone()
        snap = Snapshot(conn, "FAC-JAI-01", clock)
        fixed = [{"dock": snap.docks[d]["dock_code"], "since": hm(s), "conservative_end": hm(e), "shipment": sid}
                 for d, s, e, sid in snap.in_progress()]
        rel = {sid: {"ready": hm(snap.release(sid).release_at), "source": snap.release(sid).source_kind} for sid in TRUCKS}
        appt = {r[0]: f"{r[1]} {r[2]}" for r in conn.execute(
            """SELECT a.shipment_id, a.status, to_char(lower(a.service) AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') FROM ops.appointments a
               WHERE a.shipment_id = ANY(%s) AND a.is_current""", (TRUCKS,)).fetchall()}
    jobs = {j["shipment_id"]: j for j in result["priority_ageing"]["jobs"]}
    return {"clock": hm(clock), "fixed_work": fixed, "release": rel, "current_bookings": appt,
            "proposals": {sid: (f"{jobs[sid]['dock']} {jobs[sid]['local']}" if jobs[sid]["outcome"] == "PROPOSED" else jobs[sid]["outcome"])
                          for sid in TRUCKS if sid in jobs},
            "reason_codes": {sid: jobs[sid]["reason_codes"] for sid in TRUCKS if sid in jobs},
            "bookings_created_by_planning": (after[0] - counts[0]) + (after[1] - counts[1])}


def test_before_after_replay_early_late_unloading(server):
    before, after = snapshot("early0825"), snapshot("morning")
    fixture.build("morning")
    # planning never books
    assert before["bookings_created_by_planning"] == 0 and after["bookings_created_by_planning"] == 0
    # SHP1002 unloading: fixed work on D2 both times; conservative end = max(expected 09:18, now + 10) grows with the overrun
    b2 = next(f for f in before["fixed_work"] if f["shipment"] == "SHP1002")
    a2 = next(f for f in after["fixed_work"] if f["shipment"] == "SHP1002")
    assert b2["dock"] == a2["dock"] == "D2" and b2["conservative_end"] == "09:18" and a2["conservative_end"] == "09:46"
    assert after["current_bookings"]["SHP1002"].startswith("IN_PROGRESS")
    # SHP1003 early: ready from gate-in, not its plan; SHP1004 late: unknown at 08:25, ready from its 09:25 gate-in at 09:36
    assert before["release"]["SHP1003"] == {"ready": "08:35", "source": "GATE_OBSERVED"}
    assert before["release"]["SHP1004"]["source"] != "GATE_OBSERVED"
    assert after["release"]["SHP1004"] == {"ready": "09:40", "source": "GATE_OBSERVED"}
    for sid, prop in after["proposals"].items():           # nothing proposed on D2 before the overrun's conservative end
        if prop.startswith("D2 "):
            assert prop.split()[1][:5] >= "09:46", (sid, prop)
    _write(before, after)


def test_ageing_is_bounded_and_prevents_starvation():
    """+1 effective priority per 30 min waited, capped at 3 (HIGH): a LOW request cannot wait forever behind a stream of
    NORMAL/HIGH arrivals, but no ageing ever outranks CRITICAL (4)."""
    e = scheduler.effective_priority
    assert [e(1, m) for m in (0, 29, 30, 59, 60, 600)] == [1, 1, 2, 2, 3, 3]
    assert e(4, 0) == 4 and max(e(r, 10_000) for r in (1, 2, 3)) == 3
    # after 60 min a LOW request ties a fresh HIGH one and wins the tie on longer wait (ordering key: -eff, -waited)
    low, high = (-e(1, 60), -60), (-e(3, 0), 0)
    assert sorted([high, low]) == [low, high]


def _write(before, after):
    out = ROOT / "evidence" / "scheduler"
    out.mkdir(parents=True, exist_ok=True)
    doc = {"ran_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "before": before, "after": after}
    (out / "replay.json").write_text(json.dumps(doc, indent=2, default=str))
    rows = ["# Scheduler before/after replay (decision 8)", "",
            f"Generated {doc['ran_at_utc']} by `tests/test_scheduler_replay.py`. Same facility, same feasibility function, injected clock. "
            "Planning creates no booking (checked: 0 appointments/holds added).", "",
            "| | Before (08:25) | After (09:36) |", "|---|---|---|"]
    for sid, label in (("SHP1002", "unloading"), ("SHP1003", "early"), ("SHP1004", "late")):
        fb = next((f for f in before["fixed_work"] if f["shipment"] == sid), None)
        fa = next((f for f in after["fixed_work"] if f["shipment"] == sid), None)
        cell = lambda s, f: (f"fixed work {f['dock']} since {f['since']}, protected until {f['conservative_end']}" if f else  # noqa: E731
                             f"ready {s['release'][sid]['ready']} ({s['release'][sid]['source']}); booking {s['current_bookings'].get(sid, '—')}; "
                             f"proposal {s['proposals'].get(sid, 'no open request')}")
        rows.append(f"| {sid} ({label}) | {cell(before, fb)} | {cell(after, fa)} |")
    rows += ["", "SHP1002's protected end grows from 09:18 (expected unload end) to 09:46 (now + 10 min buffer) because the unload "
             "overran; no window on D2 is proposed before it. SHP1004's arrival is unknown at 08:25 and observed at 09:25 (ready 09:40 "
             "after the 15-min gate-to-dock allowance)."]
    (out / "replay.md").write_text("\n".join(rows))

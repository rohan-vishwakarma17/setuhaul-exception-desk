"""Milestone 4: the mandated replayable scenarios, one test each, through the real entry points.

Booking/coordinator steps go through the 4-worker HTTP server; chat steps run the real conversation engine and
tools with the deterministic REPLAY adapter (only the model's words and tool choices are scripted; never shown as
live). Every test writes what actually happened to evidence/scenarios/<id>.json before asserting, so a failing
run still leaves its evidence. `make scenarios` runs this file and builds evidence/scenarios/index.md.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from psycopg_pool import ConnectionPool

from app import conversation, fixture
from app.booking import Ctx
from app.feasibility import IST
from app.llm import ScriptedAdapter
from app.settings import settings
from tests import scenarios
from tests.conftest import ROOT, assert_invariants, client, q

OUT = ROOT / "evidence" / "scenarios"
LIVE = ("PENDING_CONFIRMATION", "CONFIRMED", "IN_PROGRESS")


@pytest.fixture(scope="module")
def pool():
    with ConnectionPool(settings.database_url, min_size=1, max_size=4) as p:
        yield p


def key():
    return {"Idempotency-Key": uuid.uuid4().hex}


def record(sid: str, title: str, fixture_name: str, entry: str, facts: dict, checks: dict[str, bool]) -> None:
    """Write the evidence first, then assert every check (names say what was verified)."""
    OUT.mkdir(parents=True, exist_ok=True)
    doc = {"scenario": sid, "title": title, "fixture": fixture_name, "entry_point": entry,
           "result": "PASS" if all(checks.values()) else "FAIL",
           "ran_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "checks": [{"check": k, "pass": bool(v)} for k, v in checks.items()], "facts": facts}
    (OUT / f"{sid}.json").write_text(json.dumps(doc, indent=2, default=str, ensure_ascii=False))
    failed = [k for k, v in checks.items() if not v]
    assert not failed, f"{sid}: {failed}\n{json.dumps(facts, default=str)[:2000]}"


def booking_snapshot(db) -> dict:
    return q(db, """SELECT (SELECT count(*) FROM ops.appointments) appointments, (SELECT count(*) FROM ops.holds) holds,
                    (SELECT count(*) FROM ops.claims WHERE state = 'ACTIVE') active_claims,
                    (SELECT md5(string_agg(appointment_id || status || is_current::text, ',' ORDER BY appointment_id))
                       FROM ops.appointments) appointment_digest""")[0]


def current(db, sid):
    return q(db, f"""SELECT appointment_id, status, dock_id FROM ops.appointments
                     WHERE shipment_id = %s AND is_current AND status IN {LIVE}""", sid)


def replay(pool, db, sc, build=True):
    if build:
        fixture.build(sc["fixture"])
    p = q(db, "SELECT * FROM ops.principals WHERE principal_id = %s", sc["principal"])[0]
    ctx = Ctx(p, f"scn-{uuid.uuid4().hex[:6]}")
    with pool.connection() as conn:
        cid = conversation.start(conn, ctx, sc["shipment"])["conversation_id"]
    views = []
    for text, script in sc["turns"]:
        adapter = ScriptedAdapter(script, sc["principal"])
        views.append(conversation.handle_message(pool, ctx, cid, text, uuid.uuid4().hex, adapter))
        assert adapter.i == len(script), f"script not fully consumed at {text!r}"
    return ctx, cid, views


def turns(db, cid):
    return q(db, """SELECT role, text_redacted AS text, mode, guard, tool_trace FROM ops.chat_turns
                    WHERE conversation_id = %s ORDER BY turn_id""", cid)


def transcript(db, cid):
    return [{"role": t["role"], "mode": t["mode"], "text": t["text"],
             "tools": [x["tool"] for x in (t["tool_trace"] or [])] or None, "guard": t["guard"]} for t in turns(db, cid)]


def hhmm(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone(IST).strftime("%H:%M")


# ---------------------------------------------------------------------------------------------------------- chat
def test_thr011_ask_only(pool, db, server):
    fixture.build("morning")
    before = booking_snapshot(db)
    _, cid, v = replay(pool, db, scenarios.THR011, build=False)
    after = booking_snapshot(db)
    t = turns(db, cid)
    record("THR011", "Ask-only question: options shown, zero booking mutations", "morning", "conversation engine (REPLAY)",
           {"before": before, "after": after, "transcript": transcript(db, cid)},
           {"booking tables unchanged (appointments, holds, active claims, status digest)": before == after,
            "options were read (get_options called)": any(x["tool"] == "get_options" for x in t[-1]["tool_trace"]),
            "no select/hold tool called": not any(x["tool"] == "select_option" for r in t for x in (r["tool_trace"] or [])),
            "reply passed the time guard": t[-1]["guard"] is None})


def test_thr010_ambiguous_trip(pool, db, server):
    _, cid, v = replay(pool, db, scenarios.THR010)
    record("THR010", "Two candidate trips: ask which one, then bind and record", "morning", "conversation engine (REPLAY)",
           {"transcript": transcript(db, cid), "bound_after_turn_1": v[0]["shipment_id"], "bound_after_turn_2": v[1]["shipment_id"],
            "eta_state": v[1]["state"].get("eta"), "shp1004_current": current(db, "SHP1004")},
           {"turn 1 binds no trip": v[0]["shipment_id"] is None,
            "turn 1 asks which trip": "Which one" in [x for x in v[0]["turns"] if x["role"] == "ASSISTANT"][-1]["text"],
            "turn 2 binds SHP1020": v[1]["shipment_id"] == "SHP1020",
            "ETA recorded as 18:45 for SHP1020": (v[1]["state"].get("eta") or {}).get("local") == "18:45",
            "SHP1004 (in yard) untouched": [a["appointment_id"] for a in current(db, "SHP1004")] == ["APT1004"]})


def test_thr001_thr009_duplicate(pool, db, server):
    """Seed: MSG015 is a messaging retry of MSG001 (new thread THR009, same dedupe key). Runtime: the same resend
    in a live chat, with a new transport/idempotency id, must not run the model or tools a second time."""
    fixture.build("morning")
    reqs = q(db, "SELECT request_id, state FROM ops.requests WHERE shipment_id = 'SHP1006' ORDER BY request_id")
    board = client("coord:FAC-JAI-01").get("/api/coordinator/facilities/FAC-JAI-01/board").json()
    shp1006_items = [i for i in board["needs_decision"] if i["shipment_id"] == "SHP1006"]
    # runtime resend
    p = q(db, "SELECT * FROM ops.principals WHERE principal_id = 'driver:DRV006'")[0]
    ctx = Ctx(p, "scn-dup")
    with pool.connection() as conn:
        cid = conversation.start(conn, ctx, "SHP1006")["conversation_id"]
    msg = "Traffic after Shahpura. Reaching around 11:20. Any slot after 12?"
    first = ScriptedAdapter([{"call": "get_trip_context"}, {"text": "Is 11:20 your arrival at the gate?"}], "driver:DRV006")
    conversation.handle_message(pool, ctx, cid, msg, "wa-9001", first)
    second = ScriptedAdapter([{"text": "SHOULD NOT RUN"}], "driver:DRV006")
    v2 = conversation.handle_message(pool, ctx, cid, msg, "wa-9009", second)
    t = turns(db, cid)
    record("THR001_THR009", "Messaging retry: one request, one case, one reply", "morning", "seed import + conversation engine (REPLAY)",
           {"requests": reqs, "board_items_for_SHP1006": shp1006_items, "transcript": transcript(db, cid),
            "resend_response": {"replayed": v2.get("replayed"), "duplicate_of_turn": v2.get("duplicate_of_turn")}},
           {"seed: EXC009 kept as DUPLICATE, not a second open request": {r["request_id"]: r["state"] for r in reqs}.get("EXC009") == "DUPLICATE",
            "seed: exactly one non-duplicate request for SHP1006": sum(r["state"] != "DUPLICATE" for r in reqs) == 1,
            "board shows SHP1006 at most once": len(shp1006_items) <= 1,
            "runtime: resend did not call the model": second.i == 0,
            "runtime: one driver turn and one reply stored": [x["role"] for x in t] == ["DRIVER", "ASSISTANT"],
            "runtime: response marks the resend": v2.get("duplicate_of_turn") is not None})


def test_shp1013_uncertain_delay(pool, db, server):
    fixture.build("morning")
    etas_before = q(db, "SELECT count(*) n FROM ops.eta_events WHERE shipment_id = 'SHP1013'")[0]["n"]
    snap_before = booking_snapshot(db)
    _, cid, v = replay(pool, db, scenarios.SHP1013, build=False)
    t = turns(db, cid)
    first_eta = next(x for x in t[1]["tool_trace"] if x["tool"] == "record_eta")["result"]
    second_eta = next(x for x in t[3]["tool_trace"] if x["tool"] == "record_eta")["result"]
    etas_after = q(db, "SELECT count(*) n FROM ops.eta_events WHERE shipment_id = 'SHP1013'")[0]["n"]
    record("SHP1013", "\"Late by one hour\": ask, never guess a basis; record once clarified", "morning", "conversation engine (REPLAY)",
           {"transcript": transcript(db, cid), "first_record_eta": first_eta, "second_record_eta": second_eta,
            "eta_events": {"before": etas_before, "after": etas_after}, "current": current(db, "SHP1013")},
           {"unclear delay is not recorded": first_eta.get("recorded") is False and first_eta.get("needs_clarification") == "DELAY_BASIS",
            "assistant asks one focused question": t[1]["text"].count("?") == 1,
            "clarified arrival recorded as 11:00": second_eta.get("recorded") is True and second_eta.get("expected_arrival_local") == "11:00",
            "exactly one new ETA event": etas_after == etas_before + 1,
            "no booking change without a choice": booking_snapshot(db) == snap_before,
            "pending request APT1013A still current": [a["appointment_id"] for a in current(db, "SHP1013")] == ["APT1013A"]})


def test_shp1015_maintenance_and_om004(pool, db, server):
    _, cid, _ = replay(pool, db, scenarios.SHP1015)
    case = q(db, "SELECT * FROM ops.cases WHERE shipment_id = 'SHP1015'")[0]
    client("coord:FAC-JAI-01").get("/api/coordinator/ops-status")        # on-wake tick routes the escalation
    note = q(db, "SELECT notification_status FROM ops.cases WHERE case_id = %s", case["case_id"])[0]["notification_status"]
    om004 = q(db, "SELECT operational_message_id, delivery_status, recipient_address FROM source.operational_messages WHERE operational_message_id = 'OM004'")
    record("SHP1015", "Reefer, only reefer dock in maintenance: owned escalation; failed contact re-routed", "evening",
           "conversation engine (REPLAY) + worker",
           {"transcript": transcript(db, cid), "case": {k: case[k] for k in ("case_id", "trigger", "owner_principal", "status", "due_at")},
            "blocked": case["context"]["blocked"], "notification_status": note, "seed_OM004": om004},
           {"case opened with an owner and a due time": case["trigger"] == "NO_FEASIBLE_SLOT" and case["owner_principal"] == "coord:FAC-JAI-01"
            and case["due_at"] is not None,
            "D5 rejected for DOCK_OUTAGE": any(b["dock"] == "D5" and "DOCK_OUTAGE" in b["reasons"] for b in case["context"]["blocked"]),
            "existing booking APT1015A kept": q(db, "SELECT status FROM ops.appointments WHERE appointment_id = 'APT1015A'")[0]["status"] == "CONFIRMED",
            "seed OM004 recorded as FAILED (never treated as notified)": bool(om004) and om004[0]["delivery_status"] == "FAILED",
            "night contact FAILED, shift manager DELIVERED": "NIGHT_SHIFT_COORDINATOR: FAILED" in note and "SHIFT_MANAGER (CON003): DELIVERED" in note})


# ---------------------------------------------------------------------------------------------------- booking core
def test_shp1002_overrun(server, db):
    fixture.build("batch0955")
    board = client("coord:FAC-JAI-01").get("/api/coordinator/facilities/FAC-JAI-01/board").json()
    opts = client("driver:DRV004").post("/api/driver/trips/SHP1004/options", json={"limit": 4}).json()
    d2_10 = [b for b in opts["earlier_windows_blocked"] if b["dock"] == "D2" and b["local"] == "10:00"]
    ip = [x for x in board["in_progress"] if x.get("shipment_id") == "SHP1002"]
    record("SHP1002", "Unload overrun: fixed work protected with a conservative end", "batch0955 (09:55)", "HTTP API",
           {"in_progress": ip, "d2_10_00_verdict": d2_10, "offered": [f"{o['dock']} {o['local']}" for o in opts["options"]],
            "apt1002": q(db, "SELECT status, is_current FROM ops.appointments WHERE appointment_id = 'APT1002'")},
           {"SHP1002 shown as in-progress fixed work": len(ip) == 1,
            "D2 10:00 refused as IN_PROGRESS_PROTECTED (09:55 + 10 min buffer > 10:00)": bool(d2_10) and "IN_PROGRESS_PROTECTED" in d2_10[0]["reasons"],
            "no D2 option overlaps the conservative end": not any(o["dock"] == "D2" and o["local"].startswith("10:") for o in opts["options"]),
            "APT1002 untouched (IN_PROGRESS)": q(db, "SELECT status FROM ops.appointments WHERE appointment_id = 'APT1002'")[0]["status"] == "IN_PROGRESS"})


def test_shp1003_early_arrival(server, db):
    fixture.build("early0825")
    before = booking_snapshot(db)
    opts = client("driver:DRV003").post("/api/driver/trips/SHP1003/options", json={"limit": 4}).json()
    starts = [hhmm(o["start"]) for o in opts["options"]]
    record("SHP1003", "Early at the gate: release from gate-in; no earlier dock exists, booking kept", "early0825 (08:25)", "HTTP API",
           {"release": opts["release"], "offered": [f"{o['dock']} {o['local']}" for o in opts["options"]],
            "current": opts["current_appointment"]},
           {"release from observed gate-in (08:20 + 15 min)": opts["release"]["source"] == "GATE_OBSERVED" and hhmm(opts["release"]["ready_at"]) == "08:35",
            "nothing offered before the booked 09:00 (earlier slots started before release)": all(s >= "09:00" for s in starts),
            "early arrival does not jump the queue: booking APT1003 kept": [a["appointment_id"] for a in current(db, "SHP1003")] == ["APT1003"],
            "reading options changed nothing": booking_snapshot(db) == before})


def test_shp1004_waiting_late(server, db):
    fixture.build("morning")
    drv = client("driver:DRV004")
    opts = drv.post("/api/driver/trips/SHP1004/options", json={"limit": 3}).json()
    first = opts["options"][0]
    r = drv.post(f"/api/driver/quotes/{first['quote_id']}/select", json={"commit": True}, headers=key())
    body = r.json()
    old = q(db, "SELECT status, is_current, superseded_by FROM ops.appointments WHERE appointment_id = 'APT1004'")[0]
    notes = q(db, "SELECT count(*) n FROM ops.outbox WHERE kind = 'BOOKING_CONFIRMED' AND shipment_id = 'SHP1004'")[0]["n"]
    inv = assert_invariants(db)
    held = q(db, "SELECT count(*) n FROM ops.claims c JOIN ops.holds h USING (hold_id) WHERE h.hold_id = %s AND c.state = 'ACTIVE'",
             body.get("hold_id"))[0]["n"]
    record("SHP1004", "In the yard after the slot started: release from gate-in, not the stale ETA; hold, never confirm unverified",
           "morning", "HTTP API",
           {"release": opts["release"], "offered": [f"{o['dock']} {o['local']}" for o in opts["options"]], "select": body,
            "old_appointment": old, "booking_confirmed_notifications": notes, "invariants": inv},
           {"release from gate-in 09:25 + 15 = 09:40 (declared ETA 09:20 ignored)": opts["release"]["source"] == "GATE_OBSERVED"
            and hhmm(opts["release"]["ready_at"]) == "09:40",
            "every option starts at or after 09:40": all(hhmm(o["start"]) >= "09:40" for o in opts["options"]),
            "selection held the window (claim active) but did not confirm": r.status_code == 200 and body.get("outcome") == "HELD" and held == 1,
            "unverified gross weight named as the blocker": body.get("needs") == ["GROSS_WEIGHT"],
            "old booking APT1004 kept as current": old["status"] == "CONFIRMED" and old["is_current"] is True,
            "no confirmation notification sent": notes == 0})


def test_shp1005_breakdown(server, db):
    fixture.build("morning")
    opts = client("driver:DRV005").post("/api/driver/trips/SHP1005/options", json={"limit": 4}).json()
    apt = q(db, "SELECT status, is_current, at_risk_reason FROM ops.appointments WHERE appointment_id = 'APT1005'")[0]
    d3_early = [o for o in opts["options"] if o["dock"] == "D3" and hhmm(o["start"]) < "13:00"]
    record("SHP1005", "Assigned dock broke down (D3 09:15–13:00): at risk, kept until the driver chooses", "morning", "HTTP API",
           {"apt1005": apt, "offered": [f"{o['dock']} {o['local']}" for o in opts["options"]],
            "blocked_sample": opts["earlier_windows_blocked"][:8]},
           {"APT1005 flagged at risk for the outage": "outage" in (apt["at_risk_reason"] or ""),
            "APT1005 kept (not silently cancelled)": apt["status"] == "CONFIRMED" and apt["is_current"],
            "no D3 option inside the breakdown": not d3_early,
            "options exist after the breakdown": bool(opts["options"])})


def test_shp1008_cancelled(server, db):
    fixture.build("morning")
    before = booking_snapshot(db)
    drv = client("driver:DRV008")
    st = drv.get("/api/driver/trips/SHP1008/status").json()
    r = drv.post("/api/driver/trips/SHP1008/options", json={})
    claim = q(db, "SELECT state FROM ops.claims WHERE appointment_id = 'APT1008'")
    record("SHP1008", "Cancelled shipment: status only, no capacity held, no booking commands", "morning", "HTTP API",
           {"status": st, "options_http": r.status_code, "options_body": r.json(), "apt1008_claims": claim},
           {"status says cancelled and closed": st["trip_status"] == "CANCELLED" and st["appointment"] is None,
            "booking commands refused with TRIP_CLOSED": r.status_code == 409 and r.json()["code"] == "TRIP_CLOSED",
            "cancelled booking holds no active claim": all(c["state"] != "ACTIVE" for c in claim),
            "nothing changed": booking_snapshot(db) == before})


def test_shp1014_conflict(server, db):
    fixture.build("batch0955")
    opts = client("driver:DRV014").post("/api/driver/trips/SHP1014/options", json={"limit": 4}).json()
    apt = q(db, "SELECT status, is_current, quarantine_reason FROM ops.appointments WHERE appointment_id = 'APT1014A'")[0]
    record("SHP1014", "21 t CRITICAL load pending on a 20 t dock: conflict flagged, never re-offered", "batch0955 (09:55)", "HTTP API",
           {"apt1014a": apt, "offered": [f"{o['dock']} {o['local']}" for o in opts["options"]]},
           {"legacy request kept and flagged, not deleted": apt["status"] == "PENDING_CONFIRMATION" and "WEIGHT" in (apt["quarantine_reason"] or ""),
            "D1 (20 t) never offered": all(o["dock"] != "D1" for o in opts["options"]),
            "compatible options exist": bool(opts["options"])})


def test_shp1016_heavy(server, db):
    fixture.build("morning")
    opts = client("driver:DRV007").post("/api/driver/trips/SHP1016/options", json={"limit": 4}).json()
    record("SHP1016", "31 t heavy load: only the heavy dock D6 is ever offered", "morning", "HTTP API",
           {"offered": [f"{o['dock']} {o['local']}" for o in opts["options"]], "release": opts["release"]},
           {"options exist": bool(opts["options"]), "every option is on D6": all(o["dock"] == "D6" for o in opts["options"])})


def test_shp1018_no_show(server, db):
    fixture.build("morning")
    admin, coord = client("admin"), client("coord:FAC-JAI-01")
    flagged = lambda: q(db, "SELECT no_show_suspected_at IS NOT NULL f, status, is_current FROM ops.appointments WHERE appointment_id = 'APT1018'")[0]  # noqa: E731
    claim = lambda: q(db, "SELECT state FROM ops.claims WHERE appointment_id = 'APT1018'")[0]["state"]  # noqa: E731
    admin.post("/api/demo/clock/advance", json={"minutes": 169})                 # 09:36 -> 12:25, inside the 30 min grace
    at_1225 = flagged()
    admin.post("/api/demo/clock/advance", json={"minutes": 5})                   # 12:30 = 12:00 + 30 (Jaipur RULE002)
    at_1230, claim_1230 = flagged(), claim()
    case = q(db, "SELECT * FROM ops.cases WHERE shipment_id = 'SHP1018' AND trigger = 'NO_SHOW_SUSPECTED'")
    msg = q(db, "SELECT payload->>'text' t FROM ops.outbox WHERE dedupe_key = 'NOSHOW:APT1018'")
    other = client("coord:FAC-GGN-01").post(f"/api/coordinator/cases/{case[0]['case_id']}/confirm-no-show") if case else None
    conf = coord.post(f"/api/coordinator/cases/{case[0]['case_id']}/confirm-no-show") if case else None
    again = coord.post(f"/api/coordinator/cases/{case[0]['case_id']}/confirm-no-show") if case else None
    grace = {r["facility_id"]: r["no_show_grace_min"] for r in q(db, "SELECT facility_id, no_show_grace_min FROM ops.facility_policy")}
    inv = assert_invariants(db)
    record("SHP1018", "No gate-in by slot + facility grace: flagged and handed to a coordinator, who confirms", "morning → 12:25 → 12:30",
           "HTTP API (demo clock) + worker + coordinator action",
           {"grace_by_facility": grace, "at_12_25": at_1225, "at_12_30": at_1230, "claim_at_12_30": claim_1230,
            "case": case and {k: case[0][k] for k in ("case_id", "trigger", "owner_principal", "status", "due_at", "next_action")},
            "driver_message": msg and msg[0]["t"], "other_facility_http": other and other.status_code,
            "confirm": conf and conf.json(), "second_confirm_http": again and again.status_code,
            "after_confirm": flagged(), "claim_after_confirm": claim(), "invariants": inv},
           {"grace is facility-local (JAI 30, GGN 20)": grace == {"FAC-JAI-01": 30, "FAC-GGN-01": 20},
            "not flagged at 12:25 (inside grace)": at_1225["f"] is False,
            "flagged at 12:30 but booking and dock still held": at_1230["f"] is True and at_1230["status"] == "CONFIRMED" and claim_1230 == "ACTIVE",
            "case owned by the Jaipur coordinator": bool(case) and case[0]["owner_principal"] == "coord:FAC-JAI-01",
            "driver told the slot is still held": bool(msg) and "still held" in msg[0]["t"],
            "Gurugram coordinator cannot confirm": other is not None and other.status_code == 403,
            "coordinator confirm: NO_SHOW and dock released": conf is not None and conf.status_code == 200
            and flagged()["status"] == "NO_SHOW" and claim() == "RELEASED",
            "second confirm refused": again is not None and again.status_code == 409})


def test_shp1019_closed(server, db):
    fixture.build("evening")
    drv = client("driver:DRV008")
    st = drv.get("/api/driver/trips/SHP1019/status").json()
    r = drv.post("/api/driver/trips/SHP1019/options", json={})
    record("SHP1019", "Closed shipment (THR012): minimal status, no booking path", "evening", "HTTP API",
           {"status": st, "options_http": r.status_code, "options_body": r.json()},
           {"status is CANCELLED with a dispatch message": st["trip_status"] == "CANCELLED" and "Contact dispatch" in st["message"],
            "no appointment exposed": st["appointment"] is None,
            "options refused with TRIP_CLOSED": r.status_code == 409 and r.json()["code"] == "TRIP_CLOSED"})

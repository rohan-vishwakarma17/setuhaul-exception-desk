"""M4-AT2 — the brief's connected scenario, as one replayable run through the real entry points (morning fixture, 09:36).

1. SHP1006: delay → clarification → later options → a comparison → back to the first list
2. Several requests against Jaipur: the facility plan (FCFS vs priority-and-ageing) over the open requests
3. Two drivers choose the same capacity: SHP1012 takes D1 13:00 first; SHP1006 picks it, is told it was taken, books the next
4. A gate-in (SHP1013) is batched into the 5-minute window; the batch recalculates with fixed work (SHP1002 unloading) kept
5. Maintenance on the only heavy dock: SHP1016 has no safe window → owned escalation with a due time

Chat steps use the REPLAY adapter (scripted model words and tool choices; real tools, database, worker); never shown as live.
Evidence: evidence/demo/connected_demo.md + .json.
"""
import json
import uuid
from datetime import datetime, timezone

import pytest
from psycopg_pool import ConnectionPool

from app import conversation, fixture
from app.booking import Ctx
from app.feasibility import IST
from app.llm import ScriptedAdapter
from app.settings import settings
from tests.conftest import ROOT, assert_invariants, client, q

OUT = ROOT / "evidence" / "demo"


@pytest.fixture(scope="module")
def pool():
    with ConnectionPool(settings.database_url, min_size=1, max_size=4) as p:
        yield p


class Chat:
    def __init__(self, pool, db, principal, shipment):
        self.pool, self.db, self.principal = pool, db, principal
        self.ctx = Ctx(q(db, "SELECT * FROM ops.principals WHERE principal_id = %s", principal)[0], f"demo-{uuid.uuid4().hex[:6]}")
        with pool.connection() as conn:
            self.cid = conversation.start(conn, self.ctx, shipment)["conversation_id"]

    def say(self, text, script):
        a = ScriptedAdapter(script, self.principal)
        v = conversation.handle_message(self.pool, self.ctx, self.cid, text, uuid.uuid4().hex, a)
        assert a.i == len(script), f"script not consumed at {text!r}"
        tid = [t for t in v["turns"] if t["role"] == "ASSISTANT"][-1]["turn_id"]
        last = q(self.db, "SELECT guard, text_raw FROM ops.chat_turns WHERE turn_id = %s", tid)[0]
        assert last["guard"] is None, last           # every scripted reply states only tool-returned times
        return v

    def tool(self, name, nth=-1):
        traces = [t for r in q(self.db, "SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT' ORDER BY turn_id",
                                self.cid) for t in r["tool_trace"] if t["tool"] == name]
        return traces[nth]["result"]

    def transcript(self):
        return [{"role": r["role"], "mode": r["mode"], "text": r["text_redacted"], "tools": [t["tool"] for t in r["tool_trace"]] or None}
                for r in q(self.db, "SELECT role, mode, text_redacted, tool_trace FROM ops.chat_turns WHERE conversation_id = %s ORDER BY turn_id",
                           self.cid)]


def windows(res):
    return [f"{o['dock']} {o['window']}" for o in res["options"]]


def test_connected_demo(pool, db, server):
    fixture.build("morning")
    coord, admin = client("coord:FAC-JAI-01"), client("admin")
    ev = {"fixture": "morning (09:36 IST, 4 Aug 2026 snapshot)", "steps": []}

    # 1 ── delay, clarification, later options, comparison ──────────────────────────────────────────────────────────
    a = Chat(pool, db, "driver:DRV006", "SHP1006")
    a.say("Tyre damaged near Shahpura, around 90 minutes late", [
        {"call": "get_trip_context"},
        {"call": "record_eta", "args": {"kind": "DELAY_MINUTES", "minutes": 90, "minutes_meaning": "UNKNOWN", "cause": "BREAKDOWN_NOT_FIXED", "hedged": True}},
        {"text": "Sorry about the tyre. Is it fixed now, and is 90 minutes the total delay to reaching Jaipur DC?"}])
    a.say("fixed now, 90 min is total. anything after 1 pm?", [
        {"call": "record_eta", "args": {"kind": "DELAY_MINUTES", "minutes": 90, "minutes_meaning": "TOTAL_DELAY", "cause": "BREAKDOWN_FIXED", "hedged": True}},
        {"call": "set_constraints", "args": {"earliest_local": "1pm"}},
        {"call": "get_options", "args": {"limit": 3}},
        {"text": "Thanks — free when I checked, from 13:00: 1) D1 13:00–13:45, 2) D2 13:00–13:45, 3) D3 13:00–13:45. Which one?"}])
    first_list = windows(a.tool("get_options"))
    a.say("and what about after 3?", [
        {"call": "set_constraints", "args": {"earliest_local": "3pm"}},
        {"call": "get_options", "args": {"limit": 3}},
        {"text": "From 15:00: 1) D1 15:00–15:45, 2) D2 15:00–15:45, 3) D3 15:00–15:45. The earlier list started at 13:00."}])
    later_list = windows(a.tool("get_options"))
    a.say("13:00 is better, show me those again", [
        {"call": "set_constraints", "args": {"earliest_local": "1pm"}},
        {"call": "get_options", "args": {"limit": 3}},
        {"text": "Checked again: 1) D1 13:00–13:45, 2) D2 13:00–13:45, 3) D3 13:00–13:45."}])
    ev["steps"].append({"step": "1 delay, clarification, options, comparison", "first_list": first_list, "later_list": later_list})
    assert first_list[0].startswith("D1 13:00") and later_list[0].startswith("D1 15:00")

    # 2 ── several requests against the same facility ─────────────────────────────────────────────────────────────────
    plan = coord.get("/api/coordinator/facilities/FAC-JAI-01/plan").json()
    ev["steps"].append({"step": "2 facility plan over open requests (proposals only)",
                        "fcfs": [(j["shipment_id"], j["priority"], j.get("dock"), j.get("local") or j["outcome"]) for j in plan["fcfs"]["jobs"]],
                        "priority_ageing": [(j["shipment_id"], j["priority"], j.get("dock"), j.get("local") or j["outcome"], j["reason_codes"])
                                            for j in plan["priority_ageing"]["jobs"]],
                        "differences": plan["differences"]})
    assert len(plan["fcfs"]["jobs"]) >= 3
    for pol in ("fcfs", "priority_ageing"):           # found by this demo: a chat request + the seed request planned SHP1006 twice
        sids = [j["shipment_id"] for j in plan[pol]["jobs"]]
        assert len(sids) == len(set(sids)), (pol, sids)

    # 3 ── two drivers, same capacity; the loser is told what changed ───────────────────────────────────────────────
    b = client("driver:DRV012")
    bo = b.post("/api/driver/trips/SHP1012/options", json={"earliest_start": "2026-08-04T13:00:00+05:30", "limit": 3}).json()
    b_first = bo["options"][0]
    assert b_first["dock"] == "D1" and b_first["local"].startswith("13:00")
    b_sel = b.post(f"/api/driver/quotes/{b_first['quote_id']}/select", json={"commit": True}, headers={"Idempotency-Key": uuid.uuid4().hex}).json()
    assert b_sel["outcome"] == "CONFIRMED"
    a.say("book the first one", [
        {"call": "select_option", "args": {"option_number": 1}},
        {"text": "That window was just taken while you were deciding. Your current booking is unchanged. Shall I look again and book the next free window?"}])
    refusal = a.tool("select_option")
    a.say("yes please", [
        {"call": "get_options", "args": {"limit": 3}},
        {"call": "select_option", "args": {"option_number": 1}},
        {"text": "Done — it's confirmed. The card shows your dock and time; your earlier booking is released."}])
    won = a.tool("select_option")
    ev["steps"].append({"step": "3 same capacity: SHP1012 first, SHP1006 refused then rebooked",
                        "shp1012": f"{b_sel['dock']} {b_sel['local']} {b_sel['outcome']}", "shp1006_refusal": refusal,
                        "shp1006_final": {k: won.get(k) for k in ("outcome", "dock", "local", "message")}})
    assert refusal.get("outcome") == "REFUSED" or refusal.get("error") or refusal.get("code"), refusal
    assert won.get("outcome") == "CONFIRMED" and won.get("dock") != "D1"
    assert not any(x in json.dumps(refusal) for x in ("DRV012", "SHP1012"))           # no other driver's details (decision 11)

    # 4 ── a check-in is batched; the batch recalculates with fixed work kept ─────────────────────────────────────────
    gate = coord.post("/api/admin/shipments/SHP1013/checkin", json={"step": "GATE_IN"}).json()
    job = q(db, "SELECT run_at, payload FROM ops.jobs WHERE kind = 'FACILITY_BATCH' AND state = 'PENDING' ORDER BY run_at DESC LIMIT 1")[0]
    apt1002_before = q(db, "SELECT status, service FROM ops.appointments WHERE appointment_id = 'APT1002'")[0]
    admin.post("/api/demo/clock/advance", json={"minutes": 5})
    run = q(db, "SELECT window_start, trigger_events, result FROM ops.batch_runs ORDER BY ran_at_wall DESC LIMIT 1")[0]
    jobs13 = [j for j in run["result"]["priority_ageing"]["jobs"] if j["shipment_id"] == "SHP1013"]
    apt1002_after = q(db, "SELECT status, service FROM ops.appointments WHERE appointment_id = 'APT1002'")[0]
    ev["steps"].append({"step": "4 gate-in batched; batch recalculated", "gate_in": gate,
                        "batch_window_end": job["run_at"].astimezone(IST).strftime("%H:%M"), "events_in_batch": job["payload"]["events"],
                        "batch_trigger_events": run["trigger_events"], "shp1013_in_batch": jobs13,
                        "fixed_work_APT1002": {"before": str(apt1002_before), "after": str(apt1002_after)}})
    assert any(e.startswith("CHECKIN:SHP1013") for e in job["payload"]["events"])
    assert apt1002_before == apt1002_after and apt1002_after["status"] == "IN_PROGRESS"
    if jobs13:
        assert jobs13[0]["ready"] == "09:51"                     # gate-in 09:36 + 15 min allowance, not the old declared ETA

    # 5 ── no safe slot → owned escalation ────────────────────────────────────────────────────────────────────────────
    out = coord.post("/api/admin/outages", json={"dock_id": "DOCK-JAI-D6", "start": "2026-08-04T09:40:00+05:30",
                                                 "end": "2026-08-04T21:30:00+05:30", "reason": "heavy dock leveller maintenance",
                                                 "kind": "MAINTENANCE"}).json()
    c = Chat(pool, db, "driver:DRV007", "SHP1016")
    c.say("Heavy load, reaching around 12, need a slot today", [
        {"call": "get_trip_context"},
        {"call": "get_options", "args": {"limit": 3}},
        {"call": "hand_off", "args": {"trigger": "NO_FEASIBLE_SLOT", "summary": "heavy load; only heavy dock D6 under maintenance until close"}},
        {"text": "I'm sorry — the only heavy dock is under maintenance for the rest of today, so there is no safe window. "
                 "A Jaipur coordinator now owns this; the case card shows when they will reply. Your current booking stays on record."}])
    case = q(db, "SELECT case_id, trigger, owner_principal, status, due_at, context FROM ops.cases WHERE shipment_id = 'SHP1016'")[0]
    ev["steps"].append({"step": "5 heavy dock maintenance → owned escalation", "outage": out,
                        "case": {k: (v.astimezone(IST).strftime("%H:%M") if k == "due_at" else v) for k, v in case.items() if k != "context"},
                        "blocked": case["context"].get("blocked", [])[:5]})
    assert case["trigger"] == "NO_FEASIBLE_SLOT" and case["owner_principal"] == "coord:FAC-JAI-01" and case["due_at"]

    ev["invariants"] = assert_invariants(db)
    ev["transcripts"] = {"SHP1006 (DRV006)": a.transcript(), "SHP1016 (DRV007)": c.transcript()}
    _write(ev)


def _write(ev):
    OUT.mkdir(parents=True, exist_ok=True)
    ev["ran_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (OUT / "connected_demo.json").write_text(json.dumps(ev, indent=2, default=str, ensure_ascii=False))
    L = ["# Connected demo (M4-AT2)", "",
         f"Run {ev['ran_at_utc']} · fixture {ev['fixture']} · chat steps **REPLAY** (scripted model words and tool choices; "
         "real tools, database, booking service and worker) · invariants after the run: "
         + ", ".join(f"{k}={v}" for k, v in ev["invariants"].items()), ""]
    s = ev["steps"]
    L += ["## 1 · Delay, clarification, later options, comparison", f"- From 13:00: {', '.join(s[0]['first_list'])}",
          f"- From 15:00 (comparison): {', '.join(s[0]['later_list'])}", "",
          "## 2 · Several requests against Jaipur (plan = proposals only)", "| FCFS | Priority + ageing |", "|---|---|"]
    for f, p in zip(s[1]["fcfs"], s[1]["priority_ageing"]):
        L.append(f"| {f[0]} ({f[1]}) → {f[2] or ''} {f[3]} | {p[0]} ({p[1]}) → {p[2] or ''} {p[3]} · {', '.join(p[4])} |")
    L += ["", "## 3 · Two drivers choose the same capacity", f"- SHP1012: {s[2]['shp1012']}",
          f"- SHP1006 chose the same window → `{s[2]['shp1006_refusal'].get('code') or s[2]['shp1006_refusal'].get('error')}`: "
          f"{s[2]['shp1006_refusal'].get('message')}",
          f"- SHP1006 then: {s[2]['shp1006_final']['outcome']} {s[2]['shp1006_final']['dock']} {s[2]['shp1006_final']['local']}", "",
          "## 4 · Check-in batched; scheduler recalculates, fixed work kept",
          f"- Gate-in SHP1013 at {s[3]['gate_in']['at_local']} → batch window ending {s[3]['batch_window_end']} (events: {', '.join(s[3]['events_in_batch'])})",
          f"- SHP1013 in the recalculated plan: {s[3]['shp1013_in_batch']}",
          f"- APT1002 (SHP1002 unloading) before = after: {s[3]['fixed_work_APT1002']['after']}", "",
          "## 5 · No safe slot → owned escalation",
          f"- Outage {s[4]['outage'].get('outage_id')} on D6; stale holds {s[4]['outage'].get('stale_holds')}, flagged bookings {s[4]['outage'].get('at_risk_appointments')}",
          f"- Case {s[4]['case']['case_id']}: {s[4]['case']['trigger']}, owner {s[4]['case']['owner_principal']}, reply due {s[4]['case']['due_at']}", ""]
    for name, turns in ev["transcripts"].items():
        L += [f"## Transcript · {name}", ""] + [f"- **{t['role']}** ({t['mode']}){' [' + ', '.join(t['tools']) + ']' if t['tools'] else ''}: {t['text']}" for t in turns] + [""]
    (OUT / "connected_demo.md").write_text("\n".join(L))

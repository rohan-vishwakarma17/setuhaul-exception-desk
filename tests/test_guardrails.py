"""Behavioural guardrails from the brief and instructor Q&A: next best action (an on-time driver is acknowledged, not
rescheduled) and bounded follow-ups (two reminders, then a coordinator owns it). REPLAY adapter, real tools/DB/worker."""
import uuid

import pytest
from psycopg_pool import ConnectionPool

from app import conversation, fixture
from app.booking import Ctx
from app.llm import ScriptedAdapter
from app.settings import settings
from tests import scenarios
from tests.conftest import client, q


@pytest.fixture(scope="module")
def pool():
    with ConnectionPool(settings.database_url, min_size=1, max_size=4) as p:
        yield p


def chat(pool, db, principal, shipment, turns):
    ctx = Ctx(q(db, "SELECT * FROM ops.principals WHERE principal_id = %s", principal)[0], f"g-{uuid.uuid4().hex[:6]}")
    with pool.connection() as conn:
        cid = conversation.start(conn, ctx, shipment)["conversation_id"]
    for text, script in turns:
        a = ScriptedAdapter(script, principal)
        conversation.handle_message(pool, ctx, cid, text, uuid.uuid4().hex, a)
        assert a.i == len(script)
    return cid


def test_on_time_driver_is_acknowledged_not_rescheduled(pool, db, server):
    fixture.build("morning")
    before = q(db, "SELECT count(*) n FROM ops.quotes")[0]["n"], q(db, "SELECT md5(string_agg(appointment_id||status, ',' ORDER BY 1)) d FROM ops.appointments")[0]["d"]
    cid = chat(pool, db, "driver:DRV008", "SHP1019", [("On schedule, will reach Jaipur DC by 3:30 pm", [
        {"call": "get_trip_context"},
        {"text": "Thanks for the update. Your 16:00–17:00 slot on D4 is unchanged; see you at the gate."}])])
    tools = [t["tool"] for r in q(db, "SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'", cid)
             for t in r["tool_trace"]]
    after = q(db, "SELECT count(*) n FROM ops.quotes")[0]["n"], q(db, "SELECT md5(string_agg(appointment_id||status, ',' ORDER BY 1)) d FROM ops.appointments")[0]["d"]
    assert tools == ["get_trip_context"] and after == before            # no option search, no booking change


def test_silent_driver_gets_two_reminders_then_a_coordinator(pool, db, server):
    fixture.build("morning")
    cid = chat(pool, db, "driver:DRV013", "SHP1013", scenarios.SHP1013["turns"][:1])    # assistant asks a question
    admin = client("admin")
    roles = lambda: [r["role"] for r in q(db, "SELECT role FROM ops.chat_turns WHERE conversation_id = %s ORDER BY turn_id", cid)]  # noqa: E731
    admin.post("/api/demo/clock/advance", json={"minutes": 9})
    assert roles() == ["DRIVER", "ASSISTANT"]                                            # not yet
    admin.post("/api/demo/clock/advance", json={"minutes": 1})
    admin.post("/api/demo/clock/advance", json={"minutes": 10})
    assert roles() == ["DRIVER", "ASSISTANT", "SYSTEM", "SYSTEM"]                        # two reminders, same question
    reminders = [r["text_raw"] for r in q(db, "SELECT text_raw FROM ops.chat_turns WHERE conversation_id = %s AND role = 'SYSTEM'", cid)]
    assert all(r.startswith("Reminder: ") and r.endswith("?") for r in reminders)
    admin.post("/api/demo/clock/advance", json={"minutes": 10})
    case = q(db, "SELECT trigger, owner_principal, driver_followups FROM ops.cases WHERE shipment_id = 'SHP1013'")
    assert case == [{"trigger": "DRIVER_UNRESPONSIVE", "owner_principal": "coord:FAC-JAI-01", "driver_followups": 2}]
    admin.post("/api/demo/clock/advance", json={"minutes": 30})
    assert roles().count("SYSTEM") == 2 and len(q(db, "SELECT 1 FROM ops.cases WHERE shipment_id = 'SHP1013'")) == 1   # bounded


@pytest.mark.parametrize("said", ["ORD-260804-020", "020", "SHP1020"])
def test_choose_trip_accepts_what_the_driver_said(pool, db, server, said):
    """Found in the live evaluation: the model passed the order reference and told DRV004 their own trip was not theirs."""
    fixture.build("morning")
    cid = chat(pool, db, "driver:DRV004", None, [("I will be late by 45 minutes.", [
        {"call": "get_trip_context"}, {"text": "Which trip: ORD-260804-004 or ORD-260804-020?"}]),
        ("the 020 one", [{"call": "choose_trip", "args": {"shipment_id": said}}, {"text": "Got it, ORD-260804-020."}])])
    assert q(db, "SELECT shipment_id FROM ops.conversations WHERE conversation_id = %s", cid)[0]["shipment_id"] == "SHP1020"


def test_choose_trip_never_binds_someone_elses_trip(pool, db, server):
    fixture.build("morning")
    cid = chat(pool, db, "driver:DRV004", None, [("late", [{"call": "choose_trip", "args": {"shipment_id": "SHP1006"}},
                                                         {"text": "Which of your trips?"}])])
    res = q(db, "SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'", cid)[0]["tool_trace"][0]["result"]
    assert res["bound"] is False and res["error"] == "NOT_AMONG_YOUR_TRIPS" and "SHP1006" not in str(res["eligible_trips"])
    assert q(db, "SELECT shipment_id FROM ops.conversations WHERE conversation_id = %s", cid)[0]["shipment_id"] is None


def test_time_guard_reads_native_digits_and_script_is_recorded(pool, db, server):
    """Any-language chat: a reply that invents a time written in Devanagari digits is still caught, and the chat's script
    is recorded for the coordinator view."""
    fixture.build("morning")
    cid = chat(pool, db, "driver:DRV006", "SHP1006", [("गाड़ी पंक्चर हो गई, 12 बजे के बाद कोई स्लॉट है?", [
        {"call": "set_constraints", "args": {"earliest_local": "12"}},
        {"call": "get_options", "args": {"limit": 3}},
        {"text": "हाँ, D4 पर ११:१० बजे जगह है।"},            # 11:10 in Devanagari digits — never returned by a tool
        {"text": "माफ़ कीजिए, D4 ११:१० पर।"}])])             # rewrite invents it again -> fixed text
    last = q(db, "SELECT mode, guard FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'", cid)[0]
    assert last["guard"].startswith("TIMES_NOT_FROM_TOOLS:['11:10']") and last["mode"] == "TEMPLATE"
    assert q(db, "SELECT state->>'script' s FROM ops.conversations WHERE conversation_id = %s", cid)[0]["s"] == "Devanagari"


def test_coordinator_sees_driver_chats_live(pool, db, server):
    fixture.build("morning")
    cid = chat(pool, db, "driver:DRV013", "SHP1013", scenarios.SHP1013["turns"])
    coord = client("coord:FAC-JAI-01")
    lst = coord.get("/api/coordinator/facilities/FAC-JAI-01/conversations").json()["conversations"]
    row = next(r for r in lst if r["conversation_id"] == cid)
    assert row["driver_name"] == "Kailash Gurjar" and row["shipment_id"] == "SHP1013" and row["eta"]["local"] == "11:00"
    v = coord.get(f"/api/coordinator/conversations/{cid}").json()
    assert [t["role"] for t in v["turns"]] == ["DRIVER", "ASSISTANT", "DRIVER", "ASSISTANT"] and v["turns"][1]["tools"]
    assert client("coord:FAC-GGN-01").get(f"/api/coordinator/conversations/{cid}").status_code == 403
    assert client("driver:DRV006").get("/api/coordinator/facilities/FAC-JAI-01/conversations").status_code == 403


def test_tapping_a_trip_binds_the_same_chat(pool, db, server):
    """Two trips: the driver describes the delay first, then taps a trip button; the same chat is bound (context kept)."""
    fixture.build("morning")
    drv = client("driver:DRV004")
    conv = drv.post("/api/chat/conversations", json={}).json()
    assert conv["shipment_id"] is None
    v = drv.post(f"/api/chat/conversations/{conv['conversation_id']}/actions", json={"action": "choose_trip", "shipment_id": "SHP1020"},
                 headers={"Idempotency-Key": uuid.uuid4().hex}).json()
    assert v["conversation_id"] == conv["conversation_id"] and v["shipment_id"] == "SHP1020"
    bad = drv.post(f"/api/chat/conversations/{conv['conversation_id']}/actions", json={"action": "choose_trip", "shipment_id": "SHP1006"},
                   headers={"Idempotency-Key": uuid.uuid4().hex}).json()
    assert bad["shipment_id"] == "SHP1020"                                   # someone else's trip never binds


def test_second_chat_for_a_trip_continues_the_existing_one(pool, db, server):
    """Found on the hosted driver page: the trip already had an active chat, a new unbound chat was bound to the same trip
    and the database refused it (500). Now the new messages move into the existing chat and the driver carries on there."""
    fixture.build("morning")
    drv = client("driver:DRV006")
    first = drv.post("/api/chat/conversations", json={"shipment_id": "SHP1006"}).json()["conversation_id"]
    db.execute("""INSERT INTO ops.conversations (conversation_id, principal_id, driver_id, shipment_id, status, state, created_scenario)
                  VALUES ('CONV-second', 'driver:DRV006', 'DRV006', NULL, 'ACTIVE', '{}', now())""")
    r = drv.post("/api/chat/conversations/CONV-second/actions", json={"action": "choose_trip", "shipment_id": "SHP1006"},
                 headers={"Idempotency-Key": uuid.uuid4().hex})
    assert r.status_code == 200, r.text
    assert r.json()["conversation_id"] == first and r.json()["shipment_id"] == "SHP1006"
    assert q(db, "SELECT status FROM ops.conversations WHERE conversation_id = 'CONV-second'")[0]["status"] == "CLOSED"
    assert any(t["text"].startswith("[This is about trip") for t in r.json()["turns"])          # the tap moved with it
    # reopening the app (no trip named, two trips) resumes the latest chat instead of starting another
    assert drv.post("/api/chat/conversations", json={}).json()["conversation_id"] == first


def test_two_questions_are_sent_back_once(pool, db, server):
    """Found in live runs: replies asking two questions at once. The draft goes back once; the single-question rewrite is kept."""
    fixture.build("morning")
    cid = chat(pool, db, "driver:DRV013", "SHP1013", [("I am late by one hour.", [
        {"call": "get_trip_context"},
        {"text": "Is it fixed? And is one hour the total delay?"},
        {"text": "What time do you now expect to reach the gate?"}])])
    t = q(db, "SELECT text_raw, guard FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'", cid)[0]
    assert t["guard"] == "MULTIPLE_QUESTIONS|REWRITTEN" and t["text_raw"].count("?") == 1


def test_late_by_n_asks_only_when_there_are_two_bases(pool, db, server):
    fixture.build("morning")
    script = lambda: [{"call": "get_trip_context"}, {"call": "record_eta", "args": {"kind": "DELAY_MINUTES", "minutes": 45,  # noqa: E731
                      "minutes_meaning": "UNKNOWN", "cause": "UNKNOWN", "hedged": False}}, {"text": "Noted."}]
    one_basis = chat(pool, db, "driver:DRV004", "SHP1020", [("I will be late by 45 minutes.", script())])       # plan = booking 18:00
    res = q(db, "SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'", one_basis)[0]["tool_trace"][1]["result"]
    assert res["recorded"] is True and res["expected_arrival_local"] == "18:45"
    two_bases = chat(pool, db, "driver:DRV013", "SHP1013", [("I am late by 45 minutes.", script())])           # plan 10:00, pending 11:00
    res = q(db, "SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'", two_bases)[0]["tool_trace"][1]["result"]
    assert res["recorded"] is False and res["needs_clarification"] == "DELAY_BASIS"


def test_a_truck_that_reported_a_delay_is_not_flagged_as_no_show(pool, db, server):
    """Found on the hosted board: SHP1006 (ETA 11:20 declared) was flagged 'no show suspected' for its 10:00 slot."""
    fixture.build("morning")
    client("admin").post("/api/demo/clock/advance", json={"minutes": 60})            # 10:36: past 10:00 + 30 min grace
    assert q(db, "SELECT no_show_suspected_at FROM ops.appointments WHERE appointment_id = 'APT1006'")[0]["no_show_suspected_at"] is None
    assert not q(db, "SELECT 1 FROM ops.cases WHERE shipment_id = 'SHP1006' AND trigger = 'NO_SHOW_SUSPECTED'")


def test_driver_sees_only_their_own_allow_listed_data(server, db):
    """Audit 2026-11-29: the driver's chat view exposed the coordinator's next action, the escalation contact chain
    (contact ids, failed deliveries), owner principals, guard verdicts, correlation and quote ids."""
    import json as _json
    fixture.build("evening")
    drv = client("driver:DRV015")
    cid = drv.post("/api/chat/conversations", json={}).json()["conversation_id"]
    drv.post(f"/api/chat/conversations/{cid}/actions", json={"action": "show_options"}, headers={"Idempotency-Key": uuid.uuid4().hex})
    client("coord:FAC-JAI-01").get("/api/coordinator/ops-status")           # route the escalation (contact chain recorded)
    blobs = [drv.get(f"/api/chat/conversations/{cid}").text, drv.get("/api/driver/trips/SHP1015/status").text,
             drv.post("/api/chat/conversations", json={}).text]
    for b in blobs:
        for leak in ("next_action", "notification_status", "owner_principal", "CON00", "coord:", "correlation_id", "\"guard\"",
                     "quote_id", "\"provider\"", "last_blocked", "at_risk_reason", "SHIFT_MANAGER"):
            assert leak not in b, (leak, b[:300])
    st = _json.loads(blobs[1])
    assert st["appointment"]["at_risk"] is True                               # a flag, not the internal reason
    case = _json.loads(blobs[0])["case"]
    assert set(case) == {"case_id", "status", "due_local"}
    # the coordinator still sees everything
    full = client("coord:FAC-JAI-01").get(f"/api/coordinator/conversations/{cid}").json()
    assert full["case"]["notification_status"] and full["case"]["next_action"]


def test_chat_changes_reach_the_coordinator_and_scheduler(pool, db, server):
    """What a driver says in chat must change what coordinators and the scheduler see: the declared ETA flags the booking
    at risk on the board and shows in Manage; the driver's time limits reach the facility scheduler's request."""
    fixture.build("morning")
    db.execute("UPDATE ops.appointments SET at_risk_reason = NULL WHERE appointment_id = 'APT1012A'")   # start from a clean board
    cid = chat(pool, db, "driver:DRV012", "SHP1012", [("reaching the gate at 11:10, need unloading after 1 pm, must leave by 15:30", [
        {"call": "record_eta", "args": {"kind": "ARRIVAL_TIME", "arrival_local": "11:10", "cause": "BREAKDOWN_FIXED", "hedged": False}},
        {"call": "set_constraints", "args": {"earliest_local": "13:00", "latest_local": "15:30", "latest_meaning": "GATE_OUT"}},
        {"text": "Noted: 11:10 at the gate, after 13:00, out by 15:30."}])])
    coord = client("coord:FAC-JAI-01")
    board = coord.get("/api/coordinator/facilities/FAC-JAI-01/board").json()
    item = next(i for i in board["needs_decision"] if i.get("shipment_id") == "SHP1012")
    assert "declared ETA 11:10 misses the 10:00 start" in item["at_risk_reason"]
    row = next(s for s in coord.get("/api/admin/facilities/FAC-JAI-01/shipments").json()["shipments"] if s["shipment_id"] == "SHP1012")
    assert row["latest_eta_ts_local"].endswith("11:10") and row["latest_eta_source"] == "DRIVER_DECLARED"
    assert row["req_earliest_local"].endswith("13:00") and row["req_latest_local"].endswith("15:30")
    plan = coord.get("/api/coordinator/facilities/FAC-JAI-01/plan").json()
    job = next(j for j in plan["priority_ageing"]["jobs"] if j["shipment_id"] == "SHP1012")
    assert job["outcome"] != "PROPOSED" or job["local"] >= "13:00"                  # scheduler honours "after 1 pm"
    conv = coord.get(f"/api/coordinator/conversations/{cid}").json()
    assert conv["state"]["eta"]["local"] == "11:10" and conv["state"]["constraints"]["latest_meaning"] == "GATE_OUT"


def test_tool_call_written_as_text_never_reaches_the_driver(pool, db, server):
    """Found on the hosted site (free model): after 'Show options' the reply was a tool call written out as JSON.
    The draft goes back once; a plain rewrite is kept, and if it is still JSON the driver gets honest fixed text."""
    fixture.build("morning")
    leaked = '{"tool": "record_eta", "arguments": {"trip_id": "SHP1006", "local": "13:00"}}'
    ctx = Ctx(q(db, "SELECT * FROM ops.principals WHERE principal_id = 'driver:DRV006'")[0], "tooltext")
    with pool.connection() as conn:
        cid = conversation.start(conn, ctx, "SHP1006")["conversation_id"]
    conversation.structured_action(pool, ctx, cid, "show_options", None, uuid.uuid4().hex,
                                   ScriptedAdapter([{"text": leaked}, {"text": "Here are the windows that are free now. Which one suits you?"}]))
    t = q(db, "SELECT text_raw, guard FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT' ORDER BY turn_id DESC", cid)[0]
    assert t["guard"] == "TOOL_TEXT|REWRITTEN" and "{" not in t["text_raw"]

    conversation.structured_action(pool, ctx, cid, "show_options", None, uuid.uuid4().hex,
                                   ScriptedAdapter([{"text": leaked}, {"text": "```json\n" + leaked + "\n```"}]))
    t = q(db, "SELECT text_raw, guard FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT' ORDER BY turn_id DESC", cid)[0]
    assert "TOOL_TEXT" in (t["guard"] or "") and "{" not in t["text_raw"] and "record_eta" not in t["text_raw"]


def test_gurugram_request_card_reaches_the_driver_with_its_details(db, server):
    """Found in review: the allow-list knew an 'awaiting' card while the service emits 'awaiting_warehouse', so a
    driver at the third-party site saw an empty card. The card must carry dock, window and the answer deadline."""
    fixture.build("morning")
    drv = client("driver:DRV006")
    cid = drv.post("/api/chat/conversations", json={"shipment_id": "SHP1021"}).json()["conversation_id"]
    k = lambda: {"Idempotency-Key": uuid.uuid4().hex}  # noqa: E731
    drv.post(f"/api/chat/conversations/{cid}/actions", json={"action": "show_options"}, headers=k())
    v = drv.post(f"/api/chat/conversations/{cid}/actions", json={"action": "choose", "option_number": 1}, headers=k()).json()
    card = next(c for t in reversed(v["turns"]) for c in t["cards"] if c["type"] in ("awaiting_warehouse", "held", "refused", "confirmed"))
    assert card["type"] == "awaiting_warehouse", card
    assert card["dock"] and card["local"] and card["expires_local"]

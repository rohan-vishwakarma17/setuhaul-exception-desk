"""Multi-turn conversation behaviour with the deterministic REPLAY adapter (real tools, real database),
plus degraded mode, the reply guard, PII masking and access isolation."""
import uuid

import pytest
from psycopg_pool import ConnectionPool

from app import conversation, fixture
from app.booking import Ctx
from app.llm import GeminiAdapter, ScriptedAdapter
from app.pii import Masker
from app.settings import settings
from tests import scenarios
from tests.conftest import assert_invariants, client, q


@pytest.fixture(scope="module")
def pool():
    with ConnectionPool(settings.database_url, min_size=1, max_size=4) as p:
        yield p


def principal(db, pid):
    return q(db, "SELECT * FROM ops.principals WHERE principal_id = %s", pid)[0]


def run(pool, db, sc, clear_fixture=True):
    if clear_fixture:
        fixture.build(sc["fixture"])
    ctx = Ctx(principal(db, sc["principal"]), f"test-{uuid.uuid4().hex[:6]}")
    with pool.connection() as conn:
        conv = conversation.start(conn, ctx, sc["shipment"])
    views = []
    for text, script in sc["turns"]:
        adapter = ScriptedAdapter(script, sc["principal"])
        views.append(conversation.handle_message(pool, ctx, conv["conversation_id"], text, uuid.uuid4().hex, adapter))
        assert adapter.i == len(script), f"script not fully consumed at '{text}'"
    return ctx, conv["conversation_id"], views


def last_assistant(view):
    """The full stored turn (guard, model, cards) from the database — the driver's own view is an allow-list without them."""
    import psycopg
    with psycopg.connect(settings.admin_database_url) as c:
        tid = [t for t in view["turns"] if t["role"] == "ASSISTANT"][-1]["turn_id"]      # the turn as of this view
        cur = c.execute("""SELECT role, text_raw AS text, mode, provider, model, cards, guard FROM ops.chat_turns
                           WHERE turn_id = %s""", (tid,))
        return dict(zip([d.name for d in cur.description], cur.fetchone()))


def state_of(view):
    import psycopg
    with psycopg.connect(settings.admin_database_url) as c:
        return c.execute("SELECT state FROM ops.conversations WHERE conversation_id = %s", (view["conversation_id"],)).fetchone()[0]


def test_shp1006_clarify_compare_constrain_change(pool, db):
    ctx, cid, v = run(pool, db, scenarios.SHP1006)
    t1 = last_assistant(v[0])
    assert t1["mode"] == "REPLAY" and "total delay" in t1["text"]
    assert any((x.get("result") or {}).get("needs_clarification") == "REPAIR_VS_ARRIVAL"
               for x in q(db, "SELECT tool_trace FROM ops.chat_turns WHERE turn_id = %s",
                          [t for t in v[0]["turns"] if t["role"] == "ASSISTANT"][-1]["turn_id"])[0]["tool_trace"])
    traces = [t["tool_trace"] for t in q(db, "SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT' ORDER BY turn_id", cid)]
    assert traces[0][1]["result"]["recorded"] is False and traces[0][1]["result"]["needs_clarification"] == "REPAIR_VS_ARRIVAL"
    assert q(db, "SELECT count(*) n FROM ops.eta_events WHERE shipment_id = 'SHP1006' AND provenance = 'RUNTIME'")[0]["n"] == 1  # only turn 2 recorded
    t2 = last_assistant(v[1])
    opts = next(c for c in t2["cards"] if c["type"] == "options")["options"]
    assert [(o["dock"], o["local"]) for o in opts] == [("D1", "19:00–19:45"), ("D2", "19:00–19:45"), ("D3", "19:00–19:45")]
    assert v[1]["state"]["eta"]["local"] == "11:30" and v[1]["state"]["eta"]["confidence"] == "MEDIUM"
    t3 = last_assistant(v[2])
    # regression (guard false positive found in replay export): earlier facts like "old 10:00 booking" are allowed
    assert t3["mode"] == "REPLAY" and t3["guard"] is None and "10:00" in t3["text"]
    assert last_assistant(v[4])["guard"] is None and "19:00" in last_assistant(v[4])["text"]
    conf = next(c for c in t3["cards"] if c["type"] == "confirmed")
    assert (conf["dock"], conf["local"], conf["replaced"]) == ("D2", "19:00–19:45", "APT1006")
    # the new finish limit forced a re-quote before booking (constraints differ from the shown list)
    trace = q(db, "SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT' ORDER BY turn_id", cid)[2]["tool_trace"]
    assert trace[0]["result"]["latest_meaning"] == "GATE_OUT"
    assert [t["tool"] for t in trace] == ["set_constraints", "select_option"]
    t5 = last_assistant(v[4])
    conf2 = next(c for c in t5["cards"] if c["type"] == "confirmed")
    assert (conf2["dock"], conf2["local"]) == ("D1", "14:00–14:45") and conf2["replaced"] == conf["appointment_id"]
    cur = q(db, """SELECT appointment_id FROM ops.appointments WHERE shipment_id = 'SHP1006' AND is_current
                   AND status IN ('CONFIRMED','PENDING_CONFIRMATION')""")
    assert [c["appointment_id"] for c in cur] == [conf2["appointment_id"]]
    assert_invariants(db)


def test_new_finish_limit_that_excludes_choice_is_refused(pool, db):
    sc = {**scenarios.SHP1006, "turns": scenarios.SHP1006["turns"][:2] + [
        ("the second one, but I must leave by 7.30", [
            {"call": "set_constraints", "args": {"latest_local": "19:30", "latest_meaning": "GATE_OUT"}},
            {"call": "select_option", "args": {"option_number": 2}},
            {"text": "Option 2 no longer fits leaving by 19:30. I'll look for earlier windows."}])]}
    ctx, cid, v = run(pool, db, sc)
    trace = q(db, "SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT' ORDER BY turn_id", cid)[-1]["tool_trace"]
    assert trace[1]["result"]["code"] == "NO_LONGER_FITS"
    assert q(db, "SELECT appointment_id FROM ops.appointments WHERE shipment_id = 'SHP1006' AND is_current")[0]["appointment_id"] == "APT1006"


def test_shp1015_escalates_with_owner_and_failed_night_contact(pool, db, server):
    ctx, cid, v = run(pool, db, scenarios.SHP1015)
    case = q(db, "SELECT * FROM ops.cases WHERE shipment_id = 'SHP1015'")[0]
    assert case["trigger"] == "NO_FEASIBLE_SLOT" and case["owner_principal"] == "coord:FAC-JAI-01" and case["status"] == "OPEN"
    assert any(b["dock"] == "D5" and "DOCK_OUTAGE" in b["reasons"] for b in case["context"]["blocked"])
    assert q(db, "SELECT status FROM ops.conversations WHERE conversation_id = %s", cid)[0]["status"] == "HANDED_OFF"
    assert q(db, "SELECT status FROM ops.appointments WHERE appointment_id = 'APT1015A'")[0]["status"] == "CONFIRMED"   # kept
    client("coord:FAC-JAI-01").get("/api/coordinator/ops-status")                       # on-wake tick delivers the escalation
    note = q(db, "SELECT notification_status FROM ops.cases WHERE case_id = %s", case["case_id"])[0]["notification_status"]
    assert "NIGHT_SHIFT_COORDINATOR: FAILED" in note and "SHIFT_MANAGER (CON003): DELIVERED" in note
    # second turn: handed-off chats can only read status
    assert [t["tool"] for t in q(db, """SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role='ASSISTANT'
                                         ORDER BY turn_id DESC LIMIT 1""", cid)[0]["tool_trace"]] == ["get_status"]


def test_thr010_ambiguous_trip_then_resolved(pool, db):
    ctx, cid, v = run(pool, db, scenarios.THR010)
    assert v[0]["shipment_id"] is None and "Which one" in last_assistant(v[0])["text"]
    assert v[1]["shipment_id"] == "SHP1020" and v[1]["state"]["eta"]["local"] == "18:45"


def test_thr011_ask_only_zero_booking_mutations(pool, db):
    fixture.build("morning")
    snap = lambda: q(db, """SELECT (SELECT count(*) FROM ops.appointments) a, (SELECT count(*) FROM ops.holds) h,
                            (SELECT count(*) FROM ops.claims WHERE state = 'ACTIVE') c, (SELECT md5(string_agg(appointment_id||status||is_current::text, ',' ORDER BY appointment_id)) FROM ops.appointments) s""")[0]
    before = snap()
    _, _, v = run(pool, db, scenarios.THR011, clear_fixture=False)
    assert snap() == before
    assert last_assistant(v[0])["guard"] is None


def test_reply_guard_replaces_invented_time(pool, db):
    ctx, cid, v = run(pool, db, scenarios.FABRICATED_TIME)
    t = last_assistant(v[0])
    assert t["guard"].startswith("TIMES_NOT_FROM_TOOLS") and "12:10" not in t["text"] and t["mode"] == "TEMPLATE"


def test_reply_guard_sends_invented_time_back_to_the_model(pool, db):
    """The model writes the reply: a draft with an invented time is returned once with the exact violation, and the
    corrected model text is what the driver sees (no fixed Python text)."""
    ctx, cid, v = run(pool, db, scenarios.FABRICATED_TIME_FIXED)
    t = last_assistant(v[0])
    assert t["mode"] == "REPLAY" and t["guard"] == "TIMES_NOT_FROM_TOOLS:['12:10']|REWRITTEN"
    assert "12:10" not in t["text"] and "D2 13:00" in t["text"]


def test_degraded_mode_preserves_case_and_buttons_work(pool, db, monkeypatch):
    fixture.build("morning")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    ctx = Ctx(principal(db, "driver:DRV006"), "degraded")
    with pool.connection() as conn:
        cid = conversation.start(conn, ctx, "SHP1006")["conversation_id"]
    v = conversation.handle_message(pool, ctx, cid, "running 90 min late, need a new slot", uuid.uuid4().hex, GeminiAdapter())  # no key set in tests
    t = last_assistant(v)
    assert t["mode"] == "DEGRADED" and "unavailable" in t["text"] and any(c["type"] == "degraded" for c in t["cards"])
    assert q(db, "SELECT count(*) n FROM ops.chat_turns WHERE conversation_id = %s AND role = 'DRIVER'", cid)[0]["n"] == 1
    v2 = conversation.structured_action(pool, ctx, cid, "show_options", None, uuid.uuid4().hex)
    assert next(c for c in last_assistant(v2)["cards"] if c["type"] == "options")["options"]
    v3 = conversation.structured_action(pool, ctx, cid, "choose", 1, uuid.uuid4().hex)
    assert any(c["type"] == "confirmed" for c in last_assistant(v3)["cards"])
    # quota exhaustion is the same honest path
    v4 = conversation.handle_message(pool, ctx, cid, "thanks", uuid.uuid4().hex, ScriptedAdapter([{"fail": "QUOTA"}]))
    assert last_assistant(v4)["mode"] == "DEGRADED"


def test_retry_of_same_message_does_not_rerun_tools(pool, db):
    fixture.build("morning")
    ctx = Ctx(principal(db, "driver:DRV006"), "retry")
    with pool.connection() as conn:
        cid = conversation.start(conn, ctx, "SHP1006")["conversation_id"]
    key = uuid.uuid4().hex
    script = scenarios.SHP1006["turns"][0][1]
    conversation.handle_message(pool, ctx, cid, scenarios.SHP1006["turns"][0][0], key, ScriptedAdapter(script))
    again = conversation.handle_message(pool, ctx, cid, scenarios.SHP1006["turns"][0][0], key, ScriptedAdapter([]))
    assert again["replayed"] is True
    assert q(db, "SELECT count(*) n FROM ops.chat_turns WHERE conversation_id = %s", cid)[0]["n"] == 2


def test_pii_never_reaches_the_model(pool, db):
    fixture.build("morning")
    ctx = Ctx(principal(db, "driver:DRV006"), "pii")
    with pool.connection() as conn:
        cid = conversation.start(conn, ctx, "SHP1006")["conversation_id"]
    seen = []

    class Spy(ScriptedAdapter):
        def generate(self, system, contents, tools):
            seen.append(system + str(contents))
            return super().generate(system, contents, tools)
    raw = "Manoj Sharma here, mera number 98290 12345, gaadi DL01GT4115 late by 1 hour"
    conversation.handle_message(pool, ctx, cid, raw, uuid.uuid4().hex, Spy([{"text": "Noted. Is the delay 60 minutes to arrival?"}]))
    blob = " ".join(seen)
    for secret in ("Manoj", "Sharma", "98290", "DL01GT4115"):
        assert secret not in blob
    stored = q(db, "SELECT text_raw, text_redacted FROM ops.chat_turns WHERE conversation_id = %s AND role = 'DRIVER'", cid)[0]
    assert stored["text_raw"] == raw and "[PHONE]" in stored["text_redacted"] and "[PLATE]" in stored["text_redacted"]


@pytest.mark.parametrize("text,leak", [
    ("Main Sandeep bol raha hoon, call +91-9000010004", ["Sandeep", "9000010004"]),
    ("my name is Ravi Kumar, licence RJ14DL1004, house no 12/B Jaipur 302001", ["Ravi", "RJ14DL1004", "302001", "12/B"]),
    ("HR55 RF 4110 aa raha hai 18:30 tak, email ravi.k@gmail.com", ["HR55 RF 4110", "ravi.k@gmail.com"]),
    ("Imran here, landline 0141-5001101", ["Imran", "5001101"]),
])
def test_regional_masking(db, text, leak):
    masked, _ = Masker.load(db).mask(text)
    assert not any(x in masked for x in leak), masked
    if "18:30" in text:
        assert "18:30" in masked


def test_conversation_isolation(server, db):
    fixture.build("morning")
    mine = client("driver:DRV006").post("/api/chat/conversations", json={"shipment_id": "SHP1006"}).json()
    other = client("driver:DRV001")
    assert other.get(f"/api/chat/conversations/{mine['conversation_id']}").status_code == 403
    assert other.post("/api/chat/conversations", json={"shipment_id": "SHP1006"}).status_code == 403
    r = other.post(f"/api/chat/conversations/{mine['conversation_id']}/messages", json={"text": "hi"}, headers={"Idempotency-Key": "x"})
    assert r.status_code == 403
    assert client("coord:FAC-GGN-01").get(f"/api/chat/conversations/{mine['conversation_id']}").status_code == 403
    assert client("coord:FAC-JAI-01").get(f"/api/chat/conversations/{mine['conversation_id']}").status_code == 200


INDIC_LEAKS = [
    ("मैं मनोज शर्मा बोल रहा हूँ, टायर पंचर, ९८२९० १२३४५ पर कॉल करो", ["मनोज", "शर्मा", "९८२९०", "98290"]),  # known name, Devanagari digits
    ("मेरा नाम रामलाल है, डेढ़ घंटा लेट", ["रामलाल"]),                                   # unknown name, Hindi cue
    ("ਗੁਰਪ੍ਰੀਤ ਸਿੰਘ ਦਾ ਟਰੱਕ ਲੇਟ ਹੈ", ["ਗੁਰਪ੍ਰੀਤ", "ਸਿੰਘ"]),                             # known name, Gurmukhi
    ("میرا نام عمران ہے، ایک گھنٹہ دیر", ["عمران"]),                                       # Urdu cue
    ("আমার নাম প্রদীপ, এক ঘণ্টা দেরি", ["প্রদীপ"]),                                        # Bengali cue
    ("मुकेश यादव जी, गाड़ी 11:30 तक पहुंचेगी", ["मुकेश", "यादव"]),                        # known name, no cue
    ("ನನ್ನ ಹೆಸರು ಸಂದೀಪ್, ಒಂದು ಗಂಟೆ ತಡ", ["ಸಂದೀಪ್"]),                                       # Kannada cue
]
INDIC_CLEAN = [
    "टायर फट गया, डेढ़ घंटा लेट, 1 बजे के बाद कुछ मिलेगा?",
    "भाई साहब गाड़ी जाम में फंसी है, शाम को पहुंचेंगे",
    "शाहपुरा के पास पंचर हुआ है, 2 बजे तक आ जाऊंगा",
    "ट्रक खराब हो गया, मैकेनिक आ रहा है",
    "ਟਰੱਕ ਜਾਮ ਵਿੱਚ ਫਸਿਆ ਹੈ, ਇੱਕ ਘੰਟਾ ਲੇਟ",
    "ગાડી ટ્રાફિકમાં છે, અડધો કલાક મોડું",
    "ট্রাক জ্যামে আটকে আছে, দুই ঘণ্টা দেরি হবে",
    "13:00 के बाद वाला स्लॉट चाहिए, 9 बजे तक निकलना है",
]


@pytest.mark.parametrize("text,leak", INDIC_LEAKS)
def test_indian_script_names_are_masked(db, text, leak):
    fixture.build("morning")
    masked, _ = Masker.load(db).mask(text)
    assert not any(x in masked for x in leak), masked
    assert "11:30" in masked if "11:30" in text else True


def test_ordinary_regional_messages_are_not_altered(db):
    fixture.build("morning")
    m = Masker.load(db)
    changed = [(t, m.mask(t)[0]) for t in INDIC_CLEAN if m.mask(t)[0] != t]
    assert not changed, changed

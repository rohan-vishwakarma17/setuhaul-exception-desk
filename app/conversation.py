"""Driver conversation: the LLM interprets and explains; typed tools and the booking service decide.

Per driver message:
  1. authorise (conversation belongs to the authenticated principal), size/turn limits, idempotency
  2. mask PII, build a short history + structured state, bind only the tools valid in this state
  3. let the model call tools (max 6 per turn); each tool validates arguments, permission and state and runs
     through the booking service (its own transaction)
  4. guard the reply: any clock time it states must come from this turn's tool output or the stored state;
     otherwise the reply is replaced by a template built from tool output
  5. persist driver turn, assistant turn (mode LIVE / REPLAY / DEGRADED), cards and the tool trace

If the model is unavailable the case is preserved: state is kept, the driver gets an honest DEGRADED reply
and structured buttons (options / choose / ask a coordinator) that call the same tools without the model.
"""
from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
import uuid
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from app import booking, cases
from app.booking import Ctx, DomainError, audit, clock_now, one, rows
from app.feasibility import IST, Constraints, hm
from app.llm import ModelUnavailable, default_adapter
from app.pii import Masker

MAX_INPUT_CHARS = 500
MAX_TURNS = 30
# A messaging-provider retry arrives with a new transport id (MSG015 ~ MSG001, 62 s apart, audit A15): the same text
# from the same driver within this wall-clock window is the same message. Short replies ("yes") are never folded.
RESEND_WINDOW_S = 120
RESEND_MIN_CHARS = 12
MAX_TOOL_CALLS_PER_TURN = 6
MAX_MODEL_CALLS_PER_CONVERSATION = int(os.environ.get("SETUHAUL_MAX_MODEL_CALLS_PER_CONVERSATION", "60"))
SAFETY = re.compile(r"\b(accident|injur|hurt|fire|bleed|ambulance|collapsed|police|chot|aag)\w*", re.I)

SYSTEM = """You are SetuHaul's dock-appointment assistant. You talk to one truck driver about their own trip.

Rules:
- Decide the NEXT BEST ACTION before calling any tool. If the driver is on time, already at the gate, or just
  informing you, acknowledge (after get_trip_context if needed) and stop: do not search options or change bookings
  unless the current booking is affected or the driver asks for a change. Call only the tools the answer needs.
- Facts about trips, docks, times and bookings come ONLY from tool results. Never invent a time, dock or status.
- Booking status words ("confirmed", "requested", "held") may only repeat what a tool returned.
- Ask at most ONE short question per reply (one question mark), and only when the missing fact changes the answer.
- Whenever the driver states an arrival time, a delay or a range, call record_eta in that same turn before replying —
  even if you also need to ask something. Never just acknowledge a stated time.
- Several trips: if the driver's words identify one (order or shipment number, facility, city), call choose_trip with
  it. Otherwise ask once which trip, and mention they can tap it above. Do not ask again if they already answered.
- Never state a fact the driver did not say and no tool returned (for example, do not say a repair is done).
  Do not repeat internal codes in capitals such as GROSS_WEIGHT; say what is needed in plain words.
- Never calculate durations, differences or "minutes late/early" yourself. Quote times and the "basis" text exactly as
  tools return them.
  Before asking, call get_trip_context: never ask for what the backend already knows.
- A repair time is not an arrival time. If a breakdown is not fixed, or "N minutes late" could be repair time,
  ask whether N minutes is the total delay to arrival.
- Driver times like "after 7" or "leave by 9" are local times; pass them as "HH:MM" or the bare number and let
  set_constraints resolve them. "Leave by / must go by" means GATE_OUT; "finish unloading by" means UNLOAD_END.
- Options are numbered as returned by get_options. "The second one" means option_number 2 of the latest list.
- Every slot carries a "day" (today / tomorrow / a date). Always say the day with the time.
- Only call select_option when the driver clearly chooses an option. If they add a new constraint in the same
  message, call set_constraints first, then select_option.
- If get_options returns no options, or the driver asks for a person, or mentions an accident/injury/emergency,
  call hand_off. Never promise an outcome on a coordinator's behalf.
- Never mention other drivers or their trucks. Keep replies under 70 words, plain and friendly.
- LANGUAGE: reply in the language and script the driver last wrote in (Hindi, Hinglish, Marathi, Punjabi, Tamil,
  Telugu, Bengali, Gujarati, Kannada, Urdu, English or any other). Understand mixed-language messages. Tool arguments
  stay in English (times as "HH:MM" or bare numbers). Write clock times with ASCII digits (e.g. 13:00) in every language.
  Hindi written in Latin letters (Hinglish, e.g. "mera tyre theek ho gaya") gets a Hinglish reply, not English.
- Plain text only: no Markdown (no **bold**, no headings). Short numbered lines are fine.
"""


def _tool(name, desc, props=None, required=None):
    d = {"name": name, "description": desc}
    if props:
        d["parameters"] = {"type": "OBJECT", "properties": props, "required": required or []}
    return d


S = lambda d, enum=None: {"type": "STRING", "description": d, **({"enum": enum} if enum else {})}  # noqa: E731
TOOLS = {
    "get_trip_context": _tool("get_trip_context", "Current trip, facility, appointment, ETA evidence and constraints already known."),
    "choose_trip": _tool("choose_trip", "Bind this chat to one of the driver's own eligible trips.",
                         {"shipment_id": S("the driver's trip: shipment_id or order_reference from get_trip_context.eligible_trips")}, ["shipment_id"]),
    "record_eta": _tool("record_eta", "Record the driver's new arrival estimate after validating what it means.", {
        "kind": S("what the driver gave", ["ARRIVAL_TIME", "DELAY_MINUTES", "RANGE"]),
        "arrival_local": S("HH:MM local (for ARRIVAL_TIME or RANGE start)"),
        "range_end_local": S("HH:MM local (RANGE only)"),
        "minutes": {"type": "INTEGER", "description": "delay in minutes (DELAY_MINUTES)"},
        "minutes_meaning": S("what the minutes mean", ["TOTAL_DELAY", "REPAIR_TIME", "UNKNOWN"]),
        "cause": S("cause", ["TRAFFIC", "BREAKDOWN_FIXED", "BREAKDOWN_NOT_FIXED", "LOADING", "WEATHER", "OTHER", "UNKNOWN"]),
        "hedged": {"type": "BOOLEAN", "description": "true if the driver said around/about/maybe/approx"},
    }, ["kind", "cause", "hedged"]),
    "set_constraints": _tool("set_constraints", "Set the driver's earliest acceptable start and/or latest limit.", {
        "earliest_local": S("not-before time: 'after 7', 'from 12', 'not before 19:00' -> '7', '12', '19:00'"),
        "latest_local": S("deadline: 'by 9', 'before 21:00', 'must leave by 9' -> '9', '21:00'. Never put an 'after X' time here"),
        "latest_meaning": S("meaning of the latest limit", ["GATE_OUT", "UNLOAD_END", "UNLOAD_START", "UNKNOWN"]),
    }),
    "get_options": _tool("get_options", "Feasible replacement windows for the current constraints (consumes no capacity). If the facility's "
                                       "5-minute plan chose a window for this truck and it is still feasible, it is listed first with facility_plan_pick=true.",
                         {"limit": {"type": "INTEGER", "description": "1-4, default 3"}}),
    "select_option": _tool("select_option", "Book the option the driver explicitly chose (revalidated server-side).",
                           {"option_number": {"type": "INTEGER", "description": "number from the latest get_options"}}, ["option_number"]),
    "get_status": _tool("get_status", "Current booking / request / case status for this trip."),
    "hand_off": _tool("hand_off", "Create a coordinator case with an owner and a due time.", {
        "trigger": S("why", ["NO_FEASIBLE_SLOT", "DRIVER_REQUESTED_HUMAN", "CONTRADICTORY_DATA", "AFTER_HOURS_EXCEPTION",
                             "SAFETY_OR_EMERGENCY", "PENALTY_OR_COMMERCIAL"]),
        "summary": S("one-line summary without personal data"),
    }, ["trigger", "summary"]),
}


def bound_tools(conv: dict) -> list[str]:
    if conv["status"] == "HANDED_OFF":
        return ["get_trip_context", "get_status"]
    if not conv["shipment_id"]:
        return ["get_trip_context", "choose_trip", "hand_off"]
    return ["get_trip_context", "record_eta", "set_constraints", "get_options", "select_option", "get_status", "hand_off"]


# ---------------------------------------------------------------------- time parsing (backend, not the model)
def resolve_local(value: str | None, clock: datetime, not_before: datetime | None = None) -> datetime | None:
    """'7' / '7pm' / '19:00' / '9:30' -> the next sensible local time on the scenario day."""
    if value in (None, ""):
        return None
    v = str(value).strip().lower().replace(".", ":")
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", v)
    if not m:
        raise DomainError("BAD_TIME", 422, f"cannot read time '{value}'")
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if h > 23 or mi > 59:
        raise DomainError("BAD_TIME", 422, f"cannot read time '{value}'")
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    local = clock.astimezone(IST)
    t = local.replace(hour=h, minute=mi, second=0, microsecond=0)
    floor = max(clock, not_before or clock) - timedelta(minutes=30)
    if ap is None and h < 12 and t < floor:
        t = t + timedelta(hours=12)              # "after 7" at 09:36 means 19:00
    return t


# ---------------------------------------------------------------------- conversation lifecycle
def start(conn, ctx: Ctx, shipment_id: str | None = None) -> dict:
    p = ctx.principal
    if p["role"] != "DRIVER":
        raise DomainError("FORBIDDEN", 403, "Driver access only")
    with conn.transaction():
        if shipment_id:
            booking.driver_shipment(conn, ctx, shipment_id, allow_closed=True)
        trips = [t for t in booking.list_trips(conn, ctx) if t["eligible"]]
        if not shipment_id and len(trips) == 1:
            shipment_id = trips[0]["shipment_id"]
        if shipment_id:
            existing = one(conn, """SELECT * FROM ops.conversations WHERE principal_id = %s AND shipment_id = %s
                                    AND status IN ('ACTIVE','HANDED_OFF') ORDER BY (status = 'HANDED_OFF') DESC, turn_count DESC, updated_at DESC LIMIT 1""",
                           p["principal_id"], shipment_id)
        else:   # several trips, none named: reopening the app resumes the driver's latest chat (found on the hosted driver page)
            existing = one(conn, """SELECT * FROM ops.conversations WHERE principal_id = %s AND status IN ('ACTIVE','HANDED_OFF')
                                    AND (shipment_id IS NULL OR shipment_id = ANY(%s)) ORDER BY updated_at DESC LIMIT 1""",
                           p["principal_id"], [t["shipment_id"] for t in trips])
        if existing:
            return view(conn, ctx, existing["conversation_id"])
        cid = f"CONV-{uuid.uuid4().hex[:10]}"
        now = clock_now(conn)
        conn.execute("""INSERT INTO ops.conversations (conversation_id, principal_id, driver_id, shipment_id, status, state, created_scenario)
                        VALUES (%s,%s,%s,%s,'ACTIVE',%s,%s)""",
                     (cid, p["principal_id"], p["driver_id"], shipment_id, Jsonb({"constraints": {}, "shown_options": []}), now))
    return view(conn, ctx, cid)


def _conv(conn, ctx: Ctx, cid: str, lock=False) -> dict:
    c = one(conn, "SELECT * FROM ops.conversations WHERE conversation_id = %s" + (" FOR UPDATE" if lock else ""), cid)
    p = ctx.principal
    if c and p["role"] == "DRIVER" and c["principal_id"] == p["principal_id"]:
        return c
    if c and p["role"] in ("COORDINATOR", "DEMO_ADMIN", "REVIEWER") and c["shipment_id"]:
        s = one(conn, "SELECT destination_facility_id FROM ops.shipments WHERE shipment_id = %s", c["shipment_id"])
        booking.facility_scope(ctx, s["destination_facility_id"], ("COORDINATOR", "DEMO_ADMIN"))
        return c
    raise DomainError("NOT_YOUR_CONVERSATION", 403, "Conversation not found for this account")


CARD_FIELDS = {"options": ("checked_at", "options"), "confirmed": ("dock", "local", "day", "replaced"),
               "case": ("case_id", "status", "due_local", "owner_text"), "refused": ("message", "next_option"),
               "held": ("dock", "local", "day", "expires_local", "needs"), "awaiting_warehouse": ("dock", "local", "day", "expires_local"),
               "degraded": ("actions",)}
OPTION_FIELDS = ("n", "dock", "local", "day", "committable", "needs", "plan")


def driver_trip_status(st: dict | None) -> dict | None:
    """What a driver may see about their own trip: no internal reasons, ids or contact data."""
    if not st:
        return st
    out = {k: st.get(k) for k in ("shipment_id", "trip_status", "clock", "message")}
    e = st.get("latest_eta")
    out["latest_eta"] = e and {"local": e["local"], "end_local": e.get("end_local"), "day": e.get("day")}
    a = st.get("appointment")
    out["appointment"] = a and {"status": a["status"], "dock": a["dock"], "local": a["local"], "day": a.get("day"),
                                "at_risk": bool(a.get("at_risk"))}
    pend = st.get("pending")
    out["pending"] = pend and {"state": pend["state"], "local": pend["local"]}
    return out


def _driver_safe(v: dict) -> dict:
    """Allow-list projection of a chat for its driver (audit 2026-11-29: the raw view exposed the coordinator's next action,
    the escalation contact chain, owner ids, guard verdicts, correlation ids and quote ids). Coordinators use staff_view."""
    def card(c):
        keep = {"type": c["type"], **{k: c.get(k) for k in CARD_FIELDS.get(c["type"], ()) if k in c}}
        if c["type"] == "options":
            keep["options"] = [{k: o.get(k) for k in OPTION_FIELDS} for o in c.get("options", [])]
        return keep
    st = v.get("state") or {}
    case = v.get("case")
    return {"conversation_id": v["conversation_id"], "status": v["status"], "shipment_id": v["shipment_id"],
            "state": {"eta": st.get("eta"), "confirmed": st.get("confirmed")},
            "turns": [{"turn_id": t["turn_id"], "role": t["role"], "text": t["text"], "mode": t["mode"], "at": t["at"],
                       "cards": [card(c) for c in (t["cards"] or [])]} for t in v["turns"]],
            "trip": driver_trip_status(v.get("trip")),
            "case": case and {"case_id": case["case_id"], "status": case["status"], "due_local": case["due_local"]},
            "model": {"live_available": v["model"]["live_available"]}}


def view(conn, ctx: Ctx, cid: str) -> dict:
    c = _conv(conn, ctx, cid)
    turns = rows(conn, """SELECT turn_id, role, text_raw AS text, mode, provider, model, cards, guard, correlation_id,
                          to_char(scenario_ts AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') AS at FROM ops.chat_turns
                          WHERE conversation_id = %s ORDER BY turn_id""", cid)
    trip = booking.status(conn, ctx, c["shipment_id"]) if c["shipment_id"] and ctx.principal["role"] == "DRIVER" else None
    case = one(conn, "SELECT * FROM ops.cases WHERE shipment_id = %s ORDER BY created_scenario DESC LIMIT 1", c["shipment_id"]) if c["shipment_id"] else None
    return {"conversation_id": cid, "status": c["status"], "shipment_id": c["shipment_id"], "state": c["state"], "turns": turns,
            "trip": trip, "case": case and cases.case_view(case),
            "model": {"live_available": (a := default_adapter()).available, "provider": a.provider, "model": a.model or None}} \
        if ctx.principal["role"] != "DRIVER" else _driver_safe(
        {"conversation_id": cid, "status": c["status"], "shipment_id": c["shipment_id"], "state": c["state"], "turns": turns,
         "trip": trip, "case": case and cases.case_view(case), "model": {"live_available": default_adapter().available}})


# ---------------------------------------------------------------------- coordinator views of driver chats
_FAC_OF = """COALESCE((SELECT destination_facility_id FROM ops.shipments s WHERE s.shipment_id = c.shipment_id),
                     (SELECT destination_facility_id FROM ops.shipments s WHERE s.driver_id = c.driver_id
                      AND s.current_status NOT IN ('CANCELLED','COMPLETED') ORDER BY original_eta_ts LIMIT 1))"""


def staff_list(conn, ctx: Ctx, facility_id: str) -> list[dict]:
    """Every driver chat touching this facility, newest activity first (coordinator 'Conversations' view)."""
    booking.facility_scope(ctx, facility_id, ("COORDINATOR", "DEMO_ADMIN"))
    out = rows(conn, f"""SELECT c.conversation_id, c.driver_id, d.display_name AS driver_name, c.shipment_id, s.order_reference, c.status,
                            c.turn_count, c.state, c.updated_at, lt.role AS last_role, lt.text_raw AS last_text, lt.mode AS last_mode,
                            to_char(lt.scenario_ts AT TIME ZONE 'Asia/Kolkata', 'DD Mon HH24:MI') AS last_at,
                            k.case_id, k.status AS case_status, k.trigger AS case_trigger,
                            a.status AS booking_status, dk.dock_code, to_char(lower(a.service) AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') AS booking_start
                         FROM ops.conversations c
                         JOIN ops.drivers d ON d.driver_id = c.driver_id
                         LEFT JOIN ops.shipments s ON s.shipment_id = c.shipment_id
                         LEFT JOIN LATERAL (SELECT role, text_raw, mode, scenario_ts FROM ops.chat_turns t WHERE t.conversation_id = c.conversation_id
                                            AND t.role IN ('DRIVER','ASSISTANT','OPERATIONS') ORDER BY turn_id DESC LIMIT 1) lt ON true
                         LEFT JOIN LATERAL (SELECT case_id, status, trigger FROM ops.cases x WHERE x.shipment_id = c.shipment_id
                                            ORDER BY created_scenario DESC LIMIT 1) k ON true
                         LEFT JOIN ops.appointments a ON a.shipment_id = c.shipment_id AND a.is_current
                              AND a.status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
                         LEFT JOIN ops.docks dk ON dk.dock_id = a.dock_id
                         WHERE {_FAC_OF} = %s AND c.status <> 'CLOSED' ORDER BY c.updated_at DESC LIMIT 200""", facility_id)
    for r in out:
        st = r.pop("state") or {}
        r.update(script=st.get("script", "Latin"), eta=st.get("eta"), constraints=st.get("constraints"),
                 pending_question=st.get("pending_clarification"), updated_at=r["updated_at"].isoformat())
    return out


def staff_view(conn, ctx: Ctx, cid: str) -> dict:
    """Full transcript (the coordinator sees the driver's own words) plus the structured state the backend extracted."""
    c = one(conn, f"SELECT c.*, {_FAC_OF} AS facility_id FROM ops.conversations c WHERE c.conversation_id = %s", cid)
    if not c:
        raise DomainError("UNKNOWN_CONVERSATION", 404, "No such conversation")
    booking.facility_scope(ctx, c["facility_id"], ("COORDINATOR", "DEMO_ADMIN"))
    turns = rows(conn, """SELECT turn_id, role, text_raw AS text, mode, model, guard, cards, tool_trace,
                          to_char(scenario_ts AT TIME ZONE 'Asia/Kolkata', 'DD Mon HH24:MI') AS at FROM ops.chat_turns
                          WHERE conversation_id = %s ORDER BY turn_id""", cid)
    for t in turns:
        t["tools"] = [{"tool": x["tool"], "args": x.get("args"), "error": (x.get("result") or {}).get("error"),
                       "by": x.get("by")} for x in (t.pop("tool_trace") or [])]
    case = one(conn, "SELECT * FROM ops.cases WHERE shipment_id = %s ORDER BY created_scenario DESC LIMIT 1", c["shipment_id"]) if c["shipment_id"] else None
    d = one(conn, "SELECT driver_id, display_name, phone FROM ops.drivers WHERE driver_id = %s", c["driver_id"])
    return {"conversation_id": cid, "status": c["status"], "facility_id": c["facility_id"], "shipment_id": c["shipment_id"],
            "driver": booking.redact_contact(ctx, d), "state": c["state"], "turns": turns, "case": case and cases.case_view(case),
            "model_calls": c["model_calls"], "tool_calls": c["tool_calls"]}


NEEDS_TEXT = {"GROSS_WEIGHT": "the truck's verified gross weight", "ETA_CONFIDENCE": "a firmer arrival time",
              "DRIVER_LATEST": "whether the latest time is for starting, finishing or leaving", "RELEASE": "the arrival time"}


def plain_needs(codes: list[str]) -> list[str]:
    """What the model is told is still needed: plain words, never rule codes it might repeat to a driver."""
    return [NEEDS_TEXT.get(c, c.replace("_", " ").lower()) for c in codes or []]


def facility_plan_pick(conn, sid: str) -> dict | None:
    """The optional scheduling tool (brief p10): the latest facility batch's priority+ageing proposal for this truck.
    It reads structured rows only and returns a proposal with reason codes; the caller re-checks it before showing it."""
    r = one(conn, """SELECT b.result, to_char(b.window_start AT TIME ZONE 'Asia/Kolkata','HH24:MI') AS w FROM ops.batch_runs b
                     JOIN ops.shipments s ON s.destination_facility_id = b.facility_id WHERE s.shipment_id = %s
                     ORDER BY b.batch_id DESC LIMIT 1""", sid)
    if not r:
        return None
    job = next((j for j in (r["result"].get("priority_ageing") or {}).get("jobs", [])
                if j.get("shipment_id") == sid and j.get("outcome") == "PROPOSED"), None)
    return job and {"dock": job["dock"], "window": job["local"], "reason_codes": job.get("reason_codes", []), "batch": r["w"]}


# ---------------------------------------------------------------------- tools
class Tools:
    def __init__(self, pool, ctx: Ctx, cid: str, turn_key: str):
        self.pool, self.ctx, self.cid, self.turn_key = pool, ctx, cid, turn_key
        self.times: set[str] = set()       # clock times present in tool output this turn (guard)
        self.cards: list[dict] = []
        self.no_options_seen = False
        self.trace: list[dict] = []        # every tool run this turn (for the model's explanation of button actions)

    def _note_times(self, obj) -> None:
        for t in re.findall(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", json.dumps(obj, default=str, ensure_ascii=False)):
            self.times.add(f"{int(t[0]):02d}:{t[1]}")

    def _state(self, conn, lock=True) -> tuple[dict, dict]:
        c = _conv(conn, self.ctx, self.cid, lock=lock)
        return c, dict(c["state"] or {})

    def _save(self, conn, state: dict, **cols) -> None:
        sets = ", ".join(f"{k} = %s" for k in cols)
        conn.execute(f"UPDATE ops.conversations SET state = %s{', ' + sets if sets else ''}, updated_at = now() WHERE conversation_id = %s",
                     (Jsonb(state), *cols.values(), self.cid))

    def run(self, name: str, args: dict) -> dict:
        try:
            out = getattr(self, "t_" + name)(**(args or {}))
        except DomainError as e:
            out = {"error": e.code, "message": e.message}
        except TypeError as e:
            out = {"error": "BAD_ARGUMENTS", "message": str(e)[:200]}
        self._note_times(out)
        self.trace.append({"tool": name, "args": args, "result": out})
        return out

    def t_get_trip_context(self) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            c, st = self._state(conn, lock=False)
            if not c["shipment_id"]:
                trips = booking.list_trips(conn, self.ctx)
                return {"trip_resolved": False, "eligible_trips": [
                    {"shipment_id": t["shipment_id"], "order_reference": t["order_reference"], "facility": t["facility_name"],
                     "status": t["current_status"], "already_in_yard": t["in_yard"]} for t in trips if t["eligible"]],
                    "closed_trips": [t["order_reference"] for t in trips if not t["eligible"]]}
            s = booking.driver_shipment(conn, self.ctx, c["shipment_id"], allow_closed=True)
            stt = booking.status(conn, self.ctx, c["shipment_id"])
            from app.feasibility import Snapshot
            snap = Snapshot(conn, s["destination_facility_id"], clock_now(conn))
            rel = snap.release(c["shipment_id"]) if s["current_status"] not in ("CANCELLED", "COMPLETED") else None
            fac = one(conn, "SELECT facility_name FROM ops.facilities WHERE facility_id = %s", s["destination_facility_id"])
            return {"trip_resolved": True, "order_reference": s["order_reference"], "facility": fac["facility_name"],
                    "trip_status": s["current_status"], "now_local": hm(clock_now(conn)),
                    "load": {"dock_type_needed": s["required_dock_type"], "refrigerated": s["temperature_control_required"],
                             "unload_minutes": s["expected_unload_min"]},
                    "appointment": stt.get("appointment"), "pending_request": stt.get("pending"),
                    "expected_arrival": rel and {"local": hm(rel.basis), "source": rel.source_kind, "confidence": rel.confidence,
                                                 "precision": rel.precision},
                    "known_constraints": st.get("constraints", {}), "open_case": st.get("case_id")}

    def t_choose_trip(self, shipment_id: str) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            c, st = self._state(conn)
            if c["shipment_id"]:
                return {"error": "ALREADY_BOUND", "shipment_id": c["shipment_id"]}
            # Resolve what the driver said ("SHP1020", "ORD-260804-020", "the 020 one") against the driver's OWN eligible
            # trips only. Found live (eval THR010): the model passed the order reference, got the deliberately vague
            # "not assigned to you" (same answer as someone else's trip) and told the driver their own trip wasn't theirs.
            own = [t for t in booking.list_trips(conn, self.ctx) if t["eligible"]]
            key = re.sub(r"[^a-z0-9]", "", str(shipment_id).lower())
            match = [t for t in own if key and key in (re.sub(r"[^a-z0-9]", "", t["shipment_id"].lower()),
                                                        re.sub(r"[^a-z0-9]", "", t["order_reference"].lower()))]
            if not match and key.isdigit():
                match = [t for t in own if t["shipment_id"].endswith(key) or t["order_reference"].endswith(key)]
            if len(match) != 1:
                return {"bound": False, "error": "NO_UNIQUE_MATCH" if match else "NOT_AMONG_YOUR_TRIPS",
                        "message": "Ask the driver which of their own trips they mean.",
                        "eligible_trips": [{"shipment_id": t["shipment_id"], "order_reference": t["order_reference"]} for t in own]}
            s = booking.driver_shipment(conn, self.ctx, match[0]["shipment_id"])        # own + open, else 403/409
            other = one(conn, """SELECT conversation_id FROM ops.conversations WHERE principal_id = %s AND shipment_id = %s
                                 AND status IN ('ACTIVE','HANDED_OFF') AND conversation_id <> %s FOR UPDATE""",
                        self.ctx.principal["principal_id"], s["shipment_id"], self.cid)
            if other:
                # this trip already has a chat: move these messages into it and carry on there (one chat per trip;
                # found on the hosted driver page — binding a second chat violated ux_one_active_conversation)
                conn.execute("UPDATE ops.chat_turns SET conversation_id = %s WHERE conversation_id = %s", (other["conversation_id"], self.cid))
                conn.execute("UPDATE ops.conversations SET status = 'CLOSED', updated_at = now() WHERE conversation_id = %s", (self.cid,))
                conn.execute("UPDATE ops.conversations SET updated_at = now() WHERE conversation_id = %s", (other["conversation_id"],))
                self.cid = other["conversation_id"]
                return {"bound": True, "shipment_id": s["shipment_id"], "order_reference": s["order_reference"], "continued_existing_chat": True}
            self._save(conn, st, shipment_id=s["shipment_id"])
            return {"bound": True, "shipment_id": s["shipment_id"], "order_reference": s["order_reference"]}

    def t_record_eta(self, kind: str, cause: str, hedged: bool, arrival_local: str | None = None, range_end_local: str | None = None,
                     minutes: int | None = None, minutes_meaning: str = "UNKNOWN") -> dict:
        with self.pool.connection() as conn:
            with conn.transaction():
                c, st = self._state(conn)
                now = clock_now(conn)
                sid = c["shipment_id"]
                s = booking.driver_shipment(conn, self.ctx, sid)
                if kind == "DELAY_MINUTES":
                    if minutes is None or not 0 < minutes <= 24 * 60:
                        return {"recorded": False, "error": "BAD_MINUTES"}
                    if cause == "BREAKDOWN_NOT_FIXED" and minutes_meaning != "TOTAL_DELAY" or minutes_meaning == "UNKNOWN" and cause.startswith("BREAKDOWN"):
                        st["pending_clarification"] = "REPAIR_VS_ARRIVAL"
                        self._save(conn, st)
                        return {"recorded": False, "needs_clarification": "REPAIR_VS_ARRIVAL",
                                "ask": "Is the vehicle fixed, and is that the total delay to reaching the facility (not just repair time)?"}
                    if minutes_meaning == "REPAIR_TIME":
                        return {"recorded": False, "needs_clarification": "ARRIVAL_TIME",
                                "ask": "A repair time is not an arrival time. When do you expect to reach the facility?"}
                    cur = one(conn, """SELECT lower(service) AS st, status FROM ops.appointments WHERE shipment_id = %s AND is_current
                                       AND status IN ('PENDING_CONFIRMATION','CONFIRMED')""", sid)
                    two_bases = bool(cur) and (cur["status"] == "PENDING_CONFIRMATION"
                                               or abs((cur["st"] - s["original_eta_ts"]).total_seconds()) > 30 * 60)
                    if minutes_meaning == "UNKNOWN" and not two_bases:
                        # one possible basis (plan = booking): "late by N" can only mean N after it — asking would add a turn
                        # that changes nothing (decision 1). Found in the live eval (THR010 asked needlessly).
                        minutes_meaning = "TOTAL_DELAY"
                    if minutes_meaning == "UNKNOWN":
                        # "late by one hour" (MSG005) with two possible bases (plan 10:00 vs pending 11:00): late against
                        # what, and is it final? Never guess a basis (decision 3).
                        st["pending_clarification"] = "DELAY_BASIS"
                        self._save(conn, st)
                        return {"recorded": False, "needs_clarification": "DELAY_BASIS",
                                "ask": "What time do you now expect to reach the gate, and could the delay still grow?"}
                    appt = one(conn, """SELECT lower(service) AS st FROM ops.appointments WHERE shipment_id = %s AND is_current
                                        AND status IN ('PENDING_CONFIRMATION','CONFIRMED')""", sid)
                    basis = appt["st"] if appt else s["original_eta_ts"]
                    eta, end, precision = basis + timedelta(minutes=minutes), None, "POINT"
                    basis_text = f"{minutes} min after the {'booked start' if appt else 'planned arrival'} {hm(basis)}"
                elif kind == "ARRIVAL_TIME":
                    eta, end, precision = resolve_local(arrival_local, now), None, "POINT"
                    basis_text = "time stated by driver"
                elif kind == "RANGE":
                    eta = resolve_local(arrival_local, now)
                    end = resolve_local(range_end_local, now, eta)
                    precision, basis_text = "RANGE", "range stated by driver"
                else:
                    return {"recorded": False, "error": "BAD_KIND"}
                if eta is None or eta < now - timedelta(minutes=30):
                    return {"recorded": False, "error": "ETA_IN_PAST", "now_local": hm(now)}
                confidence = "MEDIUM" if hedged or precision == "RANGE" or kind == "DELAY_MINUTES" else "HIGH"
            rec = booking.record_eta(conn, self.ctx, sid, eta, end, confidence, precision, f"{basis_text}; cause {cause}")
            with conn.transaction():
                c, st = self._state(conn)
                st["pending_clarification"] = None
                st["eta"] = {"local": hm(eta), "end_local": hm(end) if end else None, "confidence": confidence, "precision": precision}
                appt = one(conn, """SELECT appointment_id, upper(service) AS en, lower(service) AS st FROM ops.appointments WHERE shipment_id = %s
                                    AND is_current AND status IN ('PENDING_CONFIRMATION','CONFIRMED')""", sid)
                affected = bool(appt and (end or eta) + timedelta(minutes=15) > appt["st"])
                if (affected or not appt) and not one(conn, """SELECT 1 AS x FROM ops.requests WHERE shipment_id = %s
                                                               AND state IN ('OPEN','ESCALATED')""", sid):
                    # one open request per truck: a further message updates the same request (its queue position is kept)
                    conn.execute("""INSERT INTO ops.requests VALUES (%s,%s,%s,%s,NULL,NULL,'UNKNOWN','DELAY','OPEN',%s,'RUNTIME')
                                    ON CONFLICT (request_id) DO NOTHING""",
                                 (f"REQ-{self.cid}", sid, s["destination_facility_id"], clock_now(conn), f"conversation:{self.cid}"))
                self._save(conn, st)
            return {"recorded": True, "expected_arrival_local": hm(eta), "range_end_local": hm(end) if end else None,
                    "confidence": confidence, "basis": basis_text,
                    "current_appointment_affected": affected,
                    "current_appointment_local": appt and f"{hm(appt['st'])}–{hm(appt['en'])}", "eta_event_id": rec["eta_event_id"]}

    def t_set_constraints(self, earliest_local: str | None = None, latest_local: str | None = None, latest_meaning: str | None = None) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            c, st = self._state(conn)
            now = clock_now(conn)
            cons = dict(st.get("constraints") or {})
            if earliest_local:
                cons["earliest_start"] = resolve_local(earliest_local, now).isoformat()
            if latest_local:
                floor = datetime.fromisoformat(cons["earliest_start"]) if cons.get("earliest_start") else None
                cons["latest_finish"] = resolve_local(latest_local, now, floor).isoformat()
                cons["latest_meaning"] = latest_meaning or "UNKNOWN"
            elif latest_meaning and cons.get("latest_finish"):
                cons["latest_meaning"] = latest_meaning
            st["constraints"] = cons
            self._save(conn, st)
            if c["shipment_id"]:
                # the facility scheduler plans from requests: the driver's limits must reach it, not stay in the chat
                s = one(conn, "SELECT destination_facility_id AS f FROM ops.shipments WHERE shipment_id = %s", c["shipment_id"])
                vals = (cons.get("earliest_start"), cons.get("latest_finish"), cons.get("latest_meaning") or "UNKNOWN")
                upd = conn.execute("""UPDATE ops.requests SET earliest_start = %s, latest_finish = %s, latest_meaning = %s
                                      WHERE shipment_id = %s AND state IN ('OPEN','ESCALATED')""", (*vals, c["shipment_id"])).rowcount
                if not upd:
                    conn.execute("""INSERT INTO ops.requests VALUES (%s,%s,%s,%s,%s,%s,%s,'DELAY','OPEN',%s,'RUNTIME')
                                    ON CONFLICT (request_id) DO UPDATE SET earliest_start = EXCLUDED.earliest_start,
                                    latest_finish = EXCLUDED.latest_finish, latest_meaning = EXCLUDED.latest_meaning, state = 'OPEN'""",
                                 (f"REQ-{self.cid}", c["shipment_id"], s["f"], now, *vals, f"conversation:{self.cid}"))
                from app.worker import enqueue_batch
                enqueue_batch(conn, s["f"], now, f"CONSTRAINTS:{c['shipment_id']}")
            return {"earliest_local": hm(datetime.fromisoformat(cons["earliest_start"])) if cons.get("earliest_start") else None,
                    "latest_local": hm(datetime.fromisoformat(cons["latest_finish"])) if cons.get("latest_finish") else None,
                    "latest_meaning": cons.get("latest_meaning")}

    def t_get_options(self, limit: int = 3) -> dict:
        limit = max(1, min(int(limit or 3), 4))
        with self.pool.connection() as conn:
            c, st = self._state(conn, lock=False)
            conn.rollback()
            cons = Constraints.from_json(st.get("constraints"))
            res = booking.get_options(conn, self.ctx, c["shipment_id"], cons, limit)
            plan = facility_plan_pick(conn, c["shipment_id"])
            opts = res["options"]
            if plan:     # the facility scheduler is consulted as a controlled tool: structured in, structured out
                pick = [o for o in opts if o["dock"] == plan["dock"] and o["local"] == plan["window"]]
                opts = pick + [o for o in opts if o not in pick]     # promoted only if it passed this fresh check
                plan["still_feasible"] = bool(pick)
            shown = [{"n": i, "quote_id": o["quote_id"], "dock": o["dock"], "local": o["local"], "day": o.get("day"), "start": o["start"],
                      "committable": o["committable"], "needs": o["needs"],
                      "plan": bool(plan and plan["still_feasible"] and o["dock"] == plan["dock"] and o["local"] == plan["window"])}
                     for i, o in enumerate(opts, start=1)]
            with conn.transaction():
                c, st = self._state(conn)
                st["shown_options"] = shown
                st["options_checked_at"] = hm(datetime.fromisoformat(res["checked_at"]))
                st["last_blocked"] = res["earlier_windows_blocked"] or st.get("last_blocked", [])
                if not shown:
                    st["last_blocked"] = _why_none(conn, c["shipment_id"], cons)
                self._save(conn, st)
        if not shown:
            self.no_options_seen = True
        self.cards = [c for c in self.cards if c["type"] != "options"] + [{"type": "options", "checked_at": hm(datetime.fromisoformat(res["checked_at"])),
                                                                            "options": [{k: o.get(k) for k in ("n", "dock", "local", "day", "committable", "needs", "plan")} for o in shown]}]
        return {"checked_at_local": hm(datetime.fromisoformat(res["checked_at"])), "label": "available when checked; not reserved",
                "options": [{"option_number": o["n"], "dock": o["dock"], "day": o.get("day"), "window": o["local"], "can_confirm_now": o["committable"],
                             "still_needed": plain_needs(o["needs"]), "facility_plan_pick": o["plan"]} for o in shown],
                "facility_plan": plan and {"proposed": f"{plan['dock']} {plan['window']}", "why": plan["reason_codes"],
                                           "still_feasible": plan["still_feasible"], "batch": plan["batch"]},
                "no_options": not shown, "constraints": cons.to_json(),
                "blocked_earlier": [{"dock": b["dock"], "at": b["local"], "why": b["reasons"]} for b in res["earlier_windows_blocked"][:4]],
                "ready_from_local": hm(datetime.fromisoformat(res["release"]["ready_at"])) if res["release"]["ready_at"] else None}

    def t_select_option(self, option_number: int) -> dict:
        with self.pool.connection() as conn:
            c, st = self._state(conn, lock=False)
            conn.rollback()
        shown = {o["n"]: o for o in st.get("shown_options", [])}
        opt = shown.get(int(option_number))
        if not opt:
            return {"error": "NO_SUCH_OPTION", "message": "That number is not in the latest list; get options again."}
        quote_id = opt["quote_id"]
        with self.pool.connection() as conn:
            q = one(conn, "SELECT constraints FROM ops.quotes WHERE quote_id = %s", quote_id)
        if (q["constraints"] or {}) != Constraints.from_json(st.get("constraints")).to_json():
            # a constraint changed after the list was shown: recompute before booking (never book on stale eligibility)
            fresh = self.t_get_options(limit=4)
            match = next((o for o in fresh["options"] if o["dock"] == opt["dock"] and o["window"] == opt["local"]), None)
            if not match:
                return {"booked": False, "code": "NO_LONGER_FITS",
                        "message": f"Option {option_number} ({opt['dock']} {opt['local']}) does not fit your new limits.",
                        "new_options": fresh["options"]}
            with self.pool.connection() as conn:
                st = _conv(conn, self.ctx, self.cid)["state"]
            quote_id = next(o["quote_id"] for o in st["shown_options"] if o["n"] == match["option_number"])
        r = booking.select_option(self.pool, self.ctx, quote_id, f"{self.turn_key}:{quote_id}", True)
        body = r["body"]
        if body.get("outcome") == "CONFIRMED":
            with self.pool.connection() as conn, conn.transaction():
                c, st = self._state(conn)
                st["shown_options"], st["confirmed"] = [], {"appointment_id": body["appointment_id"], "dock": body["dock"], "local": body["local"]}
                conn.execute("UPDATE ops.requests SET state = 'RESOLVED' WHERE shipment_id = %s AND state = 'OPEN'", (c["shipment_id"],))
                self._save(conn, st)
            self.cards.append({"type": "confirmed", "appointment_id": body["appointment_id"], "dock": body["dock"], "local": body["local"],
                               "day": body.get("day"),
                               "replaced": body.get("replaced_appointment_id")})
        elif body.get("outcome") in ("AWAITING_WAREHOUSE", "HELD"):
            self.cards.append({"type": body["outcome"].lower(), "dock": body.get("dock"), "local": body.get("local"),
                               "expires_local": hm(datetime.fromisoformat(body["expires_at"])) if body.get("expires_at") else None,
                               "needs": body.get("needs", [])})
        else:
            self.cards.append({"type": "refused", "message": body.get("message"), "next": body.get("next_option")})
        keep = ("outcome", "code", "message", "dock", "local", "appointment_id", "replaced_appointment_id", "expires_at", "needs", "next_option")
        out = {k: body[k] for k in keep if k in body}
        if out.get("needs"):
            out["needs"] = plain_needs(out["needs"])
        return out

    def t_get_status(self) -> dict:
        with self.pool.connection() as conn:
            c, _ = self._state(conn, lock=False)
            if not c["shipment_id"]:
                return {"trip_resolved": False}
            return booking.status(conn, self.ctx, c["shipment_id"])

    def t_hand_off(self, trigger: str, summary: str) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            c, st = self._state(conn)
            if not c["shipment_id"]:
                return {"error": "TRIP_NOT_RESOLVED"}
            masked, _ = Masker.load(conn).mask(summary[:300])
            blocked = st.get("last_blocked", [])
            needed = (st.get("eta") or {}).get("local")
            if not needed:
                from app.feasibility import Snapshot
                sh = one(conn, "SELECT destination_facility_id FROM ops.shipments WHERE shipment_id = %s", c["shipment_id"])
                rel = Snapshot(conn, sh["destination_facility_id"], clock_now(conn)).release(c["shipment_id"])
                needed = hm(rel.basis) if rel.basis else None
            case = cases.open_case(conn, self.ctx, c["shipment_id"], self.cid, trigger, masked,
                                   {"blocked": blocked, "constraints": st.get("constraints"), "eta": st.get("eta"),
                                    "options_shown": st.get("shown_options", [])}, needed_after_local=needed)
            st["case_id"] = case["case_id"]
            self._save(conn, st, status="HANDED_OFF")
        self.cards.append({"type": "case", **{k: case.get(k) for k in ("case_id", "owner_text", "due_local", "status")}})
        return {"case_id": case["case_id"], "owner": case.get("owner_text") or case["owner_role"], "reply_by_local": case["due_local"],
                "status": case["status"], "existing_booking_kept": True}


def _why_none(conn, sid: str, cons: Constraints) -> list[dict]:
    """When no window is feasible, record the blocking reasons per compatible dock for the coordinator."""
    from app.feasibility import Snapshot
    s = one(conn, "SELECT destination_facility_id FROM ops.shipments WHERE shipment_id = %s", sid)
    snap = Snapshot(conn, s["destination_facility_id"], clock_now(conn))
    _, bad = snap.candidates(sid, cons, limit=1, window_hours=14)
    out = []
    for v in bad:
        if "DOCK_TYPE" in v.failing() or "NOT_IN_PAST" in v.failing():
            continue
        out.append({"dock": v.dock_code, "local": hm(v.start), "reasons": v.failing(),
                    "detail": "; ".join(r.detail for r in v.rules if r.status == "FAIL")})
    if not out:
        out = [{"dock": "-", "local": "-", "reasons": ["NO_COMPATIBLE_DOCK_OR_WINDOW"], "detail": "no compatible published window after ready time"}]
    return out[:6]


# ---------------------------------------------------------------------- the turn
def _history(conn, cid: str, limit: int = 12) -> list[dict]:
    turns = rows(conn, """SELECT role, text_redacted FROM ops.chat_turns WHERE conversation_id = %s ORDER BY turn_id DESC LIMIT %s""", cid, limit)
    out = []
    for t in reversed(turns):
        role = "user" if t["role"] == "DRIVER" else "model"
        text = t["text_redacted"] if t["role"] in ("DRIVER", "ASSISTANT") else f"[{t['role'].lower()} message to driver] {t['text_redacted']}"
        if out and out[-1]["role"] == role:
            out[-1]["parts"].append({"text": text})
        else:
            out.append({"role": role, "parts": [{"text": text}]})
    if out and out[0]["role"] == "model":
        out.insert(0, {"role": "user", "parts": [{"text": "(conversation start)"}]})
    return out


def _template(tools: Tools, conv_state: dict, reason: str) -> str:
    cards = {c["type"]: c for c in tools.cards}
    if "confirmed" in cards:
        c = cards["confirmed"]
        return f"Confirmed: {c['dock']}, {c['local']} {c.get('day', '')}".rstrip() + "." + (f" Your earlier booking {c['replaced']} is released." if c.get("replaced") else "")
    if "case" in cards:
        c = cards["case"]
        return f"I couldn't find a safe slot, so I've passed this to {c['owner_text']} (case {c['case_id']}). They will reply by {c['due_local']}. Your current booking stays on record until then."
    if "options" in cards and cards["options"]["options"]:
        opts = "; ".join(f"{o['n']}) {o['dock']} {o['local']}" for o in cards["options"]["options"])
        return f"Windows available when checked at {cards['options']['checked_at']}: {opts}. Reply with the number you want."
    if reason == "DEGRADED":
        return ("Our assistant is unavailable right now, but your trip is saved. You can tap 'Show options' to see open windows, "
                "or 'Ask a coordinator' and a person will pick this up.")
    return "Sorry, I couldn't complete that. Your current booking is unchanged. Tap 'Ask a coordinator' if you need a person."


def ascii_digits(text: str) -> str:
    """Native numerals (११:२०, ১১:২০, ૧૧:૨૦, ١١:٢٠ …) to ASCII, so the time guard sees times written in any script."""
    return "".join(str(unicodedata.digit(ch)) if ch.isdigit() and not ch.isascii() else ch for ch in text)


SCRIPTS = [("Devanagari", 0x0900, 0x097F), ("Bengali", 0x0980, 0x09FF), ("Gurmukhi", 0x0A00, 0x0A7F), ("Gujarati", 0x0A80, 0x0AFF),
           ("Odia", 0x0B00, 0x0B7F), ("Tamil", 0x0B80, 0x0BFF), ("Telugu", 0x0C00, 0x0C7F), ("Kannada", 0x0C80, 0x0CFF),
           ("Malayalam", 0x0D00, 0x0D7F), ("Arabic/Urdu", 0x0600, 0x06FF)]


def detect_script(text: str) -> str:
    """Coarse script label for the coordinator view (the model handles the language itself)."""
    counts = {name: sum(lo <= ord(ch) <= hi for ch in text) for name, lo, hi in SCRIPTS}
    best = max(counts, key=counts.get)
    return best if counts[best] >= 2 else "Latin"


def _count_model_call(pool, cid: str) -> None:
    with pool.connection() as conn:
        used = conn.execute("UPDATE ops.conversations SET model_calls = model_calls + 1 WHERE conversation_id = %s RETURNING model_calls",
                            (cid,)).fetchone()[0]
    if used > MAX_MODEL_CALLS_PER_CONVERSATION:
        raise ModelUnavailable("CAP_REACHED", "per-conversation model call cap")


def _model_reply(pool, cid: str, adapter, sys_prompt: str, contents: list[dict], instruction: str) -> str | None:
    """One tool-free model call that writes the driver-facing reply from what the tools already returned."""
    _count_model_call(pool, cid)
    parts = adapter.generate(sys_prompt, contents + [{"role": "user", "parts": [{"text": instruction}]}], [])
    return " ".join(p.get("text", "") for p in parts if "text" in p).strip() or None


def _times_not_from_tools(pool, ctx: Ctx, cid: str, tools: "Tools", state: dict, text: str) -> set[str]:
    """Clock times in a reply that no backend tool returned in this conversation (or that state does not hold)."""
    with pool.connection() as conn:
        tools._note_times(_conv(conn, ctx, cid)["state"])
        for (tt,) in conn.execute("SELECT tool_trace FROM ops.chat_turns WHERE conversation_id = %s AND role = 'ASSISTANT'", (cid,)).fetchall():
            tools._note_times([t.get("result") for t in (tt or [])])
    tools._note_times(state)
    stated = {f"{int(h):02d}:{m}" for h, m in re.findall(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b", ascii_digits(text))}
    return stated - set(tools.times)


TOOL_TEXT = re.compile(r'```|\{\s*"(?:tool|name|function|arguments|tool_call)"\s*:|"arguments"\s*:\s*\{|\b(?:record_eta|get_options|set_constraints|select_option|get_trip_context|hand_off|choose_trip|get_status)\s*\(')


def _checked_reply(pool, ctx, cid, adapter, sys_prompt, contents, tools, state, draft, instruction):
    """Return (text, guard). The model writes; a draft that states a time no tool returned, writes a tool call as text,
    or asks more than one question is sent back once with the exact violation. Only if the rewrite still fails is None
    returned (caller falls back to fixed text)."""
    guard = None
    if draft is None:
        draft = _model_reply(pool, cid, adapter, sys_prompt, contents, instruction)
    if draft and TOOL_TEXT.search(draft):      # observed on a free model: a tool call written out as JSON text
        retry = _model_reply(pool, cid, adapter, sys_prompt, contents,
                             "Your previous draft contained a tool call or JSON. Write only a short plain-language message to the "
                             f"driver, with no JSON, code or tool names. {instruction}")
        if not retry or TOOL_TEXT.search(retry):
            return None, "TOOL_TEXT"
        draft, guard = retry, "TOOL_TEXT|REWRITTEN"
    bad = _times_not_from_tools(pool, ctx, cid, tools, state, draft or "")
    if draft and not bad and draft.count("?") > 1:        # one question per reply (decision 1); rewritten once
        retry = _model_reply(pool, cid, adapter, sys_prompt, contents + [{"role": "model", "parts": [{"text": draft}]}],
                             f"Your reply asks {draft.count('?')} questions. Rewrite it to ask only the single most important one. {instruction}")
        if retry and retry.count("?") <= 1 and not _times_not_from_tools(pool, ctx, cid, tools, state, retry):
            return retry, "MULTIPLE_QUESTIONS|REWRITTEN"
        return draft, "MULTIPLE_QUESTIONS"                    # keep the model's words rather than fixed text
    if draft and not bad:
        return draft, guard
    if draft:
        guard = f"TIMES_NOT_FROM_TOOLS:{sorted(bad)}"
        retry = _model_reply(pool, cid, adapter, sys_prompt, contents + [{"role": "model", "parts": [{"text": draft}]}],
                             f"Your reply stated {', '.join(sorted(bad))}, which no tool returned. Rewrite it using only times "
                             f"that appear in tool results. {instruction}")
        if retry and not _times_not_from_tools(pool, ctx, cid, tools, state, retry):
            return retry, guard + "|REWRITTEN"
    return None, guard or "EMPTY_REPLY"


def handle_message(pool, ctx: Ctx, cid: str, text: str, idem_key: str | None, adapter=None) -> dict:
    text = (text or "").strip()
    if not text or len(text) > MAX_INPUT_CHARS:
        raise DomainError("BAD_MESSAGE", 422, f"Message must be 1-{MAX_INPUT_CHARS} characters")
    if not idem_key:
        raise DomainError("IDEMPOTENCY_KEY_REQUIRED", 400, "Idempotency-Key header required")
    adapter = adapter or default_adapter()
    with pool.connection() as conn:
        with conn.transaction():
            conv = _conv(conn, ctx, cid, lock=True)
            if ctx.principal["role"] != "DRIVER":
                raise DomainError("FORBIDDEN", 403, "Only the driver writes in this chat")
            dup = one(conn, "SELECT turn_id FROM ops.chat_turns WHERE conversation_id = %s AND idem_key = %s", cid, idem_key)
            if dup:   # a retried send: return the reply already produced, do not run tools again
                return {**view(conn, ctx, cid), "replayed": True}
            norm = " ".join(text.casefold().split())
            last = one(conn, """SELECT turn_id, text_raw, clock_timestamp() - created_at <= %s * interval '1 second' AS recent
                                FROM ops.chat_turns WHERE conversation_id = %s AND role = 'DRIVER' ORDER BY turn_id DESC LIMIT 1""",
                       RESEND_WINDOW_S, cid)
            if last and last["recent"] and len(norm) >= RESEND_MIN_CHARS and " ".join(last["text_raw"].casefold().split()) == norm:
                audit(conn, ctx, clock_now(conn), "chat_message", "conversation", cid, "DUPLICATE_RESEND",
                      {"duplicate_of_turn": last["turn_id"], "idem_key": idem_key})
                return {**view(conn, ctx, cid), "replayed": True, "duplicate_of_turn": last["turn_id"]}
            if conv["turn_count"] >= MAX_TURNS:
                raise DomainError("TURN_LIMIT", 429, "This chat is at its limit; a coordinator can help further")
            now = clock_now(conn)
            masker = Masker.load(conn)
            redacted, pii = masker.mask(text)
            conn.execute("""INSERT INTO ops.chat_turns (conversation_id, role, text_raw, text_redacted, mode, idem_key, correlation_id, scenario_ts)
                            VALUES (%s,'DRIVER',%s,%s,'DRIVER',%s,%s,%s)""", (cid, text, redacted, idem_key, ctx.correlation_id, now))
            conn.execute("""UPDATE ops.conversations SET turn_count = turn_count + 1,
                            state = state || jsonb_build_object('script', %s::text) WHERE conversation_id = %s""", (detect_script(text), cid))
            history = _history(conn, cid)
            state = conv["state"]
    tools = Tools(pool, ctx, cid, f"{cid}:{idem_key}")
    trace, mode, guard, final = [], adapter.mode, None, None
    sys_prompt = SYSTEM + "\nStructured state (authoritative, masked):\n" + json.dumps(
        {k: state.get(k) for k in ("eta", "constraints", "shown_options", "confirmed", "case_id", "pending_clarification")}, default=str)
    if conv["status"] == "HANDED_OFF":
        sys_prompt += "\nThis trip is with a human coordinator. Do not offer or book slots; answer status questions only."
    if SAFETY.search(text) and conv["shipment_id"]:
        out = tools.run("hand_off", {"trigger": "SAFETY_OR_EMERGENCY", "summary": "driver reported a possible emergency"})
        trace.append({"tool": "hand_off", "args": {"trigger": "SAFETY_OR_EMERGENCY"}, "by": "safety-guard", "result": out})
        final, mode = ("If anyone is hurt or in danger, call 112 and your dispatcher now. "
                       f"I've alerted SetuHaul operations (case {out.get('case_id')}); a person will contact you."), "TEMPLATE"
    else:
        names = bound_tools(conv)
        decls = [TOOLS[n] for n in names]
        contents = history
        calls = 0
        try:
            for _ in range(MAX_TOOL_CALLS_PER_TURN + 1):
                _count_model_call(pool, cid)
                parts = adapter.generate(sys_prompt, contents, decls)
                contents = contents + [{"role": "model", "parts": parts}]
                fcalls = [p["functionCall"] for p in parts if "functionCall" in p]
                if not fcalls:
                    final = " ".join(p.get("text", "") for p in parts).strip() or None
                    break
                if calls + len(fcalls) > MAX_TOOL_CALLS_PER_TURN:
                    guard = "TOOL_CALL_CAP"
                    break
                responses = []
                for fc in fcalls:
                    calls += 1
                    name = fc.get("name")
                    if name not in names:
                        result = {"error": "TOOL_NOT_AVAILABLE", "available": names}
                    else:
                        result = tools.run(name, fc.get("args") or {})
                    trace.append({"tool": name, "args": fc.get("args"), "result": result})
                    masked_result = masker.mask_obj(json.loads(json.dumps(result, default=str)))
                    fr = {"name": name, "response": {"result": masked_result}}
                    if fc.get("id"):
                        fr["id"] = fc["id"]                      # OpenAI-style tool_call_id round-trip
                    responses.append({"functionResponse": fr})
                contents = contents + [{"role": "user", "parts": responses}]
                cid = tools.cid                          # choose_trip may have continued an existing chat for this trip
                with pool.connection() as conn:          # state may have changed (trip chosen, handed off): re-bind tools
                    names = bound_tools(_conv(conn, ctx, cid))
                decls = [TOOLS[n] for n in names]
            with pool.connection() as conn:
                conn.execute("UPDATE ops.conversations SET tool_calls = tool_calls + %s WHERE conversation_id = %s", (calls, cid))
        except ModelUnavailable as e:
            logging.getLogger("setuhaul.llm").warning("model unavailable conv=%s reason=%s detail=%s", cid, e.reason, e.detail)
            mode, guard = "DEGRADED", f"MODEL_UNAVAILABLE:{e.reason}"
            final = None
        # deterministic safety net: no options and no case -> open one (decision 10); the model then explains it
        handoff_note = None
        if tools.no_options_seen and not any(c["type"] == "case" for c in tools.cards):
            out = tools.run("hand_off", {"trigger": "NO_FEASIBLE_SLOT", "summary": "no feasible replacement window"})
            trace.append({"tool": "hand_off", "args": {"trigger": "NO_FEASIBLE_SLOT"}, "by": "no-slot-guard", "result": out})
            guard, final = (guard or "") + "|AUTO_HANDOFF", None
            handoff_note = ("No window fits, so the backend opened a coordinator case. Case result (authoritative): "
                            + json.dumps(masker.mask_obj(json.loads(json.dumps(out, default=str))), ensure_ascii=False))
        if mode != "DEGRADED":
            try:
                written, g = _checked_reply(pool, ctx, cid, adapter, sys_prompt, contents, tools, state,
                                            None if handoff_note else final,
                                            (handoff_note or "") + " Write the reply to the driver now, from the tool results only.")
                final, guard = written, ("|".join(x for x in (guard, g) if x) or None)
            except ModelUnavailable as e:
                mode, guard, final = "DEGRADED", f"MODEL_UNAVAILABLE:{e.reason}", None
        if not final:
            final = _template(tools, state, "DEGRADED" if mode == "DEGRADED" else "")
            if mode != "DEGRADED":
                mode = "TEMPLATE"
    cid = tools.cid
    if mode == "DEGRADED":
        tools.cards.append({"type": "degraded", "actions": ["show_options", "ask_coordinator"]})
    with pool.connection() as conn, conn.transaction():
        now = clock_now(conn)
        masker = Masker.load(conn)
        conn.execute("""INSERT INTO ops.chat_turns (conversation_id, role, text_raw, text_redacted, mode, provider, model, cards, tool_trace,
                        guard, correlation_id, scenario_ts) VALUES (%s,'ASSISTANT',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (cid, final, masker.mask(final)[0], mode, adapter.provider if mode in ("LIVE", "REPLAY") else None,
                      adapter.model if mode in ("LIVE", "REPLAY") else None, Jsonb(tools.cards),
                      Jsonb(masker.mask_obj(json.loads(json.dumps(trace, default=str)))), guard, ctx.correlation_id, now))
        booking.audit(conn, ctx, now, "chat_turn", "conversation", cid, mode,
                      {"tools": [t["tool"] for t in trace], "guard": guard, "pii_masked": pii, "model": getattr(adapter, "model", None)})
    with pool.connection() as conn:
        return view(conn, ctx, cid)


def structured_action(pool, ctx: Ctx, cid: str, action: str, option_number: int | None, idem_key: str | None,
                      adapter=None, shipment_id: str | None = None) -> dict:
    """Buttons in the UI: the tools run deterministically (no model decides a booking); the model then explains the
    result like any other reply. Fixed text only if the model cannot be reached (the degraded path)."""
    adapter = adapter or default_adapter()
    if not idem_key:
        raise DomainError("IDEMPOTENCY_KEY_REQUIRED", 400, "Idempotency-Key header required")
    with pool.connection() as conn, conn.transaction():
        conv = _conv(conn, ctx, cid, lock=True)
        if ctx.principal["role"] != "DRIVER":
            raise DomainError("FORBIDDEN", 403, "Driver only")
        if one(conn, "SELECT 1 AS x FROM ops.chat_turns WHERE conversation_id = %s AND idem_key = %s", cid, idem_key):
            return {**view(conn, ctx, cid), "replayed": True}
        now = clock_now(conn)
        label = {"show_options": "Show options", "choose": f"Choose option {option_number}", "ask_coordinator": "Ask a coordinator",
                 "choose_trip": f"This is about trip {shipment_id}"}.get(action)
        if not label:
            raise DomainError("BAD_ACTION", 422, "unknown action")
        conn.execute("""INSERT INTO ops.chat_turns (conversation_id, role, text_raw, text_redacted, mode, idem_key, correlation_id, scenario_ts)
                        VALUES (%s,'DRIVER',%s,%s,'DRIVER',%s,%s,%s)""", (cid, f"[{label}]", f"[{label}]", idem_key, ctx.correlation_id, now))
    tools = Tools(pool, ctx, cid, f"{cid}:{idem_key}")
    if action == "show_options":
        r = tools.run("get_options", {"limit": 3})
        if r.get("no_options"):
            tools.run("hand_off", {"trigger": "NO_FEASIBLE_SLOT", "summary": "no feasible replacement window"})
    elif action == "choose":
        tools.run("select_option", {"option_number": option_number})
    elif action == "choose_trip":       # tap on a trip button: bind THIS chat (the driver's earlier words stay in context)
        tools.run("choose_trip", {"shipment_id": shipment_id or ""})
        tools.run("get_trip_context", {})
    else:
        tools.run("hand_off", {"trigger": "DRIVER_REQUESTED_HUMAN", "summary": "driver asked for a coordinator"})
    cid = tools.cid                                      # choose_trip may have continued an existing chat for this trip
    with pool.connection() as conn:
        conv2, masker = _conv(conn, ctx, cid), Masker.load(conn)
        history = _history(conn, cid)
    state = conv2["state"]
    results = masker.mask_obj(json.loads(json.dumps([{"tool": t["tool"], "result": t["result"]} for t in tools.trace], default=str)))
    sys_prompt = SYSTEM + "\nStructured state (authoritative, masked):\n" + json.dumps(
        {k: state.get(k) for k in ("eta", "constraints", "shown_options", "confirmed", "case_id", "pending_clarification")}, default=str)
    mode, guard, final = adapter.mode, None, None
    try:
        final, guard = _checked_reply(pool, ctx, cid, adapter, sys_prompt, history, tools, state, None,
                                      f"The driver tapped '{label}'. The backend already ran it; results (authoritative): "
                                      f"{json.dumps(results, ensure_ascii=False)}. Explain the outcome to the driver now in plain words, in the same "
                                      f"language and script as the driver's last message. You cannot call tools in this reply: never write "
                                      f"tool names, JSON or code. If something is still needed from the driver, ask that one question.")
    except ModelUnavailable as e:
        mode, guard = "DEGRADED", f"MODEL_UNAVAILABLE:{e.reason}"
    if not final:
        refused = next((c for c in tools.cards if c["type"] == "refused"), None)
        final = refused["message"] if refused else _template(tools, {}, "DEGRADED" if mode == "DEGRADED" and not tools.cards else "")
        mode = "DEGRADED" if mode == "DEGRADED" else "TEMPLATE"
    with pool.connection() as conn, conn.transaction():
        conn.execute("""INSERT INTO ops.chat_turns (conversation_id, role, text_raw, text_redacted, mode, provider, model, cards, tool_trace,
                        guard, correlation_id, scenario_ts) VALUES (%s,'ASSISTANT',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (cid, final, masker.mask(final)[0], mode, adapter.provider if mode in ("LIVE", "REPLAY") else None,
                      adapter.model if mode in ("LIVE", "REPLAY") else None, Jsonb(tools.cards), Jsonb(results), guard,
                      ctx.correlation_id, clock_now(conn)))
    with pool.connection() as conn:
        return view(conn, ctx, cid)

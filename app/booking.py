"""Booking lifecycle: quote -> hold -> confirm / await warehouse -> supersede (decisions 5, 6, 9, 13).

Every command:
  * is authorised against the principal and the shipment's current assignment
  * runs in one transaction: idempotency lock -> shipment lock -> dock lock -> sweep expired holds
    -> revalidate with the shared feasibility function -> write -> outbox -> audit -> idempotency result
  * is protected by the database too: an EXCLUDE constraint forbids two ACTIVE claims overlapping on a dock,
    and a partial unique index allows one current active appointment per shipment.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg
from psycopg.types.json import Jsonb
from psycopg.types.range import Range

from app.feasibility import IST, Constraints, Snapshot, Verdict, day_label, hm
from app.settings import pg_kwargs, settings

LIVE_HOLD = ("HELD", "AWAITING_WAREHOUSE")
PHYSICAL = {"INTERVAL_FREE", "DOCK_OUTAGE", "IN_PROGRESS_PROTECTED", "SLOT_PUBLISHED"}


class DomainError(Exception):
    def __init__(self, code: str, http: int, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code, self.http, self.message, self.detail = code, http, message, detail or {}


@dataclass
class Ctx:
    principal: dict
    correlation_id: str


# ---------------------------------------------------------------------- helpers
def rows(conn, sql: str, *args) -> list[dict]:
    cur = conn.execute(sql, args)
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def one(conn, sql: str, *args) -> dict | None:
    r = rows(conn, sql, *args)
    return r[0] if r else None


def clock_now(conn) -> datetime:
    """The one clock: LIVE = real time; SCENARIO = the injected clock used by tests and evidence replays."""
    return conn.execute("SELECT CASE WHEN mode = 'LIVE' THEN now() - live_lag ELSE scenario_now END FROM ops.clock WHERE id = 1").fetchone()[0]


def audit(conn, ctx: Ctx, clock, action, entity, entity_id, outcome, detail=None) -> None:
    conn.execute("""INSERT INTO ops.audit_log (scenario_ts, actor, action, entity, entity_id, outcome, detail, correlation_id)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                 (clock, ctx.principal["principal_id"], action, entity, entity_id, outcome, Jsonb(detail or {}), ctx.correlation_id))


def outbox(conn, clock, kind, facility_id, shipment_id, recipient, payload, dedupe) -> None:
    conn.execute("""INSERT INTO ops.outbox (kind, facility_id, shipment_id, recipient_kind, payload, dedupe_key, created_scenario)
                    VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (dedupe_key) DO NOTHING""",
                 (kind, facility_id, shipment_id, recipient, Jsonb(payload), dedupe, clock))


def bump(conn, facility_id) -> None:
    conn.execute("UPDATE ops.facility_version SET version = version + 1 WHERE facility_id = %s", (facility_id,))


def slot_view(v: Verdict | dict) -> dict:
    if isinstance(v, Verdict):
        return {"dock": v.dock_code, "start": v.start.astimezone(IST).isoformat(), "end": v.end.astimezone(IST).isoformat(),
                "local": f"{hm(v.start)}–{hm(v.end)}"}
    return v


# ---------------------------------------------------------------------- authorisation (decision 2)
def driver_shipment(conn, ctx: Ctx, sid: str, *, allow_closed=False, lock=False) -> dict:
    p = ctx.principal
    if p["role"] in ("COORDINATOR", "DEMO_ADMIN"):
        # staff act for trips at their own facility through the same service and rules (decision 12); audited as themselves
        s = one(conn, "SELECT * FROM ops.shipments WHERE shipment_id = %s" + (" FOR UPDATE" if lock else ""), sid)
        if not s:
            raise DomainError("UNKNOWN_SHIPMENT", 404, "No such shipment")
        facility_scope(ctx, s["destination_facility_id"], ("COORDINATOR", "DEMO_ADMIN"))
        if not allow_closed and s["current_status"] in ("CANCELLED", "COMPLETED"):
            raise DomainError("TRIP_CLOSED", 409, f"This trip is {s['current_status'].lower()}; no booking changes are possible",
                              {"status": s["current_status"]})
        return s
    if p["role"] != "DRIVER":
        raise DomainError("FORBIDDEN", 403, "Driver access only")
    s = one(conn, "SELECT * FROM ops.shipments WHERE shipment_id = %s" + (" FOR UPDATE" if lock else ""), sid)
    if not s or s["driver_id"] != p["driver_id"]:
        # same answer for "not yours" and "does not exist": no enumeration of other drivers' trips
        raise DomainError("NOT_YOUR_TRIP", 403, "That trip is not assigned to you")
    if not allow_closed and s["current_status"] in ("CANCELLED", "COMPLETED"):
        raise DomainError("TRIP_CLOSED", 409, f"This trip is {s['current_status'].lower()}; no booking changes are possible",
                          {"status": s["current_status"]})
    return s


def redact_contact(ctx: Ctx, d: dict | None) -> dict | None:
    """Reviewers see that a driver has a phone/e-mail, not the value."""
    if d and ctx.principal["role"] == "REVIEWER":
        d = {**d}
        if d.get("phone"):
            d["phone"] = "•••• " + str(d["phone"])[-2:]
        if d.get("email"):
            d["email"] = "(hidden for reviewers)"
    return d


def facility_scope(ctx: Ctx, facility_id: str, roles: tuple[str, ...]) -> None:
    p = ctx.principal
    if p["role"] == "REVIEWER" and "COORDINATOR" in roles:
        return          # read-only, every facility; the API refuses any write from a reviewer (api.ctx)
    if p["role"] not in roles or (p["role"] != "DEMO_ADMIN" and p["facility_id"] != facility_id):
        raise DomainError("FORBIDDEN", 403, "Not authorised for this facility")


# ---------------------------------------------------------------------- reads
def list_trips(conn, ctx: Ctx) -> list[dict]:
    if ctx.principal["role"] != "DRIVER":
        raise DomainError("FORBIDDEN", 403, "Driver access only")
    out = []
    for s in rows(conn, """SELECT s.shipment_id, s.order_reference, s.destination_facility_id, f.facility_name, s.current_status,
                                  k.gate_in_ts, s.required_dock_type AS dock_type, s.temperature_control_required AS reefer,
                                  to_char(s.original_eta_ts AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') AS planned_local
                           FROM ops.shipments s JOIN ops.facilities f ON f.facility_id = s.destination_facility_id
                           LEFT JOIN ops.checkins k USING (shipment_id)
                           WHERE s.driver_id = %s ORDER BY s.original_eta_ts""", ctx.principal["driver_id"]):
        s["eligible"] = s["current_status"] not in ("CANCELLED", "COMPLETED")
        s["in_yard"] = s.pop("gate_in_ts") is not None
        out.append(s)
    return out


def status(conn, ctx: Ctx, sid: str) -> dict:
    s = driver_shipment(conn, ctx, sid, allow_closed=True)
    if s["current_status"] in ("CANCELLED", "COMPLETED"):
        return {"shipment_id": sid, "trip_status": s["current_status"], "appointment": None,
                "message": "This trip is closed. Contact dispatch before travelling."}
    a = one(conn, """SELECT a.appointment_id, a.status, a.service, d.dock_code, a.at_risk_reason FROM ops.appointments a
                     JOIN ops.docks d USING (dock_id) WHERE a.shipment_id = %s AND a.is_current
                     AND a.status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')""", sid)
    h = one(conn, """SELECT hold_id, state, expires_at, service FROM ops.holds WHERE shipment_id = %s AND state IN ('HELD','AWAITING_WAREHOUSE')""", sid)
    now = clock_now(conn)
    e = one(conn, """SELECT eta_start, eta_end, source_kind FROM ops.eta_events WHERE shipment_id = %s AND source_kind <> 'PLAN'
                     AND eta_start IS NOT NULL AND recorded_ts <= %s ORDER BY recorded_ts DESC, eta_event_id DESC LIMIT 1""", sid, now)
    return {
        "shipment_id": sid, "trip_status": s["current_status"], "clock": now.isoformat(),
        "latest_eta": e and {"local": hm(e["eta_start"]), "end_local": hm(e["eta_end"]) if e["eta_end"] else None,
                             "day": day_label(e["eta_start"], now), "source": e["source_kind"]},
        "appointment": a and {"appointment_id": a["appointment_id"], "status": a["status"], "dock": a["dock_code"],
                              "local": f"{hm(a['service'].lower)}–{hm(a['service'].upper)}", "day": day_label(a["service"].lower, now),
                              "at_risk": a["at_risk_reason"]},
        "pending": h and {"hold_id": h["hold_id"], "state": "EXPIRED" if h["expires_at"] <= now else h["state"],
                          "expires_at": h["expires_at"].isoformat(), "local": f"{hm(h['service'].lower)}–{hm(h['service'].upper)}"},
    }


def mark_eta_risk(conn, sid: str, eta: datetime) -> None:
    """A new driver ETA updates what coordinators see at once: the current booking is flagged at risk when the truck
    (ETA + gate-to-dock allowance) cannot make its start, and the flag is cleared when a new ETA fits again."""
    a = one(conn, """SELECT a.appointment_id, lower(a.service) AS st, a.at_risk_reason, p.gate_to_dock_min FROM ops.appointments a
                     JOIN ops.facility_policy p USING (facility_id) WHERE a.shipment_id = %s AND a.is_current
                     AND a.status IN ('PENDING_CONFIRMATION','CONFIRMED') FOR UPDATE OF a""", sid)
    if not a:
        return
    others = [r for r in (a["at_risk_reason"] or "").split("; ") if r and not r.startswith("declared ETA")]
    if eta + timedelta(minutes=a["gate_to_dock_min"]) > a["st"]:
        others.append(f"declared ETA {hm(eta)} misses the {hm(a['st'])} start")
    conn.execute("UPDATE ops.appointments SET at_risk_reason = %s WHERE appointment_id = %s",
                 ("; ".join(others) or None, a["appointment_id"]))


def record_eta(conn, ctx: Ctx, sid: str, eta_start: datetime, eta_end: datetime | None, confidence: str, precision: str,
               note: str) -> dict:
    with conn.transaction():
        s = driver_shipment(conn, ctx, sid, lock=True)
        now = clock_now(conn)
        if precision not in ("POINT", "RANGE") or confidence not in ("LOW", "MEDIUM", "HIGH"):
            raise DomainError("BAD_ETA", 422, "ETA precision/confidence invalid")
        eid = f"ETA-RT-{uuid.uuid4().hex[:10]}"
        conn.execute("""INSERT INTO ops.eta_events VALUES (%s,%s,'DRIVER_DECLARED',%s,%s,%s,%s,%s,%s,%s,%s,%s,'RUNTIME')""",
                     (eid, sid, precision, eta_start, eta_end or eta_start, confidence, now, now, now, f"driver:{ctx.correlation_id}", note))
        mark_eta_risk(conn, sid, eta_end or eta_start)
        bump(conn, s["destination_facility_id"])
        from app.worker import enqueue_batch
        enqueue_batch(conn, s["destination_facility_id"], now, f"ETA:{sid}")
        audit(conn, ctx, now, "record_eta", "shipment", sid, "RECORDED",
              {"eta_event_id": eid, "eta": eta_start.isoformat(), "precision": precision, "confidence": confidence})
        return {"eta_event_id": eid, "recorded_at": now.isoformat()}


def get_options(conn, ctx: Ctx, sid: str, cons: Constraints, limit: int = 3) -> dict:
    """Browsing consumes zero capacity. Each option is a time-stamped quote (decision 5)."""
    with conn.transaction():
        s = driver_shipment(conn, ctx, sid)
        now = clock_now(conn)
        snap = Snapshot(conn, s["destination_facility_id"], now)
        ok, bad = snap.candidates(sid, cons, limit=limit)
        rel = snap.release(sid)
        options = []
        for i, v in enumerate(ok, start=1):
            qid = f"Q-{uuid.uuid4().hex[:12]}"
            conn.execute("""INSERT INTO ops.quotes VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())""",
                         (qid, sid, s["destination_facility_id"], v.dock_id, v.slot_id, Range(v.start, v.end, "[)"), now,
                          snap.version, Jsonb(cons.to_json()), Jsonb(v.to_json()), ctx.principal["principal_id"]))
            options.append({"option": i, "quote_id": qid, **slot_view(v), "day": day_label(v.start, now), "label": "available when checked",
                            "checked_at": now.isoformat(), "committable": v.committable, "needs": v.unresolved()})
        current = snap.current_appt.get(sid)
        earliest = max([now, rel.release_at or now] + ([cons.earliest_start] if cons.earliest_start else []))
        blocked = [{"dock": v.dock_code, "local": hm(v.start), "reasons": v.failing()} for v in bad
                   if v.start >= earliest.replace(minute=0) and v.start < (ok[0].start if ok else earliest + timedelta(hours=6))
                   and "DOCK_TYPE" not in v.failing() and "CARGO_WEIGHT" not in v.failing()]
        audit(conn, ctx, now, "get_options", "shipment", sid, f"{len(options)} OPTIONS",
              {"quotes": [o["quote_id"] for o in options], "constraints": cons.to_json()})
        return {"shipment_id": sid, "checked_at": now.isoformat(), "facility_version": snap.version,
                "release": {"ready_at": rel.release_at.isoformat() if rel.release_at else None, "source": rel.source_kind,
                            "confidence": rel.confidence, "precision": rel.precision, "ref": rel.ref},
                "current_appointment": current and {"appointment_id": current["appointment_id"], "status": current["status"],
                                                    "local": f"{hm(current['service'].lower)}–{hm(current['service'].upper)}"},
                "options": options, "earlier_windows_blocked": blocked[:6]}


# ---------------------------------------------------------------------- commands
def _idem_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _idem_begin(conn, ctx: Ctx, key: str | None, payload: dict) -> dict | None:
    """Inside the command transaction. Serialises same-key retries; returns the stored result if any."""
    if not key:
        raise DomainError("IDEMPOTENCY_KEY_REQUIRED", 400, "Idempotency-Key header required for commands")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (ctx.principal["principal_id"] + "|" + key,))
    prev = one(conn, "SELECT * FROM ops.idempotency WHERE principal_id = %s AND idem_key = %s", ctx.principal["principal_id"], key)
    if prev is None:
        return None
    if prev["request_hash"] != _idem_hash(payload):
        raise DomainError("IDEMPOTENCY_KEY_REUSED", 422, "This Idempotency-Key was used for a different request")
    return {"http": prev["http_status"], "body": {**prev["response"], "replayed": True}}


def _idem_end(conn, ctx: Ctx, key: str, payload: dict, http: int, body: dict) -> dict:
    conn.execute("INSERT INTO ops.idempotency (principal_id, idem_key, request_hash, http_status, response) VALUES (%s,%s,%s,%s,%s)",
                 (ctx.principal["principal_id"], key, _idem_hash(payload), http, Jsonb(body)))
    return {"http": http, "body": body}


def _sweep(conn, clock, *, shipment_id=None, dock_id=None) -> list[str]:
    """Expire holds past their authoritative deadline and release their claims. Safe to repeat."""
    expired = rows(conn, """UPDATE ops.holds SET state = 'EXPIRED', decided_at = %s, decided_by = 'system:expiry'
                            WHERE state IN ('HELD','AWAITING_WAREHOUSE') AND expires_at <= %s
                              AND (%s::text IS NULL OR shipment_id = %s) AND (%s::text IS NULL OR dock_id = %s)
                            RETURNING hold_id, shipment_id, facility_id""",
                    clock, clock, shipment_id, shipment_id, dock_id, dock_id)
    for h in expired:
        conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE hold_id = %s AND state = 'ACTIVE'", (h["hold_id"],))
        outbox(conn, clock, "HOLD_EXPIRED", h["facility_id"], h["shipment_id"], "DRIVER",
               {"hold_id": h["hold_id"], "text": "Your requested window expired; your existing booking is unchanged."}, f"EXPIRED:{h['hold_id']}")
    return [h["hold_id"] for h in expired]


def _race_barrier(run_id: str, client: str, n: int, timeout_s: float = 20.0) -> None:
    """Test-only rendezvous at the claim boundary across processes (SETUHAUL_RACE_BARRIER=1)."""
    with psycopg.connect(settings.database_url, autocommit=True, **pg_kwargs(settings.database_url)) as c:
        c.execute("INSERT INTO ops.race_barrier (run_id, client) VALUES (%s,%s) ON CONFLICT DO NOTHING", (run_id, client))
        deadline = time.monotonic() + timeout_s
        while c.execute("SELECT count(*) FROM ops.race_barrier WHERE run_id = %s", (run_id,)).fetchone()[0] < n:
            if time.monotonic() > deadline:
                raise DomainError("RACE_BARRIER_TIMEOUT", 500, "race barrier timeout")
            time.sleep(0.005)


def _refusal(snap: Snapshot, sid: str, v: Verdict, cons: Constraints, quote: dict) -> dict:
    """Plain-language refusal (decision 11): reason, nothing about other drivers, next feasible choice."""
    fails = set(v.failing())
    if fails & PHYSICAL:
        code = "STALE_OPTION"
        text = (f"The {hm(v.start)} window on {v.dock_code} was available when checked at {hm(quote['checked_at'])}, "
                "but it is no longer free. Your current booking is unchanged.")
    elif "CARGO_WEIGHT" in fails:
        s = snap.shipments[sid]
        code = "INCOMPATIBLE_DOCK"
        text = (f"{v.dock_code} takes vehicles up to {snap.docks[v.dock_id]['max_vehicle_weight_kg']:,} kg and your load alone is "
                f"{s['load_weight_kg']:,} kg, so it can't be used. Your current booking is unchanged.")
    else:
        code = "NOT_FEASIBLE"
        text = f"The {hm(v.start)} window on {v.dock_code} doesn't work: {', '.join(sorted(fails))}. Your current booking is unchanged."
    nxt, _ = snap.candidates(sid, cons, limit=1)
    return {"outcome": "REFUSED", "code": code, "message": text, "failing_rules": sorted(fails),
            "next_option": slot_view(nxt[0]) if nxt else None,
            "next_step": "choose the next option" if nxt else "a coordinator will review"}


def _confirm(conn, ctx: Ctx, clock, hold: dict, snap: Snapshot) -> dict:
    """Supersede the old appointment and confirm the replacement, in the caller's transaction."""
    sid = hold["shipment_id"]
    old = snap.current_appt.get(sid)
    new_id = f"APT-RT-{uuid.uuid4().hex[:10]}"
    if old:
        conn.execute("""UPDATE ops.appointments SET status = 'CANCELLED', is_current = false, cancelled_at = %s,
                        cancellation_reason = 'SUPERSEDED' WHERE appointment_id = %s""", (clock, old["appointment_id"]))
        conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE appointment_id = %s AND state = 'ACTIVE'",
                     (old["appointment_id"],))
    conn.execute("""INSERT INTO ops.appointments (appointment_id, shipment_id, facility_id, dock_id, slot_id, service, status, is_current,
                    booking_source, booked_at, confirmed_at, replaced_appointment_id, provenance)
                    VALUES (%s,%s,%s,%s,%s,%s,'CONFIRMED',true,'DRIVER_CHAT',%s,%s,%s,'RUNTIME')""",
                 (new_id, sid, hold["facility_id"], hold["dock_id"], hold["slot_id"], hold["service"], clock, clock,
                  old["appointment_id"] if old else None))
    if old:
        conn.execute("UPDATE ops.appointments SET superseded_by = %s WHERE appointment_id = %s", (new_id, old["appointment_id"]))
    claimed = conn.execute("UPDATE ops.claims SET kind = 'APPOINTMENT', appointment_id = %s WHERE hold_id = %s AND state = 'ACTIVE'",
                           (new_id, hold["hold_id"])).rowcount
    moved = conn.execute("""UPDATE ops.holds SET state = 'CONFIRMED', result_appointment_id = %s, decided_at = %s, decided_by = %s
                            WHERE hold_id = %s AND state IN ('HELD','AWAITING_WAREHOUSE')""",
                         (new_id, clock, ctx.principal["principal_id"], hold["hold_id"])).rowcount
    if claimed != 1 or moved != 1:
        # never confirm a hold that changed state underneath us (e.g. expired concurrently): roll everything back
        raise DomainError("HOLD_CHANGED", 409, "That request changed while confirming; nothing was booked. Please check its status.")
    dock = snap.docks[hold["dock_id"]]["dock_code"]
    local = f"{hm(hold['service'].lower)}–{hm(hold['service'].upper)}"
    day = day_label(hold["service"].lower, clock)
    outbox(conn, clock, "BOOKING_CONFIRMED", hold["facility_id"], sid, "DRIVER",
           {"appointment_id": new_id, "text": f"Confirmed: {dock}, {local} {day}."}, f"CONFIRMED:{new_id}")
    bump(conn, hold["facility_id"])
    from app.worker import enqueue_batch
    enqueue_batch(conn, hold["facility_id"], clock, f"CONFIRMED:{sid}")
    audit(conn, ctx, clock, "confirm", "appointment", new_id, "CONFIRMED",
          {"hold_id": hold["hold_id"], "replaced": old and old["appointment_id"], "dock": dock, "local": local})
    return {"outcome": "CONFIRMED", "appointment_id": new_id, "replaced_appointment_id": old and old["appointment_id"],
            "dock": dock, "local": local, "day": day, "start": hold["service"].lower.isoformat(), "end": hold["service"].upper.isoformat(),
            "message": f"Confirmed: {dock}, {local} {day}."
                       + (f" Your earlier booking {old['appointment_id']} is released." if old else "")}


def _lock_dock(conn, dock_id: str) -> None:
    conn.execute("SELECT 1 FROM ops.docks WHERE dock_id = %s FOR UPDATE", (dock_id,))


def select_option(pool, ctx: Ctx, quote_id: str, idem_key: str | None, commit: bool,
                  race: tuple[str, str, int] | None = None) -> dict:
    payload = {"cmd": "select_option", "quote_id": quote_id, "commit": commit}
    with pool.connection() as conn:
        quote = one(conn, "SELECT * FROM ops.quotes WHERE quote_id = %s", quote_id)
        if not quote:
            raise DomainError("UNKNOWN_QUOTE", 404, "That option is no longer available; please ask for options again")
        driver_shipment(conn, ctx, quote["shipment_id"])
        conn.rollback()
        if race and settings.race_barrier:
            _race_barrier(*race)
        for attempt in range(3):
            try:
                with conn.transaction():
                    prev = _idem_begin(conn, ctx, idem_key, payload)
                    if prev:
                        return prev
                    result = _select_txn(conn, ctx, quote, commit)
                    return _idem_end(conn, ctx, idem_key, payload, result.pop("_http"), result)
            except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
                # whole transaction rolled back; the command is idempotent, so re-run it against fresh state
                if attempt == 2:
                    raise DomainError("BUSY_RETRY", 503, "The dock schedule is busy; please try again", {"retryable": True})
                time.sleep(0.01 * (attempt + 1))
                continue
            except psycopg.errors.ExclusionViolation:
                break
        # Backstop (reached via break): the database refused an overlapping claim. Record the truthful refusal.
        with conn.transaction():
            prev = _idem_begin(conn, ctx, idem_key, payload)
            if prev:
                return prev
            now = clock_now(conn)
            body = {"outcome": "REFUSED", "code": "STALE_OPTION", "message": "That window was just taken. Your current booking is unchanged.",
                    "failing_rules": ["INTERVAL_FREE(db)"], "next_option": None}
            audit(conn, ctx, now, "select_option", "quote", quote_id, "REFUSED_DB_EXCLUSION", body)
            return _idem_end(conn, ctx, idem_key, payload, 409, body)


def _select_txn(conn, ctx: Ctx, quote: dict, commit: bool) -> dict:
    sid = quote["shipment_id"]
    s = driver_shipment(conn, ctx, sid, lock=True)                 # 1. shipment lock (serialises one truck's commands)
    _lock_dock(conn, quote["dock_id"])                             # 2. dock lock (serialises claims on this dock)
    now = clock_now(conn)
    _sweep(conn, now, shipment_id=sid)
    _sweep(conn, now, dock_id=quote["dock_id"])
    live = one(conn, "SELECT * FROM ops.holds WHERE shipment_id = %s AND state IN ('HELD','AWAITING_WAREHOUSE') FOR UPDATE", sid)
    if live and live["state"] == "AWAITING_WAREHOUSE":
        raise DomainError("REQUEST_PENDING", 409, "A request for this trip is already waiting for the warehouse",
                          {"hold_id": live["hold_id"]})
    cons = Constraints.from_json(quote["constraints"])
    snap = Snapshot(conn, s["destination_facility_id"], now)       # 3. revalidate against committed state, under locks
    v = snap.check(sid, quote["dock_id"], quote["service"].lower, cons)
    if not v.showable:
        body = _refusal(snap, sid, v, cons, quote)
        audit(conn, ctx, now, "select_option", "quote", quote["quote_id"], body["code"], {"failing": body["failing_rules"]})
        return {**body, "_http": 409}
    if live:                                                       # changed preference: release own earlier hold, only once the new window is valid
        conn.execute("UPDATE ops.holds SET state = 'RELEASED', decided_at = %s, decided_by = %s WHERE hold_id = %s",
                     (now, ctx.principal["principal_id"], live["hold_id"]))
        conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE hold_id = %s AND state = 'ACTIVE'", (live["hold_id"],))
    pol = snap.policy
    hold_id = f"H-{uuid.uuid4().hex[:10]}"
    old = snap.current_appt.get(sid)
    conn.execute("""INSERT INTO ops.holds (hold_id, shipment_id, facility_id, dock_id, slot_id, service, state, quote_id, created_scenario,
                    expires_at, replaces_appointment_id, principal_id) VALUES (%s,%s,%s,%s,%s,%s,'HELD',%s,%s,%s,%s,%s)""",
                 (hold_id, sid, s["destination_facility_id"], quote["dock_id"], quote["slot_id"], quote["service"], quote["quote_id"], now,
                  now + timedelta(minutes=pol["hold_ttl_min"]), old and old["appointment_id"], ctx.principal["principal_id"]))
    conn.execute("""INSERT INTO ops.claims (facility_id, dock_id, during, kind, state, shipment_id, hold_id, note)
                    VALUES (%s,%s,%s,'HOLD','ACTIVE',%s,%s,'driver selection')""",
                 (s["destination_facility_id"], quote["dock_id"], quote["service"], sid, hold_id))   # 4. DB exclusion backstop
    hold = one(conn, "SELECT * FROM ops.holds WHERE hold_id = %s", hold_id)
    base = {"hold_id": hold_id, **slot_view(v), "checked_at": now.isoformat()}
    if not commit or not v.committable:
        audit(conn, ctx, now, "select_option", "hold", hold_id, "HELD", {"needs": v.unresolved()})
        bump(conn, s["destination_facility_id"])
        return {**base, "outcome": "HELD", "expires_at": hold["expires_at"].isoformat(), "needs": v.unresolved(),
                "message": f"Held {v.dock_code} {hm(v.start)}–{hm(v.end)} for you until {hm(hold['expires_at'])}."
                           + (f" Before it can be confirmed we need: {', '.join(v.unresolved())}." if v.unresolved() else ""),
                "_http": 200}
    if pol["authority"] == "COMPANY_OPERATED":
        return {**base, **_confirm(conn, ctx, now, hold, snap), "_http": 200}
    if pol["authority"] == "THIRD_PARTY":
        deadline = now + timedelta(minutes=pol["warehouse_window_min"])
        conn.execute("UPDATE ops.holds SET state = 'AWAITING_WAREHOUSE', expires_at = %s WHERE hold_id = %s", (deadline, hold_id))
        outbox(conn, now, "WAREHOUSE_REQUEST", s["destination_facility_id"], sid, "WAREHOUSE_SANDBOX",
               {"hold_id": hold_id, "dock": v.dock_code, "local": f"{hm(v.start)}–{hm(v.end)}", "respond_by": deadline.isoformat()},
               f"REQUEST:{hold_id}")
        bump(conn, s["destination_facility_id"])
        audit(conn, ctx, now, "select_option", "hold", hold_id, "AWAITING_WAREHOUSE", {"deadline": deadline.isoformat()})
        return {**base, "outcome": "AWAITING_WAREHOUSE", "expires_at": deadline.isoformat(),
                "message": f"Requested {v.dock_code} {hm(v.start)}–{hm(v.end)}. The warehouse must accept by {hm(deadline)}; "
                           "your current booking stays until then.", "_http": 202}
    audit(conn, ctx, now, "select_option", "hold", hold_id, "ASSIGNED_TO_COORDINATOR", {"reason": "unknown facility authority"})
    return {**base, "outcome": "ASSIGNED_TO_COORDINATOR", "message": "Held; a coordinator must confirm who can approve this dock.", "_http": 202}


def confirm_hold(pool, ctx: Ctx, hold_id: str, idem_key: str | None) -> dict:
    payload = {"cmd": "confirm_hold", "hold_id": hold_id}
    with pool.connection() as conn, conn.transaction():
        prev = _idem_begin(conn, ctx, idem_key, payload)
        if prev:
            return prev
        h = one(conn, "SELECT * FROM ops.holds WHERE hold_id = %s", hold_id)
        if not h:
            raise DomainError("UNKNOWN_HOLD", 404, "No such request")
        s = driver_shipment(conn, ctx, h["shipment_id"], lock=True)
        _lock_dock(conn, h["dock_id"])
        now = clock_now(conn)
        h = one(conn, "SELECT * FROM ops.holds WHERE hold_id = %s FOR UPDATE", hold_id)   # serialise with any expiry sweep
        _sweep(conn, now, shipment_id=h["shipment_id"])
        h = one(conn, "SELECT * FROM ops.holds WHERE hold_id = %s", hold_id)
        if h["state"] != "HELD":
            body = {"outcome": "REFUSED", "code": f"HOLD_{h['state']}", "message": f"That hold is {h['state'].lower()}; your current booking is unchanged."}
            audit(conn, ctx, now, "confirm_hold", "hold", hold_id, body["code"])
            return _idem_end(conn, ctx, idem_key, payload, 409, body)
        snap = Snapshot(conn, s["destination_facility_id"], now)
        quote = one(conn, "SELECT * FROM ops.quotes WHERE quote_id = %s", h["quote_id"])
        v = snap.check(h["shipment_id"], h["dock_id"], h["service"].lower, Constraints.from_json(quote["constraints"]), ignore_hold_id=hold_id)
        if not v.committable:
            body = {"outcome": "REFUSED", "code": "NOT_COMMITTABLE", "failing_rules": v.failing(), "needs": v.unresolved(),
                    "message": "This window can't be confirmed yet: " + ", ".join(v.failing() + v.unresolved())}
            audit(conn, ctx, now, "confirm_hold", "hold", hold_id, "NOT_COMMITTABLE", body)
            return _idem_end(conn, ctx, idem_key, payload, 409, body)
        if snap.policy["authority"] != "COMPANY_OPERATED":
            raise DomainError("NEEDS_WAREHOUSE", 409, "This facility needs warehouse approval; select with commit to request it")
        return _idem_end(conn, ctx, idem_key, payload, 200, _confirm(conn, ctx, now, h, snap))


def warehouse_respond(pool, ctx: Ctx, hold_id: str, decision: str, idem_key: str | None, note: str = "") -> dict:
    if decision not in ("APPROVE", "REJECT"):
        raise DomainError("BAD_DECISION", 422, "decision must be APPROVE or REJECT")
    payload = {"cmd": "warehouse_respond", "hold_id": hold_id, "decision": decision}
    with pool.connection() as conn, conn.transaction():
        prev = _idem_begin(conn, ctx, idem_key, payload)
        if prev:
            return prev
        h = one(conn, "SELECT * FROM ops.holds WHERE hold_id = %s", hold_id)
        if not h:
            raise DomainError("UNKNOWN_HOLD", 404, "No such request")
        facility_scope(ctx, h["facility_id"], ("WAREHOUSE",))
        conn.execute("SELECT 1 FROM ops.shipments WHERE shipment_id = %s FOR UPDATE", (h["shipment_id"],))
        _lock_dock(conn, h["dock_id"])
        now = clock_now(conn)
        h = one(conn, "SELECT * FROM ops.holds WHERE hold_id = %s FOR UPDATE", hold_id)   # serialise with any expiry sweep
        _sweep(conn, now, shipment_id=h["shipment_id"])
        h = one(conn, "SELECT * FROM ops.holds WHERE hold_id = %s", hold_id)
        if h["state"] != "AWAITING_WAREHOUSE":
            # expired, or a duplicate/late callback: no state change, truthful answer
            code = "REQUEST_EXPIRED" if h["state"] == "EXPIRED" else "ALREADY_DECIDED"
            body = {"outcome": "NO_CHANGE", "code": code, "hold_state": h["state"],
                    "message": f"Request is {h['state'].lower()}; this response was not applied."}
            audit(conn, ctx, now, "warehouse_respond", "hold", hold_id, code, {"decision": decision})
            return _idem_end(conn, ctx, idem_key, payload, 409, body)
        if decision == "REJECT":
            conn.execute("UPDATE ops.holds SET state = 'REJECTED', decided_at = %s, decided_by = %s, decision_note = %s WHERE hold_id = %s",
                         (now, ctx.principal["principal_id"], note, hold_id))
            conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE hold_id = %s AND state = 'ACTIVE'", (hold_id,))
            outbox(conn, now, "REQUEST_REJECTED", h["facility_id"], h["shipment_id"], "DRIVER",
                   {"hold_id": hold_id, "text": "The warehouse could not accept that window. Your current booking is unchanged."}, f"REJECTED:{hold_id}")
            bump(conn, h["facility_id"])
            audit(conn, ctx, now, "warehouse_respond", "hold", hold_id, "REJECTED", {"note": note})
            return _idem_end(conn, ctx, idem_key, payload, 200, {"outcome": "REJECTED", "hold_id": hold_id})
        snap = Snapshot(conn, h["facility_id"], now)
        quote = one(conn, "SELECT * FROM ops.quotes WHERE quote_id = %s", h["quote_id"])
        v = snap.check(h["shipment_id"], h["dock_id"], h["service"].lower, Constraints.from_json(quote["constraints"]), ignore_hold_id=hold_id)
        if not v.committable:   # approval cannot make an infeasible window valid (decision 12)
            body = {"outcome": "NO_CHANGE", "code": "APPROVAL_CANNOT_OVERRIDE", "failing_rules": v.failing() + v.unresolved(),
                    "message": "Approval received but the window is no longer valid; a coordinator will follow up."}
            audit(conn, ctx, now, "warehouse_respond", "hold", hold_id, body["code"], body)
            return _idem_end(conn, ctx, idem_key, payload, 409, body)
        return _idem_end(conn, ctx, idem_key, payload, 200, _confirm(conn, ctx, now, h, snap))


def add_outage(pool, ctx: Ctx, dock_id: str, start: datetime, end: datetime, reason: str, idem_key: str | None) -> dict:
    """A new outage takes the dock lock, so no claim can commit through it; affected holds become STALE at once."""
    payload = {"cmd": "add_outage", "dock_id": dock_id, "start": start.isoformat(), "end": end.isoformat()}
    with pool.connection() as conn, conn.transaction():
        prev = _idem_begin(conn, ctx, idem_key, payload)
        if prev:
            return prev
        d = one(conn, "SELECT * FROM ops.docks WHERE dock_id = %s", dock_id)
        if not d:
            raise DomainError("UNKNOWN_DOCK", 404, "No such dock")
        facility_scope(ctx, d["facility_id"], ("COORDINATOR", "DEMO_ADMIN"))
        body = record_outage(conn, ctx, d, Range(start, end, "[)"), reason)
        return _idem_end(conn, ctx, idem_key, payload, 200, body)


def record_outage(conn, ctx: Ctx, d: dict, rng: Range, reason: str, kind: str = "BREAKDOWN", oid: str | None = None,
                  provenance: str = "RUNTIME") -> dict:
    """Shared by coordinators and the seed feed: record the outage under the dock lock, stale affected holds at once,
    flag affected bookings, bump the facility version and queue a facility batch."""
    if rng.upper <= rng.lower:
        raise DomainError("BAD_INTERVAL", 422, "Outage must end after it starts")
    dock_id = d["dock_id"]
    _lock_dock(conn, dock_id)
    now = clock_now(conn)
    oid = oid or f"OUT-RT-{uuid.uuid4().hex[:8]}"
    conn.execute("INSERT INTO ops.outages VALUES (%s,%s,%s,%s,%s,%s,%s)", (oid, dock_id, kind, rng, reason, now, provenance))
    stale = rows(conn, """UPDATE ops.holds SET state = 'STALE', decided_at = %s, decided_by = 'system:outage'
                          WHERE dock_id = %s AND state IN ('HELD','AWAITING_WAREHOUSE') AND service && %s RETURNING hold_id, shipment_id""",
                 now, dock_id, rng)
    for h in stale:
        conn.execute("UPDATE ops.claims SET state = 'RELEASED', released_at = now() WHERE hold_id = %s AND state = 'ACTIVE'", (h["hold_id"],))
        outbox(conn, now, "HOLD_STALE", d["facility_id"], h["shipment_id"], "DRIVER",
               {"hold_id": h["hold_id"], "text": f"{d['dock_code']} just became unavailable; please pick another window."}, f"STALE:{h['hold_id']}")
    at_risk = rows(conn, """UPDATE ops.appointments SET at_risk_reason = concat_ws('; ', at_risk_reason, %s::text)
                            WHERE dock_id = %s AND is_current AND status IN ('CONFIRMED','PENDING_CONFIRMATION') AND service && %s
                            RETURNING appointment_id""", f"outage {oid}", dock_id, rng)
    bump(conn, d["facility_id"])
    from app.worker import enqueue_batch
    enqueue_batch(conn, d["facility_id"], now, f"OUTAGE:{oid}")
    audit(conn, ctx, now, "add_outage", "dock", dock_id, "RECORDED",
          {"outage_id": oid, "stale_holds": [h["hold_id"] for h in stale], "at_risk": [a["appointment_id"] for a in at_risk]})
    return {"outage_id": oid, "stale_holds": [h["hold_id"] for h in stale], "at_risk_appointments": [a["appointment_id"] for a in at_risk]}


def advance_clock(pool, ctx: Ctx, minutes: int) -> dict:
    if ctx.principal["role"] != "DEMO_ADMIN":
        raise DomainError("FORBIDDEN", 403, "Demo admin only")
    if not 0 < minutes <= 24 * 60:
        raise DomainError("BAD_MINUTES", 422, "minutes must be 1..1440")
    with pool.connection() as conn, conn.transaction():
        if conn.execute("SELECT mode FROM ops.clock WHERE id = 1").fetchone()[0] == "LIVE":
            raise DomainError("LIVE_CLOCK", 409, "The live system runs on real time; the clock cannot be advanced")
        now = conn.execute("UPDATE ops.clock SET scenario_now = scenario_now + %s * interval '1 minute', updated_at = now() WHERE id = 1 RETURNING scenario_now",
                           (minutes,)).fetchone()[0]
        expired = _sweep(conn, now)
        audit(conn, ctx, now, "advance_clock", "clock", "1", "ADVANCED", {"minutes": minutes, "expired_holds": expired})
        return {"scenario_now": now.isoformat(), "local": now.astimezone(IST).strftime("%H:%M"), "expired_holds": expired}

"""HTTP entry point. Thin: authenticate, validate input shape, call the booking service, map errors."""
from __future__ import annotations

import os
import time
import uuid
from datetime import datetime

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
import logging

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import BaseModel, Field

from app import booking, scheduler
from app.auth import verify
from app.booking import Ctx, DomainError
from app.feasibility import Constraints
from app.settings import pg_kwargs, settings

app = FastAPI(title="SetuHaul driver exception desk", version="0.3.0")
SERVERLESS = os.environ.get("VERCEL") == "1" or os.environ.get("SETUHAUL_SERVERLESS") == "1"
pool = ConnectionPool(settings.database_url, min_size=0 if SERVERLESS else 2, max_size=4 if SERVERLESS else 20, open=SERVERLESS, timeout=8,
                      kwargs={"application_name": "setuhaul-api", **pg_kwargs(settings.database_url)})


@app.on_event("startup")
def _open() -> None:
    pool.open(wait=False)          # start even if the database is still waking up; requests get a 503 until it is back


@app.on_event("shutdown")
def _close() -> None:
    pool.close()


@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(PoolTimeout)
def _db_down(request: Request, exc: Exception):
    """Database paused or unreachable (e.g. a sleeping free-tier database): an honest, retryable 503, never a crash page.
    Nothing was written; commands are idempotent, so the client can simply retry."""
    logging.getLogger("setuhaul.db").warning("database unavailable: %s", type(exc).__name__)
    return JSONResponse(status_code=503, headers={"Retry-After": "5", "X-Request-Id": getattr(request.state, "cid", "")},
                        content={"code": "DB_UNAVAILABLE", "message": "The booking system is briefly unavailable. Nothing was changed — "
                                 "please try again in a moment.", "detail": {"retryable": True}})


@app.exception_handler(DomainError)
def _domain(request: Request, exc: DomainError):
    return JSONResponse(status_code=exc.http, content={"code": exc.code, "message": exc.message, "detail": exc.detail},
                        headers={"X-Request-Id": request.state.cid})


@app.middleware("http")
async def _correlation(request: Request, call_next):
    request.state.cid = request.headers.get("X-Request-Id") or uuid.uuid4().hex
    resp = await call_next(request)
    resp.headers["X-Request-Id"] = request.state.cid
    return resp


def ctx(request: Request, authorization: str | None) -> Ctx:
    with pool.connection() as conn:
        c = Ctx(verify(conn, authorization), request.state.cid)
    if c.principal["role"] == "REVIEWER" and request.method not in ("GET", "HEAD"):
        # one central rule, so no write path can be missed: reviewers never change anyone's cases
        raise DomainError("READ_ONLY", 403, "Reviewer accounts are read-only")
    return c


def reply(result: dict) -> JSONResponse:
    return JSONResponse(status_code=result["http"], content=result["body"])


class OptionsIn(BaseModel):
    earliest_start: datetime | None = None
    latest_finish: datetime | None = None
    latest_meaning: str = Field("UNKNOWN", pattern="^(GATE_OUT|UNLOAD_END|UNLOAD_START|UNKNOWN)$")
    limit: int = Field(3, ge=1, le=6)


class SelectIn(BaseModel):
    commit: bool = True


class EtaIn(BaseModel):
    eta_start: datetime
    eta_end: datetime | None = None
    precision: str = Field("POINT", pattern="^(POINT|RANGE)$")
    confidence: str = Field("MEDIUM", pattern="^(LOW|MEDIUM|HIGH)$")
    note: str = Field("", max_length=280)


class RespondIn(BaseModel):
    decision: str = Field(pattern="^(APPROVE|REJECT)$")
    note: str = Field("", max_length=280)


class OutageIn(BaseModel):
    dock_id: str = Field(max_length=40)
    start: datetime
    end: datetime
    reason: str = Field(max_length=200)


class ClockIn(BaseModel):
    minutes: int = Field(ge=1, le=1440)


@app.get("/api/health")
def health():
    with pool.connection() as conn:
        now = booking.clock_now(conn)
    return {"ok": True, "scenario_now": now.isoformat(), "env": settings.env}


@app.get("/api/me")
def me(request: Request, authorization: str | None = Header(None)):
    p = ctx(request, authorization).principal
    return {k: p[k] for k in ("principal_id", "role", "driver_id", "facility_id")}


_last_tick = 0.0


def maybe_tick() -> None:
    """Serverless hosts have no always-on worker: due work (outbox, batches, no-show flags, the seed feed) runs on
    ordinary requests, at most every 20 s per instance. The local server also has a background poller."""
    global _last_tick
    if SERVERLESS and time.monotonic() - _last_tick > 20:
        _last_tick = time.monotonic()
        from app import worker as _w
        _w.tick(pool)


def after_reply() -> None:
    """Local server: deliver notifications at once (tests rely on it). Serverless: the driver's request returns as soon as
    the reply is stored; due work runs on the throttled per-request tick instead (found in the hosted browser smoke:
    the reply was visible but the composer still said 'Sending…' while the full worker tick ran)."""
    if SERVERLESS:
        maybe_tick()
    else:
        worker.tick(pool)


@app.get("/api/driver/trips")
def trips(request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    maybe_tick()
    with pool.connection() as conn:
        return {"trips": booking.list_trips(conn, c)}


@app.get("/api/driver/trips/{sid}/status")
def trip_status(sid: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        return conversation.driver_trip_status(booking.status(conn, c, sid)) if c.principal["role"] == "DRIVER" else booking.status(conn, c, sid)


@app.post("/api/driver/trips/{sid}/eta")
def trip_eta(sid: str, body: EtaIn, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        return booking.record_eta(conn, c, sid, body.eta_start, body.eta_end, body.confidence, body.precision, body.note)


@app.post("/api/driver/trips/{sid}/options")
def trip_options(sid: str, body: OptionsIn, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    cons = Constraints(body.earliest_start, body.latest_finish, body.latest_meaning)
    with pool.connection() as conn:
        return booking.get_options(conn, c, sid, cons, body.limit)


@app.post("/api/driver/quotes/{quote_id}/select")
def select(quote_id: str, body: SelectIn, request: Request, authorization: str | None = Header(None),
           idempotency_key: str | None = Header(None), x_race_run: str | None = Header(None),
           x_race_client: str | None = Header(None), x_race_n: int | None = Header(None)):
    c = ctx(request, authorization)
    race = (x_race_run, x_race_client, x_race_n) if x_race_run and x_race_client and x_race_n else None
    return reply(booking.select_option(pool, c, quote_id, idempotency_key, body.commit, race))


@app.post("/api/driver/holds/{hold_id}/confirm")
def confirm(hold_id: str, request: Request, authorization: str | None = Header(None), idempotency_key: str | None = Header(None)):
    return reply(booking.confirm_hold(pool, ctx(request, authorization), hold_id, idempotency_key))


@app.post("/api/warehouse/holds/{hold_id}/respond")
def respond(hold_id: str, body: RespondIn, request: Request, authorization: str | None = Header(None),
            idempotency_key: str | None = Header(None)):
    return reply(booking.warehouse_respond(pool, ctx(request, authorization), hold_id, body.decision, idempotency_key, body.note))


@app.post("/api/coordinator/outages")
def outage(body: OutageIn, request: Request, authorization: str | None = Header(None), idempotency_key: str | None = Header(None)):
    return reply(booking.add_outage(pool, ctx(request, authorization), body.dock_id, body.start, body.end, body.reason, idempotency_key))


@app.get("/api/coordinator/facilities/{fid}/plan")
def plan(fid: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    booking.facility_scope(c, fid, ("COORDINATOR", "DEMO_ADMIN"))
    with pool.connection() as conn:
        return scheduler.compare(conn, fid)


@app.post("/api/demo/clock/advance")
def clock_advance(body: ClockIn, request: Request, authorization: str | None = Header(None)):
    out = booking.advance_clock(pool, ctx(request, authorization), body.minutes)
    from app import worker as _w
    out["worker"] = _w.tick(pool)
    return out


# ====================================================================== Milestone 3
import os  # noqa: E402
from pathlib import Path  # noqa: E402

from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from app import cases, conversation, worker  # noqa: E402
from app.booking import clock_now, one, rows  # noqa: E402
from app.feasibility import hm  # noqa: E402


@app.on_event("startup")
def _worker() -> None:
    if os.environ.get("SETUHAUL_WORKER", "1") == "1":
        worker.start_background(pool)


class TokenIn(BaseModel):
    principal_id: str = Field(max_length=60)


@app.get("/api/config")
def public_config():
    """Browser-safe configuration only (the publishable key is designed to be public)."""
    return {"auth_mode": "supabase" if settings.supabase_url else "dev", "supabase_url": settings.supabase_url,
            "supabase_publishable_key": settings.supabase_publishable_key, "dev_signin": settings.allow_dev_auth,
            "env": settings.env}


@app.get("/api/dev/identities")
def dev_identities():
    if settings.env == "prod" or not settings.allow_dev_auth:
        raise DomainError("NOT_FOUND", 404, "Not available")
    with pool.connection() as conn:
        return {"identities": rows(conn, """SELECT principal_id, role, driver_id, facility_id, label, provenance FROM ops.principals
                                            WHERE provenance = 'DEV_IDENTITY' AND (role <> 'DRIVER' OR driver_id IN
                                            ('DRV006','DRV015','DRV004','DRV001','DRV008','DRV013','DRV014','DRV012'))
                                            ORDER BY role, principal_id""")}


@app.post("/api/dev/token")
def dev_token(body: TokenIn):
    """Local/demo sign-in only. Hosted mode verifies Supabase-issued tokens."""
    if settings.env == "prod" or not settings.allow_dev_auth:
        raise DomainError("NOT_FOUND", 404, "Not available")
    from app.auth import mint_dev_token
    with pool.connection() as conn:
        if not one(conn, "SELECT 1 AS x FROM ops.principals WHERE principal_id = %s", body.principal_id):
            raise DomainError("FORBIDDEN", 403, "Unknown demo identity")
    return {"token": mint_dev_token(body.principal_id, 8 * 3600), "issuer": "setuhaul-local-dev"}


class StartIn(BaseModel):
    shipment_id: str | None = Field(None, max_length=40)


class MsgIn(BaseModel):
    text: str = Field(min_length=1, max_length=conversation.MAX_INPUT_CHARS)


class ActionIn(BaseModel):
    action: str = Field(pattern="^(show_options|choose|ask_coordinator|choose_trip)$")
    option_number: int | None = Field(None, ge=1, le=6)
    shipment_id: str | None = Field(None, max_length=20)


@app.post("/api/chat/conversations")
def chat_start(body: StartIn, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        return conversation.start(conn, c, body.shipment_id)


@app.get("/api/chat/conversations/{cid}")
def chat_view(cid: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    maybe_tick()
    with pool.connection() as conn:
        return conversation.view(conn, c, cid)


@app.post("/api/chat/conversations/{cid}/messages")
def chat_message(cid: str, body: MsgIn, request: Request, authorization: str | None = Header(None),
                 idempotency_key: str | None = Header(None)):
    out = conversation.handle_message(pool, ctx(request, authorization), cid, body.text, idempotency_key)
    after_reply()
    with pool.connection() as conn:
        return conversation.view(conn, ctx(request, authorization), out["conversation_id"])


@app.post("/api/chat/conversations/{cid}/actions")
def chat_action(cid: str, body: ActionIn, request: Request, authorization: str | None = Header(None),
                idempotency_key: str | None = Header(None)):
    c = ctx(request, authorization)
    out = conversation.structured_action(pool, c, cid, body.action, body.option_number, idempotency_key, shipment_id=body.shipment_id)
    after_reply()
    with pool.connection() as conn:     # the chat may have continued in the trip's existing conversation
        return conversation.view(conn, c, out["conversation_id"])


@app.get("/api/coordinator/facilities/{fid}/board")
def board(fid: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    booking.facility_scope(c, fid, ("COORDINATOR", "DEMO_ADMIN"))
    worker.tick(pool)                                    # on wake: process overdue jobs first
    with pool.connection() as conn:
        now = clock_now(conn)
        open_cases = rows(conn, """SELECT c.*, s.priority_code FROM ops.cases c JOIN ops.shipments s USING (shipment_id)
                                   WHERE c.facility_id = %s AND c.status <> 'RESOLVED' ORDER BY c.due_at""", fid)
        at_risk = rows(conn, """SELECT a.appointment_id, a.shipment_id, d.dock_code, a.at_risk_reason, a.quarantine_reason, s.priority_code,
                                to_char(lower(a.service) AT TIME ZONE 'Asia/Kolkata','HH24:MI') AS start_local
                                FROM ops.appointments a JOIN ops.docks d USING (dock_id) JOIN ops.shipments s USING (shipment_id)
                                WHERE a.facility_id = %s AND a.is_current AND a.status IN ('CONFIRMED','PENDING_CONFIRMATION','IN_PROGRESS')
                                AND (a.at_risk_reason IS NOT NULL OR a.quarantine_reason IS NOT NULL) AND upper(a.service) > %s
                                AND NOT EXISTS (SELECT 1 FROM ops.cases k WHERE k.shipment_id = a.shipment_id AND k.status <> 'RESOLVED')
                                ORDER BY lower(a.service)""", fid, now)
        awaiting = rows(conn, """SELECT h.hold_id, h.shipment_id, d.dock_code, h.expires_at,
                                 to_char(lower(h.service) AT TIME ZONE 'Asia/Kolkata','HH24:MI') AS start_local FROM ops.holds h
                                 JOIN ops.docks d USING (dock_id) WHERE h.facility_id = %s AND h.state = 'AWAITING_WAREHOUSE' AND h.expires_at > %s""", fid, now)
        docks = rows(conn, "SELECT dock_id, dock_code, dock_type, max_vehicle_weight_kg FROM ops.docks WHERE facility_id = %s ORDER BY dock_code", fid)
        claims = rows(conn, """SELECT c.dock_id, c.kind, c.state, c.shipment_id, c.appointment_id, c.hold_id, s.priority_code,
                               s.order_reference, dr.display_name AS driver_name, s.required_dock_type, s.load_weight_kg,
                               a.status AS appt_status, a.at_risk_reason, h.state AS hold_state, lower(c.during) AS s, upper(c.during) AS e
                               FROM ops.claims c LEFT JOIN ops.shipments s USING (shipment_id) LEFT JOIN ops.drivers dr ON dr.driver_id = s.driver_id
                               LEFT JOIN ops.appointments a ON a.appointment_id = c.appointment_id LEFT JOIN ops.holds h ON h.hold_id = c.hold_id
                               WHERE c.facility_id = %s AND c.state IN ('ACTIVE','QUARANTINED')""", fid)
        outs = rows(conn, """SELECT o.dock_id, o.outage_id, o.kind, o.reason, lower(o.during) AS s, upper(o.during) AS e FROM ops.outages o
                             JOIN ops.docks d USING (dock_id) WHERE d.facility_id = %s""", fid)
        inprog = rows(conn, """SELECT k.actual_dock_id AS dock_id, k.shipment_id, k.dock_in_ts AS s FROM ops.checkins k
                               WHERE k.facility_id = %s AND k.dock_in_ts IS NOT NULL AND k.unload_end_ts IS NULL""", fid)
        last = rows(conn, "SELECT result, to_char(window_start AT TIME ZONE 'Asia/Kolkata','HH24:MI') w FROM ops.batch_runs WHERE facility_id = %s ORDER BY batch_id DESC LIMIT 1", fid)
        proposals = []
        if last:
            for j in last[0]["result"]["priority_ageing"]["jobs"]:
                if j.get("outcome") == "PROPOSED":
                    proposals.append({"shipment_id": j["shipment_id"], "dock": j["dock"], "local": j["local"], "reason_codes": j["reason_codes"]})
        ser = lambda x: {**x, **{k: hm(x[k]) for k in ("s", "e") if k in x and x[k]},  # noqa: E731
                         **{f"{k}_at": x[k].isoformat() for k in ("s", "e") if k in x and x[k]}}
        return {"facility_id": fid, "now_local": hm(now), "now": now.isoformat(),
                "clock_mode": conn.execute("SELECT mode FROM ops.clock WHERE id = 1").fetchone()[0],
                "needs_decision": [{"kind": "CASE", "case_id": k["case_id"], "shipment_id": k["shipment_id"], "priority": k["priority_code"],
                                    "trigger": k["trigger"], "status": k["status"], "owner": k["owner_principal"], "due_local": hm(k["due_at"]),
                                    "overdue": k["due_at"] < now, "notification": k["notification_status"], "reason": k["reason"]} for k in open_cases]
                + [{"kind": "AWAITING_WAREHOUSE", "hold_id": h["hold_id"], "shipment_id": h["shipment_id"], "dock": h["dock_code"],
                    "start_local": h["start_local"], "expires_local": hm(h["expires_at"])} for h in awaiting]
                + [{"kind": "AT_RISK", **a} for a in at_risk],
                "docks": docks, "claims": [ser(x) for x in claims], "outages": [ser(x) for x in outs],
                "in_progress": [ser(x) for x in inprog], "proposals": proposals, "slots": tower.slot_grid(conn, fid, now),
                "proposals_window": last[0]["w"] if last else None, "ops": worker.ops_status(conn)}


@app.get("/api/coordinator/cases/{case_id}")
def case_detail(case_id: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        d = cases.case_detail(conn, c, case_id)
        if d["case"]["conversation_id"]:
            d["conversation"] = conversation.view(conn, c, d["case"]["conversation_id"])["turns"]
        return d


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


@app.post("/api/coordinator/cases/{case_id}/take-over")
def case_take(case_id: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        out = cases.take_over(conn, c, case_id)
    worker.tick(pool)
    return out


@app.post("/api/coordinator/cases/{case_id}/message")
def case_msg(case_id: str, body: TextIn, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        out = cases.message_driver(conn, c, case_id, body.text)
    worker.tick(pool)
    return out


@app.post("/api/coordinator/cases/{case_id}/resolve")
def case_resolve(case_id: str, body: TextIn, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        out = cases.resolve(conn, c, case_id, body.text)
    worker.tick(pool)
    return out


@app.post("/api/coordinator/cases/{case_id}/confirm-no-show")
def case_confirm_no_show(case_id: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        out = cases.confirm_no_show(conn, c, case_id)
    worker.tick(pool)
    return out


# ====================================================================== Workbench pages (Control Tower, Escalations, Scheduler, Phases)
from app import tower  # noqa: E402


class SlotCheckIn(BaseModel):
    shipment_id: str = Field(min_length=3, max_length=40)


@app.post("/api/coordinator/facilities/{fid}/slots/{slot_id}/check")
def slot_check(fid: str, slot_id: str, body: SlotCheckIn, request: Request, authorization: str | None = Header(None)):
    """Feasibility of one shipment in one window (same check the commit uses). A pass returns a quote to book."""
    c = ctx(request, authorization)
    booking.facility_scope(c, fid, ("COORDINATOR", "DEMO_ADMIN"))
    with pool.connection() as conn:
        return tower.check_slot(conn, c, fid, slot_id, body.shipment_id.strip().upper())


@app.get("/api/coordinator/facilities/{fid}/cases")
def cases_index(fid: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    booking.facility_scope(c, fid, ("COORDINATOR", "DEMO_ADMIN"))
    maybe_tick()
    with pool.connection() as conn:
        return {"cases": tower.cases_list(conn, fid, clock_now(conn))}


@app.get("/api/coordinator/facilities/{fid}/integrity")
def integrity(fid: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    booking.facility_scope(c, fid, ("COORDINATOR", "DEMO_ADMIN"))
    with pool.connection() as conn:
        return tower.integrity(conn, fid)


def _staff(request: Request, authorization: str | None):
    c = ctx(request, authorization)
    if c.principal["role"] not in ("COORDINATOR", "DEMO_ADMIN", "REVIEWER"):
        raise DomainError("FORBIDDEN", 403, "Coordinator only")
    return c


@app.get("/api/coordinator/docs")
def docs_index(request: Request, authorization: str | None = Header(None)):
    _staff(request, authorization)
    return {"docs": tower.doc_index()}


@app.get("/api/coordinator/docs/{key}")
def docs_read(key: str, request: Request, authorization: str | None = Header(None)):
    _staff(request, authorization)
    return tower.doc(key)


# ====================================================================== Live operation: add and manage data
from datetime import time as _time  # noqa: E402

from app import admin, live  # noqa: E402


class DriverIn(BaseModel):
    display_name: str = Field(min_length=2, max_length=80)
    phone: str = Field(min_length=6, max_length=20)
    carrier_id: str | None = Field(None, max_length=20)
    email: str | None = Field(None, max_length=120)


class DriverPatch(BaseModel):
    display_name: str | None = Field(None, max_length=80)
    phone: str | None = Field(None, max_length=20)
    email: str | None = Field(None, max_length=120)
    active: bool | None = None


class VehicleIn(BaseModel):
    registration: str = Field(min_length=4, max_length=15)
    vehicle_type: str = Field(min_length=2, max_length=30)
    max_gvw_kg: int | None = Field(None, ge=1000, le=60000)
    refrigerated: bool = False
    carrier_id: str | None = Field(None, max_length=20)


class ShipmentIn(BaseModel):
    driver_id: str = Field(max_length=20)
    vehicle_id: str = Field(max_length=20)
    destination_facility_id: str = Field(max_length=20)
    load_weight_kg: int = Field(ge=100, le=45000)
    expected_unload_min: int = Field(ge=15, le=240)
    planned_arrival: datetime
    priority_code: str = Field("NORMAL", pattern="^(CRITICAL|HIGH|NORMAL|LOW)$")
    required_dock_type: str | None = Field(None, pattern="^(STANDARD|REEFER|HEAVY)$")
    temperature_control_required: bool = False
    verified_gvw_kg: int | None = Field(None, ge=1000, le=60000)
    order_reference: str | None = Field(None, max_length=30)
    departed: bool = False


class CancelIn(BaseModel):
    reason: str = Field(min_length=3, max_length=200)


class CheckinIn(BaseModel):
    step: str = Field(pattern="^(GATE_IN|DOCK_IN|UNLOAD_START|UNLOAD_END|GATE_OUT)$")
    dock_id: str | None = Field(None, max_length=40)


class DockIn(BaseModel):
    dock_code: str = Field(min_length=1, max_length=8)
    dock_type: str = Field(pattern="^(STANDARD|REEFER|HEAVY)$")
    refrigerated: bool = False
    max_vehicle_weight_kg: int = Field(ge=1000, le=80000)


class HoursIn(BaseModel):
    first_slot: _time
    last_slot_start: _time
    slot_minutes: int = Field(ge=15, le=240)


class OutageIn2(BaseModel):
    dock_id: str = Field(max_length=40)
    start: datetime
    end: datetime
    reason: str = Field(min_length=3, max_length=200)
    kind: str = Field("BREAKDOWN", pattern="^(BREAKDOWN|MAINTENANCE|CAPACITY_REDUCTION)$")


def _with_conn(request, authorization, fn, *args):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        return fn(conn, c, *args)


@app.get("/api/admin/drivers")
def drivers_list(request: Request, authorization: str | None = Header(None)):
    return {"drivers": _with_conn(request, authorization, admin.list_drivers)}


@app.post("/api/admin/drivers")
def drivers_create(body: DriverIn, request: Request, authorization: str | None = Header(None)):
    return _with_conn(request, authorization, admin.create_driver, body.display_name, body.phone, body.carrier_id, body.email)


@app.patch("/api/admin/drivers/{driver_id}")
def drivers_update(driver_id: str, body: DriverPatch, request: Request, authorization: str | None = Header(None)):
    return _with_conn(request, authorization, admin.update_driver, driver_id, body.model_dump(exclude_none=True))


@app.get("/api/admin/vehicles")
def vehicles_list(request: Request, authorization: str | None = Header(None)):
    return {"vehicles": _with_conn(request, authorization, admin.list_vehicles)}


@app.post("/api/admin/vehicles")
def vehicles_create(body: VehicleIn, request: Request, authorization: str | None = Header(None)):
    return _with_conn(request, authorization, admin.create_vehicle, body.registration, body.vehicle_type, body.max_gvw_kg,
                      body.refrigerated, body.carrier_id)


@app.get("/api/admin/facilities/{fid}/shipments")
def shipments_list(fid: str, request: Request, authorization: str | None = Header(None)):
    return {"shipments": _with_conn(request, authorization, admin.list_shipments, fid)}


@app.post("/api/admin/shipments")
def shipments_create(body: ShipmentIn, request: Request, authorization: str | None = Header(None)):
    return _with_conn(request, authorization, admin.create_shipment, body.model_dump())


@app.post("/api/admin/shipments/{sid}/cancel")
def shipments_cancel(sid: str, body: CancelIn, request: Request, authorization: str | None = Header(None)):
    return _with_conn(request, authorization, admin.cancel_shipment, sid, body.reason)


@app.post("/api/admin/shipments/{sid}/checkin")
def shipments_checkin(sid: str, body: CheckinIn, request: Request, authorization: str | None = Header(None)):
    out = _with_conn(request, authorization, admin.checkin, sid, body.step, body.dock_id)
    worker.tick(pool)
    return out


@app.get("/api/admin/facilities/{fid}/setup")
def facility_setup(fid: str, request: Request, authorization: str | None = Header(None)):
    return _with_conn(request, authorization, admin.facility_setup, fid)


@app.post("/api/admin/facilities/{fid}/docks")
def docks_create(fid: str, body: DockIn, request: Request, authorization: str | None = Header(None)):
    return _with_conn(request, authorization, admin.create_dock, fid, body.dock_code, body.dock_type, body.refrigerated,
                      body.max_vehicle_weight_kg)


@app.put("/api/admin/facilities/{fid}/hours")
def hours_update(fid: str, body: HoursIn, request: Request, authorization: str | None = Header(None)):
    return _with_conn(request, authorization, admin.update_hours, fid, body.first_slot, body.last_slot_start, body.slot_minutes)


@app.post("/api/admin/outages")
def outages_create(body: OutageIn2, request: Request, authorization: str | None = Header(None)):
    out = _with_conn(request, authorization, admin.outage, body.dock_id, body.start, body.end, body.reason, body.kind)
    worker.tick(pool)
    return out


@app.post("/api/admin/base/reload")
def base_reload(request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    if c.principal["role"] != "DEMO_ADMIN":
        raise DomainError("FORBIDDEN", 403, "Admin only")
    return live.reload_day()


@app.get("/api/cron/daily")
def cron_daily(authorization: str | None = Header(None)):
    """Vercel Cron (daily): reload the base data (and, hosted, the presentation cast) for the new day. Protected by CRON_SECRET."""
    secret = os.environ.get("CRON_SECRET")
    if not secret or authorization != f"Bearer {secret}":
        raise DomainError("FORBIDDEN", 403, "Cron only")
    return live.reload_day()


@app.get("/api/coordinator/facilities/{fid}/conversations")
def staff_conversations(fid: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    maybe_tick()
    with pool.connection() as conn:
        return {"conversations": conversation.staff_list(conn, c, fid)}


@app.get("/api/coordinator/conversations/{cid}")
def staff_conversation(cid: str, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    with pool.connection() as conn:
        return conversation.staff_view(conn, c, cid)


@app.get("/api/coordinator/ops-status")
def ops_status(request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    if c.principal["role"] not in ("COORDINATOR", "DEMO_ADMIN", "REVIEWER"):
        raise DomainError("FORBIDDEN", 403, "Coordinator only")
    worker.tick(pool)
    with pool.connection() as conn:
        return worker.ops_status(conn)


@app.get("/api/warehouse/inbox")
def wh_inbox(request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    if c.principal["role"] != "WAREHOUSE":
        raise DomainError("FORBIDDEN", 403, "Warehouse sandbox only")
    fid = c.principal["facility_id"]
    worker.tick(pool)
    with pool.connection() as conn:
        now = clock_now(conn)
        items = rows(conn, """SELECT h.hold_id, h.shipment_id, d.dock_code, h.state, h.expires_at, h.decided_by,
                              to_char(lower(h.service) AT TIME ZONE 'Asia/Kolkata','HH24:MI') || '–' ||
                              to_char(upper(h.service) AT TIME ZONE 'Asia/Kolkata','HH24:MI') AS local,
                              o.state AS delivery_state, o.outbox_id
                              FROM ops.holds h JOIN ops.docks d USING (dock_id)
                              LEFT JOIN ops.outbox o ON o.dedupe_key = 'REQUEST:' || h.hold_id
                              WHERE h.facility_id = %s AND h.state IN ('AWAITING_WAREHOUSE','CONFIRMED','REJECTED','EXPIRED')
                                AND o.outbox_id IS NOT NULL ORDER BY h.created_scenario DESC LIMIT 20""", fid)
        for i in items:
            i["effective_state"] = "EXPIRED" if i["state"] == "AWAITING_WAREHOUSE" and i["expires_at"] <= now else i["state"]
            i["respond_by_local"] = hm(i.pop("expires_at"))
        return {"facility_id": fid, "now_local": hm(now), "label": "SIMULATED warehouse inbox (sandbox; no real e-mail is sent)", "items": items}


@app.post("/api/warehouse/requests/{hold_id}/simulate-delivery-failure")
def wh_fail(hold_id: str, request: Request, authorization: str | None = Header(None)):
    """Sandbox control: the request e-mail bounced. A failed delivery is never treated as notification."""
    c = ctx(request, authorization)
    with pool.connection() as conn:
        with conn.transaction():
            h = one(conn, "SELECT * FROM ops.holds WHERE hold_id = %s", hold_id)
            if not h:
                raise DomainError("UNKNOWN_HOLD", 404, "No such request")
            booking.facility_scope(c, h["facility_id"], ("WAREHOUSE", "DEMO_ADMIN"))
            now = clock_now(conn)
            conn.execute("UPDATE ops.outbox SET state = 'FAILED', last_error = 'SIMULATED bounce' WHERE dedupe_key = %s", (f"REQUEST:{hold_id}",))
            conv = one(conn, "SELECT conversation_id FROM ops.conversations WHERE shipment_id = %s ORDER BY updated_at DESC LIMIT 1", h["shipment_id"])
            case = cases.open_case(conn, c, h["shipment_id"], conv and conv["conversation_id"], "WAREHOUSE_UNREACHABLE",
                                   "warehouse request e-mail failed (simulated)", {"hold_id": hold_id})
            booking.outbox(conn, now, "OPERATIONS_MESSAGE", h["facility_id"], h["shipment_id"], "DRIVER",
                           {"text": f"We couldn't reach the warehouse about your requested window. A coordinator is following up (case {case['case_id']}). Your current booking is unchanged."},
                           f"BOUNCE:{hold_id}")
            booking.audit(conn, c, now, "simulate_delivery_failure", "hold", hold_id, "FAILED", {"case_id": case["case_id"]})
    worker.tick(pool)
    return {"failed": True, "case_id": case["case_id"]}


class ResetIn(BaseModel):
    fixture: str = Field("morning", pattern="^(morning|msg001|batch0955|evening)$")


@app.post("/api/demo/reset")
def demo_reset(body: ResetIn, request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    if c.principal["role"] != "DEMO_ADMIN" or os.environ.get("SETUHAUL_ENABLE_DEMO_RESET") != "1":
        raise DomainError("FORBIDDEN", 403, "Demo reset is disabled")
    from app import fixture
    clock = fixture.build(body.fixture)
    return {"fixture": body.fixture, "clock_local": hm(clock)}


@app.post("/api/demo/tick")
def demo_tick(request: Request, authorization: str | None = Header(None)):
    c = ctx(request, authorization)
    if c.principal["role"] not in ("DEMO_ADMIN", "COORDINATOR"):
        raise DomainError("FORBIDDEN", 403, "Not allowed")
    return worker.tick(pool)


_WEB = Path(__file__).resolve().parent.parent / "web" / "dist"
if _WEB.exists():
    app.mount("/assets", StaticFiles(directory=_WEB / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise DomainError("NOT_FOUND", 404, "Not found")
        return FileResponse(_WEB / "index.html", headers={"Cache-Control": "no-cache"})

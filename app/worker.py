"""Durable job runner: facility batches, outbox delivery (sandbox channels), case escalation routing.

Safe to repeat and to crash: jobs and outbox rows are claimed with FOR UPDATE SKIP LOCKED, every effect is
keyed (batch_runs UNIQUE (facility, window), chat_turns idem_key 'outbox:<id>'), and state moves only forward.
On a sleeping free host there is no always-on process: tick() runs on clock advance, on coordinator reads
("on wake") and from an optional background thread. Hold expiry never depends on the worker; it is enforced
by timestamp at read/commit time.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from app import cases, scheduler
from app.booking import clock_now, rows
from app.feasibility import hm

BATCH_MINUTES = 5


def window_end(now: datetime) -> datetime:
    base = now.replace(second=0, microsecond=0)
    return base + timedelta(minutes=BATCH_MINUTES - base.minute % BATCH_MINUTES)


def enqueue_batch(conn, facility_id: str, now: datetime, event: str) -> None:
    """Called in the same transaction as the triggering event (ETA revision, check-in, conflict)."""
    run_at = window_end(now)
    conn.execute("""INSERT INTO ops.jobs (kind, facility_id, run_at, payload, dedupe_key)
                    VALUES ('FACILITY_BATCH', %s, %s, %s, %s)
                    ON CONFLICT (dedupe_key) DO UPDATE SET payload = jsonb_set(ops.jobs.payload, '{events}',
                        (ops.jobs.payload->'events') || to_jsonb(%s::text))""",
                 (facility_id, run_at, Jsonb({"events": [event]}), f"BATCH:{facility_id}:{run_at.isoformat()}", event))


def _run_batch(conn, job: dict, now: datetime) -> None:
    result = scheduler.compare(conn, job["facility_id"])
    conn.execute("""INSERT INTO ops.batch_runs (facility_id, window_start, ran_at_scenario, trigger_events, result)
                    VALUES (%s,%s,%s,%s,%s) ON CONFLICT (facility_id, window_start) DO NOTHING""",
                 (job["facility_id"], job["run_at"] - timedelta(minutes=BATCH_MINUTES), now,
                  len(job["payload"].get("events", [])), Jsonb(result)))


def _deliver_outbox(conn, now: datetime, limit: int = 50) -> int:
    n = 0
    for o in rows(conn, """SELECT * FROM ops.outbox WHERE state = 'PENDING' ORDER BY outbox_id LIMIT %s FOR UPDATE SKIP LOCKED""", limit):
        n += 1
        if o["recipient_kind"] == "DRIVER":
            conv = rows(conn, """SELECT conversation_id FROM ops.conversations WHERE shipment_id = %s
                                 ORDER BY (status = 'CLOSED'), updated_at DESC LIMIT 1""", o["shipment_id"])
            if conv:
                text = o["payload"].get("text", "")
                role = "OPERATIONS" if o["kind"] == "OPERATIONS_MESSAGE" else "SYSTEM"
                conn.execute("""INSERT INTO ops.chat_turns (conversation_id, role, text_raw, text_redacted, mode, idem_key, scenario_ts)
                                VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                             (conv[0]["conversation_id"], role, text, text, "HUMAN" if role == "OPERATIONS" else "TEMPLATE",
                              f"outbox:{o['outbox_id']}", now))
                conn.execute("UPDATE ops.outbox SET state = 'DELIVERED', delivered_at = now(), recipient_ref = %s WHERE outbox_id = %s",
                             (f"chat:{conv[0]['conversation_id']}", o["outbox_id"]))
            else:
                conn.execute("UPDATE ops.outbox SET state = 'DELIVERED', delivered_at = now(), recipient_ref = 'sms-sandbox' WHERE outbox_id = %s",
                             (o["outbox_id"],))
        elif o["recipient_kind"] == "WAREHOUSE_SANDBOX":
            conn.execute("UPDATE ops.outbox SET state = 'DELIVERED', delivered_at = now(), recipient_ref = 'warehouse-sandbox-inbox' WHERE outbox_id = %s",
                         (o["outbox_id"],))
        elif o["recipient_kind"] == "FACILITY_CONTACT":
            _route_escalation(conn, o)
    return n


def _route_escalation(conn, o: dict) -> None:
    """Walk the facility contact chain. A contact without e-mail is a failed delivery, not a notification."""
    chain = rows(conn, """SELECT * FROM ops.contacts WHERE facility_id = %s AND escalation_order < 9 ORDER BY escalation_order""",
                 o["facility_id"])
    if o["payload"].get("night"):
        night_rank = {"NIGHT_SHIFT_COORDINATOR": 0, "SHIFT_MANAGER": 1, "WAREHOUSE_COORDINATOR": 2}   # assumption, docs/06
        chain.sort(key=lambda c: (night_rank.get(c["contact_role"], 5), c["escalation_order"]))
    log, delivered = [], None
    if o["payload"].get("night") and not any(c["contact_role"] == "NIGHT_SHIFT_COORDINATOR" for c in chain):
        log.append("NIGHT_SHIFT_COORDINATOR: FAILED (no such contact at this facility)")
    for c in chain:
        if c["has_email"]:
            delivered = c
            log.append(f"{c['contact_role']} ({c['contact_id']}): DELIVERED to sandbox inbox")
            break
        log.append(f"{c['contact_role']} ({c['contact_id']}): FAILED (no e-mail on record)")
    status = ("; ".join(log)) if delivered else ("; ".join(log) or "no contacts") + " — NOT NOTIFIED"
    conn.execute("UPDATE ops.outbox SET state = %s, delivered_at = now(), recipient_ref = %s, last_error = %s WHERE outbox_id = %s",
                 ("DELIVERED" if delivered else "FAILED", delivered and delivered["contact_id"], None if delivered else status, o["outbox_id"]))
    conn.execute("UPDATE ops.cases SET notification_status = %s WHERE case_id = %s", (status, o["payload"]["case_id"]))


def tick(pool, now: datetime | None = None) -> dict:
    """Process everything due at the scenario clock. Idempotent; safe to call from several places."""
    done = {"batches": 0, "outbox": 0, "failed": 0, "no_show_flags": 0}
    from app import live
    done["live"] = live.maintain()
    with pool.connection() as conn:
        with conn.transaction():
            now = now or clock_now(conn)
            jobs = rows(conn, """SELECT * FROM ops.jobs WHERE state = 'PENDING' AND run_at <= %s ORDER BY run_at
                                 LIMIT 20 FOR UPDATE SKIP LOCKED""", now)
        for j in jobs:
            try:
                with conn.transaction():
                    if j["kind"] == "FACILITY_BATCH":
                        _run_batch(conn, j, now)
                        done["batches"] += 1
                    conn.execute("UPDATE ops.jobs SET state = 'DONE', attempts = attempts + 1, finished_at = now() WHERE job_id = %s", (j["job_id"],))
            except Exception as exc:  # recorded, retried up to 3 times, then FAILED and visible
                with conn.transaction():
                    conn.execute("""UPDATE ops.jobs SET attempts = attempts + 1, last_error = %s,
                                    state = CASE WHEN attempts + 1 >= 3 THEN 'FAILED' ELSE 'PENDING' END WHERE job_id = %s""",
                                 (str(exc)[:300], j["job_id"]))
                done["failed"] += 1
        with conn.transaction():
            done["no_show_flags"] = len(cases.flag_no_shows(conn, now))
        with conn.transaction():
            done["nudges"] = cases.nudge_silent_drivers(conn, now)
        with conn.transaction():
            done["outbox"] = _deliver_outbox(conn, now)
    return done


def ops_status(conn) -> dict:
    now = clock_now(conn)
    last = rows(conn, """SELECT facility_id, window_start, ran_at_scenario, ran_at_wall, trigger_events FROM ops.batch_runs
                         ORDER BY ran_at_wall DESC LIMIT 1""")
    pend = rows(conn, "SELECT count(*) n, min(run_at) oldest FROM ops.jobs WHERE state = 'PENDING'")[0]
    failed = rows(conn, "SELECT job_id, kind, last_error FROM ops.jobs WHERE state = 'FAILED' ORDER BY job_id DESC LIMIT 5")
    out_p = rows(conn, "SELECT count(*) n FROM ops.outbox WHERE state = 'PENDING'")[0]["n"]
    out_f = rows(conn, "SELECT count(*) n FROM ops.outbox WHERE state = 'FAILED'")[0]["n"]
    return {"scenario_now": now.isoformat(), "local": hm(now),
            "last_batch": ({**last[0], "window_start": hm(last[0]["window_start"]), "ran_at_scenario": hm(last[0]["ran_at_scenario"]),
                            "ran_at_wall": last[0]["ran_at_wall"].isoformat()} if last else None),
            "pending_jobs": pend["n"], "oldest_pending_due": hm(pend["oldest"]) if pend["oldest"] else None,
            "overdue_min": round((now - pend["oldest"]).total_seconds() / 60) if pend["oldest"] and pend["oldest"] < now else 0,
            "failed_jobs": failed, "outbox_pending": out_p, "outbox_failed": out_f,
            "note": "Free-host mode: jobs run on clock advance, on coordinator reads and from a light poller; "
                    "continuous production delivery needs an always-on worker."}


def start_background(pool, interval_s: float = 2.0) -> threading.Thread:
    def loop():
        while True:
            try:
                tick(pool)
            except Exception:
                pass
            time.sleep(interval_s)
    t = threading.Thread(target=loop, name="setuhaul-worker", daemon=True)
    t.start()
    return t

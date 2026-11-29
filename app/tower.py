"""Read models and one command for the coordinator workbench pages (Control Tower, Escalations, Scheduler, Phases).

Nothing here decides feasibility or books: the slot check calls the same `Snapshot.check` the booking service commits
with, and a feasible check only creates a quote; booking it goes through `/api/driver/quotes/{id}/select`.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from psycopg.types.json import Jsonb
from psycopg.types.range import Range

from app.booking import DomainError, audit, clock_now, day_label, driver_shipment, rows, slot_view
from app.feasibility import IST, Constraints, Snapshot, hm

ROOT = Path(__file__).resolve().parent.parent

# The same invariants every test asserts after it runs (tests/conftest.py imports these).
INVARIANTS = {
    "overlapping_active_claims": """SELECT a.claim_id, b.claim_id FROM ops.claims a JOIN ops.claims b
        ON a.dock_id = b.dock_id AND a.claim_id < b.claim_id AND a.during && b.during
        WHERE a.state = 'ACTIVE' AND b.state = 'ACTIVE'""",
    "shipments_with_multiple_current_active": """SELECT shipment_id, count(*) FROM ops.appointments
        WHERE is_current AND status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') GROUP BY 1 HAVING count(*) > 1""",
    "active_claims_without_live_owner": """SELECT c.claim_id FROM ops.claims c
        LEFT JOIN ops.appointments a ON a.appointment_id = c.appointment_id
        LEFT JOIN ops.holds h ON h.hold_id = c.hold_id
        WHERE c.state = 'ACTIVE' AND NOT (
          (c.kind = 'APPOINTMENT' AND a.status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') AND a.is_current)
          OR (c.kind = 'HOLD' AND h.state IN ('HELD','AWAITING_WAREHOUSE')))""",
    "live_appointment_without_claim": """SELECT a.appointment_id FROM ops.appointments a
        WHERE a.provenance IN ('RUNTIME') AND a.is_current AND a.status = 'CONFIRMED'
          AND NOT EXISTS (SELECT 1 FROM ops.claims c WHERE c.appointment_id = a.appointment_id AND c.state = 'ACTIVE')""",
}

INVARIANT_TEXT = {
    "overlapping_active_claims": "No two active dock claims overlap on the same dock",
    "shipments_with_multiple_current_active": "No shipment has more than one current booking",
    "active_claims_without_live_owner": "Every active claim belongs to a live booking or hold",
    "live_appointment_without_claim": "Every confirmed runtime booking holds its dock time",
}

DOCS = {
    "problem": ("01_problem_definition.md", "Problem definition & data audit"),
    "manual": ("02_manual_process.md", "Manual process today"),
    "decisions": ("03_decision_register.md", "Decision register (13 decisions)"),
    "booking": ("05_booking_core.md", "Booking core & scheduler"),
    "evaluation": ("10_evaluation.md", "Evaluation & metrics"),
    "readout": ("11_client_readout.md", "Client readout"),
    "architecture": ("architecture.md", "Architecture"),
}


def _local_day_bounds(now: datetime) -> tuple[datetime, datetime]:
    d0 = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    return d0, d0 + timedelta(days=1)


def slot_grid(conn, fid: str, now: datetime) -> list[dict]:
    """Today's published windows (facility local day) — the cells of the Control Tower grid."""
    lo, hi = _local_day_bounds(now)
    return [{"slot_id": s["slot_id"], "dock_id": s["dock_id"], "s": hm(s["starts_at"]), "e": hm(s["ends_at"]),
             "s_at": s["starts_at"].isoformat(), "e_at": s["ends_at"].isoformat(),
             "status": s["slot_status"], "block_reason": s["block_reason"], "past": s["ends_at"] <= now}
            for s in rows(conn, """SELECT slot_id, dock_id, starts_at, ends_at, slot_status, block_reason FROM ops.slots
                                   WHERE facility_id = %s AND starts_at >= %s AND starts_at < %s ORDER BY starts_at""", fid, lo, hi)]


def check_slot(conn, ctx, fid: str, slot_id: str, sid: str) -> dict:
    """Run the booking feasibility check for one shipment in one published window. If it passes, issue a quote
    (zero capacity used) that the coordinator can book through the normal select endpoint."""
    with conn.transaction():
        s = driver_shipment(conn, ctx, sid)                       # scope: coordinators act only for their facility
        if s["destination_facility_id"] != fid:
            raise DomainError("WRONG_FACILITY", 409, f"{sid} is going to {s['destination_facility_id']}, not {fid}")
        slot = rows(conn, "SELECT * FROM ops.slots WHERE slot_id = %s AND facility_id = %s", slot_id, fid)
        if not slot:
            raise DomainError("NOT_FOUND", 404, "No such window at this facility")
        now = clock_now(conn)
        snap = Snapshot(conn, fid, now)
        v = snap.check(sid, slot[0]["dock_id"], slot[0]["starts_at"])
        out = {"shipment_id": sid, "slot_id": slot_id, "dock": v.dock_code, "local": f"{hm(v.start)}–{hm(v.end)}",
               "day": day_label(v.start, now), "checked_at": now.isoformat(), "showable": v.showable,
               "committable": v.committable, "rules": [r.__dict__ for r in v.rules], "quote_id": None}
        if v.showable:
            qid = f"Q-{uuid.uuid4().hex[:12]}"
            conn.execute("INSERT INTO ops.quotes VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())",
                         (qid, sid, fid, v.dock_id, v.slot_id, Range(v.start, v.end, "[)"), now, snap.version,
                          Jsonb(Constraints().to_json()), Jsonb(v.to_json()), ctx.principal["principal_id"]))
            out["quote_id"] = qid
            out.update(slot_view(v))
        audit(conn, ctx, now, "check_slot", "shipment", sid, "FEASIBLE" if v.showable else "INFEASIBLE",
              {"slot_id": slot_id, "failing": v.failing(), "needs": v.unresolved(), "quote_id": out["quote_id"]})
        return out


def cases_list(conn, fid: str, now: datetime, days: int = 3) -> list[dict]:
    """Open cases plus those resolved in the last few days, newest first."""
    out = []
    for k in rows(conn, """SELECT c.*, s.priority_code, s.order_reference FROM ops.cases c JOIN ops.shipments s USING (shipment_id)
                           WHERE c.facility_id = %s AND (c.status <> 'RESOLVED' OR c.updated_scenario > %s)
                           ORDER BY (c.status = 'RESOLVED'), c.due_at DESC LIMIT 200""", fid, now - timedelta(days=days)):
        out.append({"case_id": k["case_id"], "shipment_id": k["shipment_id"], "order_reference": k["order_reference"],
                    "priority": k["priority_code"], "trigger": k["trigger"], "reason": k["reason"], "status": k["status"],
                    "owner_role": k["owner_role"], "owner": k["owner_principal"], "next_action": k["next_action"],
                    "due_local": hm(k["due_at"]), "due_day": day_label(k["due_at"], now), "overdue": k["status"] != "RESOLVED" and k["due_at"] < now,
                    "notification": k["notification_status"], "followups": k["driver_followups"], "outcome": k["outcome"],
                    "opened_local": hm(k["created_scenario"]), "opened_day": day_label(k["created_scenario"], now),
                    "conversation_id": k["conversation_id"]})
    return out


def integrity(conn, fid: str) -> dict:
    """Run the integrity invariants against the live database right now, plus what the booking service has recorded."""
    checks = []
    for name, sql in INVARIANTS.items():
        n = len(conn.execute(sql).fetchall())
        checks.append({"name": name, "text": INVARIANT_TEXT[name], "violations": n, "pass": n == 0})
    since = conn.execute("SELECT now() - interval '7 days'").fetchone()[0]
    sel = rows(conn, """SELECT l.outcome, count(*) AS n FROM ops.audit_log l JOIN ops.quotes q ON q.quote_id = l.entity_id
                        WHERE l.action = 'select_option' AND l.entity = 'quote' AND q.facility_id = %s AND l.wall_ts > %s
                        GROUP BY 1""", fid, since)
    holds = rows(conn, """SELECT l.outcome, count(*) AS n FROM ops.audit_log l JOIN ops.holds h ON h.hold_id = l.entity_id
                          WHERE l.action IN ('select_option','confirm_hold') AND l.entity = 'hold' AND h.facility_id = %s AND l.wall_ts > %s
                          GROUP BY 1""", fid, since)
    conf = conn.execute("""SELECT count(*) FROM ops.audit_log l JOIN ops.appointments a ON a.appointment_id = l.entity_id
                           WHERE l.action = 'confirm' AND a.facility_id = %s AND l.wall_ts > %s""", (fid, since)).fetchone()[0]
    claims = rows(conn, """SELECT kind, count(*) AS n FROM ops.claims WHERE facility_id = %s AND state = 'ACTIVE' GROUP BY 1""", fid)
    counts = {r["outcome"]: r["n"] for r in sel + holds}
    return {"facility_id": fid, "checked_at": conn.execute("SELECT now()").fetchone()[0].isoformat(),
            "all_pass": all(c["pass"] for c in checks), "checks": checks,
            "last_7_days": {"confirmed": conf, "refused_window_taken": counts.get("REFUSED_DB_EXCLUSION", 0),
                            "refused_other": sum(v for k, v in counts.items() if k.startswith("REFUSED") and k != "REFUSED_DB_EXCLUSION"),
                            "held": counts.get("HELD", 0), "awaiting_warehouse": counts.get("AWAITING_WAREHOUSE", 0)},
            "active_claims": {r["kind"]: r["n"] for r in claims},
            "race_evidence": race_evidence()}


def race_evidence() -> dict | None:
    """The latest recorded `make race` run (synthetic drivers, local 4-worker server), shipped with the code.
    Labelled as recorded evidence — it is not re-run on the hosted database."""
    p = ROOT / "app" / "evidence_race.json"
    return json.loads(p.read_text()) if p.exists() else None


def doc_index() -> list[dict]:
    return [{"key": k, "title": t, "file": f} for k, (f, t) in DOCS.items() if (ROOT / "docs" / f).exists()]


def doc(key: str) -> dict:
    if key not in DOCS:
        raise DomainError("NOT_FOUND", 404, "No such document")
    f, t = DOCS[key]
    p = ROOT / "docs" / f
    if not p.exists():
        raise DomainError("NOT_FOUND", 404, "Document not bundled with this deployment")
    return {"key": key, "title": t, "file": f, "markdown": p.read_text()}

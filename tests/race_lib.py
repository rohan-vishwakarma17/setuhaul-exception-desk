"""Ten independent clients race for one prevalidated slot through the real API (decision 13).

Each contender: its own synthetic driver identity, its own shipment with an original confirmed booking,
its own HTTP connection, and (server side) its own pooled DB connection in one of four worker processes.
All ten first fetch options and pick the quote for the same target window (prevalidated), then meet at a
database-backed barrier placed at the claim boundary, then commit.
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime

import psycopg

from app import fixture
from app.settings import settings
from tests.conftest import INVARIANTS, client, q

N = 10


def run_once(run_no: int) -> dict:
    fixture.build("morning", ("race10",))
    target = fixture.RACE_TARGET_SLOT
    run_id = f"race-{run_no}-{uuid.uuid4().hex[:6]}"
    contenders = []
    for i in range(1, N + 1):
        drv = f"DRV-SYN-{i:02d}"
        c = client(f"driver:{drv}")
        opts = c.post(f"/api/driver/trips/SHP-SYN-{i:02d}/options",
                      json={"earliest_start": "2026-08-04T14:00:00+05:30", "limit": 6}).json()
        quote = next(o for o in opts["options"] if o["dock"] == "D2" and o["local"].startswith("14:00"))
        assert quote["committable"], quote
        contenders.append({"client_no": i, "driver": drv, "shipment_id": f"SHP-SYN-{i:02d}", "http": c,
                           "quote_id": quote["quote_id"], "original": f"APT-SYN-{i:02d}"})
    results: list[dict] = [None] * N  # type: ignore
    start = threading.Barrier(N)

    def go(k: int) -> None:
        ct = contenders[k]
        cid = f"{run_id}-c{ct['client_no']:02d}"
        start.wait()
        t0 = time.perf_counter()
        r = ct["http"].post(f"/api/driver/quotes/{ct['quote_id']}/select", json={"commit": True},
                            headers={"Idempotency-Key": uuid.uuid4().hex, "X-Request-Id": cid,
                                     "X-Race-Run": run_id, "X-Race-Client": cid, "X-Race-N": str(N)})
        body = r.json()
        results[k] = {"client_no": ct["client_no"], "driver": ct["driver"], "shipment_id": ct["shipment_id"],
                      "correlation_id": r.headers.get("X-Request-Id"), "http_status": r.status_code,
                      "outcome": body.get("outcome"), "code": body.get("code"), "appointment_id": body.get("appointment_id"),
                      "message": body.get("message"), "next_option": body.get("next_option"),
                      "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}

    threads = [threading.Thread(target=go, args=(k,)) for k in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)

    with psycopg.connect(settings.admin_database_url, autocommit=True) as db:
        post = {
            "invariants": {name: q(db, sql) for name, sql in INVARIANTS.items()},
            "active_claims_on_target": q(db, """SELECT c.shipment_id, c.kind, c.appointment_id FROM ops.claims c JOIN ops.slots s
                                                ON s.dock_id = c.dock_id AND c.during && tstzrange(s.starts_at, s.ends_at, '[)')
                                                WHERE s.slot_id = %s AND c.state = 'ACTIVE'""", target),
            "originals": q(db, """SELECT appointment_id, status, is_current, superseded_by,
                                  EXISTS (SELECT 1 FROM ops.claims c WHERE c.appointment_id = a.appointment_id AND c.state = 'ACTIVE') AS claim_active
                                  FROM ops.appointments a WHERE appointment_id LIKE 'APT-SYN-%%' ORDER BY 1"""),
            "confirm_notifications": q(db, """SELECT shipment_id, dedupe_key FROM ops.outbox WHERE kind = 'BOOKING_CONFIRMED'
                                              AND shipment_id LIKE 'SHP-SYN-%%'"""),
            "barrier_arrivals": q(db, "SELECT count(*) AS n FROM ops.race_barrier WHERE run_id = %s", run_id)[0]["n"],
            "holds_by_state": q(db, "SELECT state, count(*) AS n FROM ops.holds GROUP BY state ORDER BY state"),
        }
    winners = [r for r in results if r and r["outcome"] == "CONFIRMED"]
    losers = [r for r in results if r and r["outcome"] != "CONFIRMED"]
    win_sid = winners[0]["shipment_id"] if len(winners) == 1 else None
    checks = {
        "all_10_responded": all(results),
        "exactly_one_confirmed": len(winners) == 1,
        "nine_truthful_refusals": len(losers) == 9 and all(r["http_status"] == 409 and r["code"] == "STALE_OPTION"
                                                           and "unchanged" in r["message"] for r in losers),
        "losers_offered_next_option": all(r["next_option"] for r in losers),
        "barrier_met_by_all_10": post["barrier_arrivals"] == N,
        "no_overlapping_active_claims": not post["invariants"]["overlapping_active_claims"],
        "at_most_one_current_active_per_shipment": not post["invariants"]["shipments_with_multiple_current_active"],
        "no_orphan_claims": not post["invariants"]["active_claims_without_live_owner"],
        "one_active_claim_on_target_owned_by_winner": [c["shipment_id"] for c in post["active_claims_on_target"]] == [win_sid],
        "loser_originals_preserved": all(o["status"] == "CONFIRMED" and o["is_current"] and o["claim_active"]
                                         for o in post["originals"] if o["appointment_id"] != f"APT-SYN-{win_sid[-2:]}") if win_sid else False,
        "winner_original_superseded": any(o["appointment_id"] == f"APT-SYN-{win_sid[-2:]}" and not o["is_current"] and o["superseded_by"]
                                          and not o["claim_active"] for o in post["originals"]) if win_sid else False,
        "one_business_notification": len(post["confirm_notifications"]) == 1 and post["confirm_notifications"][0]["shipment_id"] == win_sid,
    }
    return {"run": run_no, "run_id": run_id, "target_slot": target, "at": datetime.now().isoformat(timespec="seconds"),
            "passed": all(checks.values()), "checks": checks, "responses": results, "post_run_sql": post}

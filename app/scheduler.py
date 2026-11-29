"""Facility scheduler (decisions 7 and 8). Proposes; never books.

Both policies use the same inputs, the same hard constraints (Snapshot.check) and the same horizon.
  FCFS            order by request time, then shipment id; each takes its earliest feasible window
  PRIORITY_AGEING effective priority = base rank (CRITICAL 4, HIGH 3, NORMAL 2, LOW 1); ranks below HIGH gain
                  +1 per 30 min waited, capped at 3, so ageing can never outrank CRITICAL. Order by effective
                  priority desc, waited desc, ready time asc, shipment id; each takes the earliest window that still
                  leaves every later job a feasible window (lookahead), so a hard-deadline job is not silently dropped.
Protected (never moved): in-progress trucks, other drivers' holds, confirmed commitments of non-requesters.
Released for re-planning: PENDING (uncommitted) requests of the requesting trucks themselves.
Objective reported (lexicographic): served jobs ↑, priority-weighted delay ↓, priority-weighted wait ↓, changes ↓.
"""
from __future__ import annotations

from datetime import timedelta

from psycopg.types.range import Range

from app.booking import clock_now
from app.feasibility import Constraints, Snapshot, hm

WEIGHT = {4: 8, 3: 4, 2: 2, 1: 1}
AGEING_STEP_MIN = 30
AGEING_CAP = 3


def _requests(conn, fid: str, shipment_ids: list[str] | None) -> list[dict]:
    # one job per truck: if a truck has several open requests, the earliest keeps its queue position (FCFS age)
    cur = conn.execute("""SELECT * FROM (SELECT DISTINCT ON (r.shipment_id) r.*, s.priority_rank, s.priority_code
                          FROM ops.requests r JOIN ops.shipments s USING (shipment_id)
                          WHERE r.facility_id = %s AND r.state = 'OPEN' AND s.current_status NOT IN ('CANCELLED','COMPLETED','IN_DOCK')
                          ORDER BY r.shipment_id, r.requested_at) x ORDER BY requested_at""", (fid,))
    names = [d.name for d in cur.description]
    out = [dict(zip(names, r)) for r in cur.fetchall()]
    return [r for r in out if shipment_ids is None or r["shipment_id"] in shipment_ids]


def effective_priority(rank: int, waited_min: float) -> int:
    if rank >= AGEING_CAP:
        return rank
    return min(AGEING_CAP, rank + int(waited_min // AGEING_STEP_MIN))


def plan(conn, fid: str, policy: str, shipment_ids: list[str] | None = None, what_if_outages: list[tuple] = ()) -> dict:
    with conn.transaction(force_rollback=True):       # read-only by construction: nothing a plan does is kept
        clock = clock_now(conn)
        for i, (dock_id, start, end) in enumerate(what_if_outages):   # controlled disruption, rolled back with the plan
            conn.execute("INSERT INTO ops.outages VALUES (%s,%s,'WHAT_IF',%s,'what-if disruption',%s,'WHAT_IF')",
                         (f"WHATIF-{i}", dock_id, Range(start, end, "[)"), clock))
        snap = Snapshot(conn, fid, clock)
        reqs = _requests(conn, fid, shipment_ids)
        req_ids = {r["shipment_id"] for r in reqs}
        pending = {sid for sid, a in snap.current_appt.items() if a["status"] == "PENDING_CONFIRMATION"}
        released = [c for c in snap.claims if c["shipment_id"] in req_ids and c["shipment_id"] in pending]
        snap.claims = [c for c in snap.claims if c not in released]
        for r in reqs:
            r["waited_min"] = (clock - r["requested_at"]).total_seconds() / 60
            r["eff"] = effective_priority(r["priority_rank"], r["waited_min"])
            rel = snap.release(r["shipment_id"])
            r["ready"] = rel.release_at
            r["cons"] = Constraints(r["earliest_start"], r["latest_finish"], r["latest_meaning"])
        if policy == "FCFS":
            order = sorted(reqs, key=lambda r: (r["requested_at"], r["shipment_id"]))
        elif policy == "PRIORITY_AGEING":
            order = sorted(reqs, key=lambda r: (-r["eff"], -r["waited_min"], r["ready"] or clock + timedelta(days=1), r["shipment_id"]))
        else:
            raise ValueError(policy)

        jobs = []
        for pos, r in enumerate(order, start=1):
            sid = r["shipment_id"]
            ok, bad = snap.candidates(sid, r["cons"], limit=8, window_hours=13)
            job = {"position": pos, "shipment_id": sid, "priority": r["priority_code"], "effective_priority": r["eff"],
                   "requested": hm(r["requested_at"]), "waited_min": round(r["waited_min"]), "ready": hm(r["ready"])}
            if not ok:
                reasons = sorted({c for v in bad for c in v.failing()} - {"DOCK_TYPE", "NOT_IN_PAST", "SAME_AS_CURRENT"})
                job.update(outcome="UNSERVED", reason_codes=reasons or ["NO_PUBLISHED_WINDOW"])
                jobs.append(job)
                continue
            chosen, codes = ok[0], ["EARLIEST_FEASIBLE"]
            if policy == "PRIORITY_AGEING":
                # Feasibility-preserving lookahead: take the earliest window that still leaves every later job
                # at least one feasible window; otherwise fall back to the earliest (an unavoidable drop).
                later = order[pos:]
                for v in ok:
                    tentative = {"dock_id": v.dock_id, "during": Range(v.start, v.end, "[)"), "shipment_id": sid, "kind": "PLAN", "hold_id": None}
                    snap.claims.append(tentative)
                    stranded = [x["shipment_id"] for x in later if not snap.candidates(x["shipment_id"], x["cons"], limit=1, window_hours=13)[0]]
                    snap.claims.remove(tentative)
                    if not stranded:
                        if v is not ok[0]:
                            codes = ["YIELDED_TO_PROTECT_LATER_DEADLINE"]
                        chosen = v
                        break
                else:
                    codes = ["EARLIEST_FEASIBLE", "UNAVOIDABLE_DROP_LATER"]
            v = chosen
            earliest = max([t for t in (r["ready"], r["cons"].earliest_start, clock) if t])
            delay = max(0, (v.start - earliest).total_seconds() / 60)
            job.update(outcome="PROPOSED", dock=v.dock_code, slot_id=v.slot_id, local=f"{hm(v.start)}–{hm(v.end)}",
                       start=v.start, delay_min=round(delay), committable=v.committable, needs=v.unresolved(),
                       reason_codes=codes + ["NEEDS_" + u for u in v.unresolved()])
            cur = snap.current_appt.get(sid)
            job["changes_current"] = bool(cur) and cur["service"].lower != v.start
            snap.claims.append({"dock_id": v.dock_id, "during": Range(v.start, v.end, "[)"), "shipment_id": sid,
                                "kind": "PLAN", "hold_id": None})          # later jobs see this tentative claim
            jobs.append(job)

        served = [j for j in jobs if j["outcome"] == "PROPOSED"]
        by_sid = {r["shipment_id"]: r for r in reqs}
        violations = []
        for a in served:
            for b in served:
                if (by_sid[a["shipment_id"]]["priority_rank"] > by_sid[b["shipment_id"]]["priority_rank"] and a["start"] > b["start"]
                        and "YIELDED_TO_PROTECT_LATER_DEADLINE" not in a["reason_codes"]):
                    probe = Snapshot.check(snap, a["shipment_id"], snap.slot_at[(next(d for d, x in snap.docks.items() if x["dock_code"] == b["dock"]), b["start"])]["dock_id"],
                                           b["start"], by_sid[a["shipment_id"]]["cons"])
                    blockers = set(probe.failing()) - {"INTERVAL_FREE"}
                    if not blockers:
                        violations.append(f"{a['shipment_id']} ({a['priority']}) after {b['shipment_id']} ({b['priority']}) "
                                          f"on a window it could use ({b['dock']} {hm(b['start'])})")
        for j in served:
            j["start"] = j["start"].isoformat()
        rank = {r["shipment_id"]: r["priority_rank"] for r in reqs}
        return {
            "policy": policy, "clock": clock.isoformat(), "facility_id": fid, "jobs": jobs,
            "released_pending": sorted({c["shipment_id"] for c in released}),
            "metrics": {
                "requests": len(jobs), "served": len(served), "unserved": len(jobs) - len(served),
                "weighted_delay_min": sum(WEIGHT[rank[j["shipment_id"]]] * j["delay_min"] for j in served),
                "mean_delay_min": round(sum(j["delay_min"] for j in served) / len(served), 1) if served else None,
                "changes_to_current": sum(1 for j in served if j.get("changes_current")),
                "priority_violations": len(violations),
            },
            "priority_violations": violations,
        }


def compare(conn, fid: str, shipment_ids: list[str] | None = None, what_if_outages: list[tuple] = ()) -> dict:
    a = plan(conn, fid, "FCFS", shipment_ids, what_if_outages)
    b = plan(conn, fid, "PRIORITY_AGEING", shipment_ids, what_if_outages)
    diff = []
    for ja in a["jobs"]:
        jb = next(j for j in b["jobs"] if j["shipment_id"] == ja["shipment_id"])
        if (ja.get("local"), ja.get("dock")) != (jb.get("local"), jb.get("dock")):
            diff.append({"shipment_id": ja["shipment_id"], "fcfs": f"{ja.get('dock', '-')} {ja.get('local', ja['outcome'])}",
                         "priority_ageing": f"{jb.get('dock', '-')} {jb.get('local', jb['outcome'])}"})
    return {"fcfs": a, "priority_ageing": b, "differences": diff,
            "note": "Proposals only. No booking is created by planning; drivers still select and the booking service commits."}

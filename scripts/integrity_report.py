"""Render evidence/integrity/integrity_report.md and evidence/scheduler/comparison.md from the latest real runs."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    race = json.loads((ROOT / "evidence" / "integrity" / "race_results.json").read_text())
    ave = json.loads((ROOT / "evidence" / "integrity" / "approval_vs_expiry.json").read_text())
    dbr = json.loads((ROOT / "evidence" / "integrity" / "db_only_race.json").read_text())["runs"]
    md = [f"# Integrity proof — latest real execution\n\nGenerated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC} from "
          "`evidence/integrity/race_results.json` (written by `make race`). Server: uvicorn, 4 worker processes, one pool each; "
          f"{race['clients_per_run']} independent HTTP clients per run; local PostgreSQL 16. "
          f"**{len(race['runs'])} runs, {'all passed' if race['all_passed'] else 'FAILURES'}.**\n",
          "\nFixture: `morning` (09:36) + `race10` — 10 synthetic drivers/shipments (tagged `SYNTHETIC:race10`; 9 t, 45 min, "
          "verified GVW invented), each with an original confirmed booking 15:00–18:00. Target: `SLOT-JAI-021` (D2 14:00–14:45), "
          "prevalidated by every client via `/options`. Clients meet at a database-backed barrier at the claim boundary, then commit.\n",
          "\n| run | winner | 409 STALE_OPTION | barrier | latency min–max ms | checks |\n|---|---|---|---|---|---|\n"]
    for r in race["runs"]:
        w = next(x for x in r["responses"] if x["outcome"] == "CONFIRMED")
        lat = sorted(x["latency_ms"] for x in r["responses"])
        n409 = sum(1 for x in r["responses"] if x["code"] == "STALE_OPTION")
        md.append(f"| {r['run']} | client {w['client_no']:02d} → `{w['appointment_id']}` | {n409} | {r['post_run_sql']['barrier_arrivals']}/10 | "
                  f"{lat[0]}–{lat[-1]} | {sum(r['checks'].values())}/{len(r['checks'])} |\n")
    r0 = race["runs"][0]
    md.append("\n## Assertions per run\n\n" + "".join(f"- `{k}`: {'pass' if v else 'FAIL'}\n" for k, v in r0["checks"].items()))
    loser = next(x for x in r0["responses"] if x["outcome"] != "CONFIRMED")
    md.append(f"\n## What a losing driver is told (run 1, client {loser['client_no']:02d}, correlation `{loser['correlation_id']}`)\n\n"
              f"> {loser['message']} Next option: {loser['next_option']['dock']} {loser['next_option']['local']}.\n")
    md.append("\n## Post-run SQL (run 1)\n\n```json\n" + json.dumps({k: r0["post_run_sql"][k] for k in
                                                                     ("invariants", "active_claims_on_target", "confirm_notifications", "holds_by_state")},
                                                                    indent=1, default=str) + "\n```\n")
    md.append("\n## Other concurrency drills (tests/test_concurrency.py)\n\n"
              "| drill | result asserted |\n|---|---|\n"
              "| same shipment, two slots, concurrently | serialised by the shipment lock; exactly one current active appointment; chain linked |\n"
              "| adjacent windows on one dock (75-min from 13:00 vs 45-min from 14:00) | one CONFIRMED, one REFUSED, no overlap |\n"
              "| outage races booking ×5 | either booking refused STALE, or booking committed first and flagged at-risk by the outage |\n"
              f"| warehouse approval races expiry ×12 | terminal states {dict((s, ave['terminal_states'].count(s)) for s in set(ave['terminal_states']))}; "
              "CONFIRMED ⇒ exactly one appointment, EXPIRED ⇒ none |\n"
              "| duplicate warehouse callback | 409 ALREADY_DECIDED, no change |\n"
              "| same Idempotency-Key, concurrently and after a lost response | one appointment, identical result returned; changed payload → 422 |\n"
              "| fault injected after supersede, before commit | APT1006 still current; no hold, appointment, idempotency or outbox row persisted |\n"
              f"| 10 raw DB connections insert one interval (no service, no dock lock), last {len(dbr)} runs | "
              f"always 1 inserted; rejections {dbr} — Postgres may abort concurrent exclusion checks with DeadlockDetected, "
              "so the service retries those (idempotently) and its dock lock avoids them |\n"
              "| direct writes | overlapping ACTIVE claim → ExclusionViolation; active appointment with is_current=false → CheckViolation; "
              "app role reading source.drivers → InsufficientPrivilege |\n")
    md.append("\n**Scope of this proof.** It covers one facility on one database, with dev-issued JWTs (same verification path as "
              "Supabase HS256 tokens). It does not cover hosted Postgres, network partitions or a sustained load test (Milestone 4).\n")
    (ROOT / "evidence" / "integrity" / "integrity_report.md").write_text("".join(md))

    cmp = json.loads((ROOT / "evidence" / "scheduler" / "comparison.json").read_text())
    out = ["# Scheduler comparison — FCFS vs priority-and-ageing (generated)\n\nSame inputs, same feasibility function, same horizon. "
           "Fixture `batch0955` (09:55). Requests: SHP1006, SHP1012, SHP1013, SHP1014 (open driver exceptions); SHP1009's CRITICAL "
           "D4 11:00 commitment and all confirmed work protected; SHP1013/SHP1014 pending requests released for re-planning.\n"]
    for name, block in cmp.items():
        out.append(f"\n## {name}\n\n| metric | FCFS | priority+ageing |\n|---|---|---|\n")
        for k in block["fcfs"]["metrics"]:
            out.append(f"| {k} | {block['fcfs']['metrics'][k]} | {block['priority_ageing']['metrics'][k]} |\n")
        for pol in ("fcfs", "priority_ageing"):
            out.append(f"\n**{pol}**\n\n| # | shipment | priority (eff.) | waited | ready | proposal | delay min | reason codes |\n|---|---|---|---|---|---|---|---|\n")
            for j in block[pol]["jobs"]:
                out.append(f"| {j['position']} | {j['shipment_id']} | {j['priority']} ({j['effective_priority']}) | {j['waited_min']} | {j['ready']} | "
                           f"{j.get('dock', '-')} {j.get('local', j['outcome'])} | {j.get('delay_min', '-')} | {', '.join(j['reason_codes'])} |\n")
            if block[pol]["priority_violations"]:
                out.append("\nViolations: " + "; ".join(block[pol]["priority_violations"]) + "\n")
    (ROOT / "evidence" / "scheduler" / "comparison.md").write_text("".join(out))
    print("wrote evidence/integrity/integrity_report.md and evidence/scheduler/comparison.md")


def race_summary() -> None:
    """Small, synthetic-only summary of the latest race shipped with the API (app/evidence_race.json) for the Scheduler page."""
    race = json.loads((ROOT / "evidence" / "integrity" / "race_results.json").read_text())
    runs = []
    for r in race["runs"]:
        lat = sorted(x["latency_ms"] for x in r["responses"])
        loser = next(x for x in r["responses"] if x["outcome"] != "CONFIRMED")
        runs.append({"run": r["run"], "at": r["at"], "target_slot": r["target_slot"], "passed": r["passed"],
                     "confirmed": sum(1 for x in r["responses"] if x["outcome"] == "CONFIRMED"),
                     "refused": sum(1 for x in r["responses"] if x["outcome"] != "CONFIRMED"),
                     "checks_passed": sum(r["checks"].values()), "checks_total": len(r["checks"]),
                     "latency_ms": [lat[0], lat[-1]], "loser_message": loser["message"]})
    out = {"source": "make race (local PostgreSQL 16, uvicorn 4 workers, synthetic race10 drivers)",
           "clients_per_run": race["clients_per_run"], "all_passed": race["all_passed"],
           "checks": list(race["runs"][0]["checks"].keys()), "runs": runs}
    (ROOT / "app" / "evidence_race.json").write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    main()
    race_summary()

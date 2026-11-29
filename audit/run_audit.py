"""Run the query-backed audit against the rebuilt SQLite snapshot.

Writes evidence/audit/audit_results.json (machine-readable, full rows) and
evidence/audit/audit_results.md (human-readable). Exit 0 only if every
finding and case reproduction matches its asserted result.

Usage: python audit/run_audit.py [--db data/build/setuhaul_rebuilt.db]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "audit"))
from checks import CASES, CHECKS  # noqa: E402


def run_query(con: sqlite3.Connection, sql: str) -> tuple[list[str], list[dict]]:
    cur = con.execute(sql)
    cols = [c[0] for c in cur.description]
    return cols, [dict(zip(cols, r)) for r in cur.fetchall()]


def verify(expect: dict, rows: list[dict]) -> list[str]:
    problems = []
    if "rows" in expect and len(rows) != expect["rows"]:
        problems.append(f"expected {expect['rows']} rows, got {len(rows)}")
    if "min_rows" in expect and len(rows) < expect["min_rows"]:
        problems.append(f"expected >= {expect['min_rows']} rows, got {len(rows)}")
    for col, values in expect.get("set", {}).items():
        got = {r[col] for r in rows}
        if got != set(values):
            problems.append(f"{col}: expected {sorted(values)}, got {sorted(map(str, got))}")
    for col, value in expect.get("values", {}).items():
        got = {r.get(col) for r in rows}
        if got != {value}:
            problems.append(f"{col}: expected {value!r}, got {sorted(map(repr, got))}")
    if "by_key" in expect:
        key = expect["by_key"]["key"]
        index = {r[key]: r for r in rows}
        for k, fields in expect["by_key"]["rows"].items():
            row = index.get(k)
            if row is None:
                problems.append(f"{key}={k} missing")
                continue
            for f, v in fields.items():
                if row.get(f) != v:
                    problems.append(f"{key}={k}.{f}: expected {v!r}, got {row.get(f)!r}")
    return problems


def run_probes(src: sqlite3.Connection, probes: list) -> list[dict]:
    mem = sqlite3.connect(":memory:", isolation_level=None)
    src.backup(mem)
    mem.execute("PRAGMA foreign_keys = ON")
    results = []
    for label, statements in probes:
        mem.execute("SAVEPOINT probe")
        accepted, error = True, None
        try:
            for st in statements:
                mem.execute(st)
        except sqlite3.DatabaseError as exc:
            accepted, error = False, str(exc)
        mem.execute("ROLLBACK TO probe")
        mem.execute("RELEASE probe")
        results.append({"probe": label, "accepted": accepted, "error": error})
    mem.close()
    return results


def md_table(cols: list[str], rows: list[dict], limit: int = 20) -> str:
    if not rows:
        return "_no rows_\n"
    head = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    body = "".join("| " + " | ".join("" if r[c] is None else str(r[c]).replace("|", "\\|") for c in cols) + " |\n"
                   for r in rows[:limit])
    more = f"\n_{len(rows) - limit} more rows in JSON_\n" if len(rows) > limit else ""
    return head + body + more


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=ROOT / "data" / "build" / "setuhaul_rebuilt.db")
    ap.add_argument("--out", type=Path, default=ROOT / "evidence" / "audit")
    args = ap.parse_args()
    if not args.db.exists():
        print(f"{args.db} missing - run scripts/rebuild_sqlite.py first", file=sys.stderr)
        return 2
    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)

    results = []
    for item in CHECKS + CASES:
        rec = {k: item.get(k) for k in ("id", "title", "severity", "category", "row_ids", "impact")}
        if item.get("kind") == "probe":
            probe_rows = run_probes(con, item["probes"])
            got = [p["accepted"] for p in probe_rows]
            want = item["expect"]["accepted"]
            rec.update(kind="probe", columns=["probe", "accepted", "error"], rows=probe_rows,
                       sql=[s for _, sts in item["probes"] for s in sts],
                       problems=[] if got == want else [f"accepted pattern {got} != {want}"])
        else:
            cols, rows = run_query(con, item["sql"])
            rec.update(kind="case" if item["id"].startswith("C") else "finding",
                       sql=item["sql"].strip(), columns=cols, rows=rows, problems=verify(item["expect"], rows))
        rec["expect"] = item["expect"]
        rec["pass"] = not rec["problems"]
        results.append(rec)
        status = "REPRODUCED" if rec["pass"] else "MISMATCH"
        print(f"[{status}] {rec['id']} {rec['title']}" + (f"  -> {rec['problems']}" if rec["problems"] else ""))
    con.close()

    all_pass = all(r["pass"] for r in results)
    meta = {"generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "database": str(args.db.relative_to(ROOT)), "sqlite_version": sqlite3.sqlite_version,
            "findings": sum(r["kind"] != "case" for r in results), "cases": sum(r["kind"] == "case" for r in results),
            "all_reproduced": all_pass}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "audit_results.json").write_text(json.dumps({"meta": meta, "results": results}, indent=2, default=str))

    md = [f"# Data audit results (generated)\n\nGenerated {meta['generated_at_utc']} from `{meta['database']}` "
          f"(SQLite {meta['sqlite_version']}) by `python audit/run_audit.py`. Do not edit by hand.\n\n"
          f"**{meta['findings']} findings, {meta['cases']} case reproductions, "
          f"{'all reproduced' if all_pass else 'MISMATCHES PRESENT'}.**\n"]
    for r in results:
        md.append(f"\n## {r['id']} — {r['title']}\n")
        if r.get("severity"):
            md.append(f"\nSeverity: **{r['severity']}** · Category: {r['category']} · "
                      f"Result: {'reproduced' if r['pass'] else 'MISMATCH ' + str(r['problems'])}\n")
        else:
            md.append(f"\nResult: {'reproduced' if r['pass'] else 'MISMATCH ' + str(r['problems'])}\n")
        if r.get("row_ids"):
            md.append(f"\nRows: {r['row_ids']}\n")
        if r.get("impact"):
            md.append(f"\nOperational impact: {r['impact']}\n")
        sql = "\n".join(r["sql"]) if isinstance(r["sql"], list) else r["sql"]
        md.append(f"\n<details><summary>SQL</summary>\n\n```sql\n{sql}\n```\n</details>\n\n")
        md.append(md_table(r["columns"], r["rows"]))
    (args.out / "audit_results.md").write_text("".join(md))
    print(f"\n{'ALL REPRODUCED' if all_pass else 'MISMATCHES PRESENT'}: "
          f"{meta['findings']} findings + {meta['cases']} cases -> {(args.out / 'audit_results.md').relative_to(ROOT)}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())

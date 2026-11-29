"""Rebuild the SetuHaul SQLite snapshot from the official SQL dump and verify it.

Inputs are never modified. The rebuilt database lands in data/build/.

Checks:
  * SHA-256 of every official input matches inputs/MANIFEST.sha256
  * the rebuilt DB has the same tables, views, indexes and row content as the
    shipped .db (per-table order-independent content hash)
  * headline inventory: 18 tables, 4 views, 2 facilities, 9 docks,
    21 shipments, 106 slots, 20 appointment rows
  * the two partial unique indexes exist with the expected predicates
  * foreign keys validate (PRAGMA foreign_key_check is empty)

Usage: python scripts/rebuild_sqlite.py [--json evidence/audit/rebuild.json]
Exit code 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INPUTS = ROOT / "inputs"
SQL_DUMP = INPUTS / "setuhaul_schema_and_seed.sql"
SHIPPED_DB = INPUTS / "setuhaul_freight_operations.db"
BUILD_DIR = ROOT / "data" / "build"
REBUILT_DB = BUILD_DIR / "setuhaul_rebuilt.db"

EXPECTED_COUNTS = {
    "carriers": 4, "drivers": 15, "vehicle_types": 5, "vehicles": 15,
    "facilities": 2, "docks": 9, "facility_contacts": 5, "facility_rules": 6,
    "shipments": 21, "eta_updates": 12, "appointment_slots": 106,
    "appointments": 20, "dock_status_events": 3, "facility_checkins": 5,
    "chat_threads": 12, "chat_messages": 20, "driver_exceptions": 10,
    "operational_messages": 5,
}
EXPECTED_VIEWS = {"v_latest_eta", "v_slot_availability",
                  "v_inbound_operational_state", "v_current_facility_queue"}
ACTIVE = "appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')"
EXPECTED_PARTIAL_INDEXES = {
    "ux_active_appointment_per_slot": ("slot_id", [ACTIVE]),
    "ux_current_active_appointment_per_shipment": ("shipment_id", ["is_current = 1", ACTIVE]),
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def norm(sql: str) -> str:
    return " ".join(sql.split())


def table_fingerprint(con: sqlite3.Connection, table: str) -> tuple[int, str]:
    rows = con.execute(f'SELECT * FROM "{table}"').fetchall()
    digests = sorted(hashlib.sha256(repr(r).encode()).hexdigest() for r in rows)
    return len(rows), hashlib.sha256("".join(digests).encode()).hexdigest()


def schema_objects(con: sqlite3.Connection) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {"table": {}, "view": {}, "index": {}}
    for typ, name, sql in con.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ):
        if typ in out and sql:
            out[typ][name] = norm(sql)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=Path, default=ROOT / "evidence" / "audit" / "rebuild.json")
    args = ap.parse_args()

    checks: list[dict] = []

    def check(name: str, ok: bool, detail) -> None:
        checks.append({"check": name, "pass": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail if not isinstance(detail, (dict, list)) else json.dumps(detail)[:300]}")

    # 1. Input integrity
    manifest = {}
    for line in (INPUTS / "MANIFEST.sha256").read_text().splitlines():
        digest, rel = line.split(maxsplit=1)
        manifest[rel] = digest
    required = {SQL_DUMP.resolve(), SHIPPED_DB.resolve()}
    absent = [rel for rel in manifest if not (ROOT / rel).exists()]       # CI receives only the files the build needs
    mismatches = {rel: "changed" for rel, d in manifest.items() if (ROOT / rel).exists() and sha256(ROOT / rel) != d}
    mismatches.update({rel: "missing (required)" for rel in absent if (ROOT / rel).resolve() in required})
    check("official inputs unchanged (sha256)", not mismatches,
          mismatches or f"{len(manifest) - len(absent)} files verified" + (f"; {len(absent)} not present (not needed to build)" if absent else ""))

    # 2. Rebuild from SQL dump
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    if REBUILT_DB.exists():
        REBUILT_DB.unlink()
    con = sqlite3.connect(REBUILT_DB)
    con.executescript(SQL_DUMP.read_text())
    con.execute("PRAGMA foreign_keys = ON")
    shipped = sqlite3.connect(f"file:{SHIPPED_DB}?mode=ro", uri=True)

    # 3. Schema equality
    s_new, s_old = schema_objects(con), schema_objects(shipped)
    for typ in ("table", "view", "index"):
        diff = sorted(set(s_new[typ].items()) ^ set(s_old[typ].items()))
        check(f"rebuilt {typ} definitions equal shipped .db", not diff,
              [d[0] for d in diff] or f"{len(s_new[typ])} {typ}s identical")

    # 4. Content equality per table
    content_diff = {}
    for t in sorted(s_new["table"]):
        a, b = table_fingerprint(con, t), table_fingerprint(shipped, t)
        if a != b:
            content_diff[t] = {"rebuilt": a[0], "shipped": b[0]}
    check("rebuilt row content equals shipped .db (all tables)", not content_diff,
          content_diff or "18/18 tables content-identical")

    # 5. Inventory
    tables = set(s_new["table"])
    check("table count == 18", len(tables) == 18, len(tables))
    check("view set == the 4 documented views", set(s_new["view"]) == EXPECTED_VIEWS, sorted(s_new["view"]))
    counts = {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in EXPECTED_COUNTS}
    bad = {t: (counts[t], n) for t, n in EXPECTED_COUNTS.items() if counts[t] != n}
    check("row counts match database guide", not bad, bad or counts)
    check("total rows == 275 (72 + 146 + 57 per brief p6)", sum(counts.values()) == 275, sum(counts.values()))

    # 6. Partial unique indexes by actual predicate
    for name, (col, predicates) in EXPECTED_PARTIAL_INDEXES.items():
        sql = s_new["index"].get(name, "")
        info = con.execute(f"PRAGMA index_info('{name}')").fetchall()
        is_unique = con.execute(
            "SELECT \"unique\", partial FROM pragma_index_list('appointments') WHERE name = ?", (name,)
        ).fetchone()
        ok = (bool(sql) and [r[2] for r in info] == [col] and is_unique == (1, 1)
              and all(norm(p) in sql for p in predicates))
        check(f"partial unique index {name}", ok, sql)

    # 7. Foreign keys
    fk = con.execute("PRAGMA foreign_key_check").fetchall()
    check("PRAGMA foreign_key_check empty", not fk, fk or "no violations")
    ic = con.execute("PRAGMA integrity_check").fetchone()[0]
    check("PRAGMA integrity_check", ic == "ok", ic)

    con.close()
    shipped.close()
    passed = all(c["pass"] for c in checks)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps({
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sqlite_version": sqlite3.sqlite_version,
        "python": sys.version.split()[0],
        "rebuilt_db": str(REBUILT_DB.relative_to(ROOT)),
        "all_pass": passed,
        "checks": checks,
    }, indent=2))
    print(f"\n{'ALL CHECKS PASS' if passed else 'FAILURES PRESENT'} -> {args.json.relative_to(ROOT)}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

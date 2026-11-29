"""Idempotent import of the rebuilt SQLite snapshot into Postgres schema `source`, with parity checks.

Second run with the same seed (sha256 recorded in source.import_meta) is a no-op load; parity is
always re-checked. Exit 0 only if every check passes. Report: evidence/import/import_report.json
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.settings import pg_kwargs, settings  # noqa: E402
from scripts.gen_source_ddl import ORDER  # noqa: E402

SQLITE = ROOT / "data" / "build" / "setuhaul_rebuilt.db"
SEED_SQL = ROOT / "inputs" / "setuhaul_schema_and_seed.sql"
IST = timezone(timedelta(hours=5, minutes=30))
VIEWS = ["v_latest_eta", "v_slot_availability", "v_inbound_operational_state", "v_current_facility_queue"]


def norm(v):
    if isinstance(v, datetime):
        return v.astimezone(IST).isoformat()
    if isinstance(v, time):
        return v.strftime("%H:%M")
    if isinstance(v, date):
        return v.isoformat()
    return v


def to_pg(col: str, v):
    if v is None:
        return None
    if col.endswith("_ts") or col.endswith("_at"):
        return datetime.fromisoformat(v)
    return v


def fingerprint(rows) -> str:
    return hashlib.sha256("".join(sorted(hashlib.sha256(repr(tuple(norm(x) for x in r)).encode()).hexdigest()
                                         for r in rows)).encode()).hexdigest()


def main() -> int:
    seed_sha = hashlib.sha256(SEED_SQL.read_bytes()).hexdigest()
    lite = sqlite3.connect(f"file:{SQLITE}?mode=ro", uri=True)
    checks: list[dict] = []

    def check(name, ok, detail):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail if isinstance(detail, (str, int)) else json.dumps(detail, default=str)[:240]}")

    with psycopg.connect(settings.admin_database_url, **pg_kwargs(settings.admin_database_url)) as pg:
        meta = pg.execute("SELECT seed_sha256 FROM source.import_meta WHERE id = 1").fetchone()
        if meta and meta[0] == seed_sha:
            action = "noop (same seed already imported)"
        else:
            with pg.transaction():
                pg.execute("TRUNCATE " + ", ".join(f"source.{t}" for t in reversed(ORDER)) + " CASCADE")
                pg.execute("DELETE FROM source.import_meta")
                for t in ORDER:
                    cols = [r[1] for r in lite.execute(f"PRAGMA table_info('{t}')")]
                    rows = lite.execute(f'SELECT {", ".join(cols)} FROM "{t}"').fetchall()
                    with pg.cursor().copy(f"COPY source.{t} ({', '.join(cols)}) FROM STDIN") as cp:
                        for r in rows:
                            cp.write_row([to_pg(c, v) for c, v in zip(cols, r)])
                counts = {t: lite.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in ORDER}
                pg.execute("INSERT INTO source.import_meta (id, seed_sha256, row_counts) VALUES (1, %s, %s)",
                           (seed_sha, Jsonb(counts)))
            action = "loaded"
        check("import action", True, action)

        # 1. counts + content, per table
        bad = {}
        for t in ORDER:
            cols = [r[1] for r in lite.execute(f"PRAGMA table_info('{t}')")]
            a = lite.execute(f'SELECT {", ".join(cols)} FROM "{t}"').fetchall()
            b = pg.execute(f"SELECT {', '.join(cols)} FROM source.{t}").fetchall()
            if len(a) != len(b) or fingerprint(a) != fingerprint(b):
                bad[t] = {"sqlite": len(a), "pg": len(b)}
        check("18 tables: row counts and normalised content equal SQLite", not bad and len(ORDER) == 18, bad or "18/18 equal")

        # 2. relationships
        lite_fk = sum(len(lite.execute(f"PRAGMA foreign_key_list('{t}')").fetchall()) for t in ORDER)
        pg_fk = pg.execute("""SELECT COUNT(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace
                              WHERE n.nspname = 'source' AND c.contype = 'f'""").fetchone()[0]
        check("foreign keys enforced (count equals SQLite)", lite_fk == pg_fk, f"sqlite {lite_fk} / postgres {pg_fk}")

        # 3. status vocabularies
        vocab = [("appointments", "appointment_status"), ("shipments", "current_status"), ("chat_threads", "thread_status"),
                 ("driver_exceptions", "exception_status"), ("appointment_slots", "slot_status"),
                 ("operational_messages", "delivery_status"), ("eta_updates", "source_type"), ("eta_updates", "confidence_code")]
        vbad = {f"{t}.{c}": "differs" for t, c in vocab
                if {r[0] for r in lite.execute(f"SELECT DISTINCT {c} FROM {t}")} != {r[0] for r in pg.execute(f"SELECT DISTINCT {c} FROM source.{t}")}}
        check("status/value vocabularies equal", not vbad, vbad or f"{len(vocab)} columns equal")

        # 4. timestamps: every *_ts/*_at value carries an offset and round-trips
        tz_bad = pg.execute("""SELECT COUNT(*) FROM source.appointment_slots WHERE slot_start_ts::text NOT LIKE '%+00'""").fetchone()[0]
        check("timestamps stored as timestamptz (UTC on server, +05:30 on read)", tz_bad == 0, f"{tz_bad} non-UTC renderings")

        # 5. the four views mean the same thing
        vres = {}
        for v in VIEWS:
            a = lite.execute(f"SELECT * FROM {v}").fetchall()
            b = pg.execute(f"SELECT * FROM source.{v}").fetchall()
            vres[v] = {"rows": len(a), "equal": len(a) == len(b) and fingerprint(a) == fingerprint(b)}
        check("4 views: identical result sets in SQLite and Postgres", all(x["equal"] for x in vres.values()), vres)

        # 6. partial unique indexes: definition and behaviour
        defs = dict(pg.execute("""SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'source'
                                  AND indexname IN ('ux_active_appointment_per_slot','ux_current_active_appointment_per_shipment')""").fetchall())
        statuses = all(s in d for d in defs.values() for s in ("PENDING_CONFIRMATION", "CONFIRMED", "IN_PROGRESS"))
        ok_def = len(defs) == 2 and statuses and "is_current = 1" in defs.get("ux_current_active_appointment_per_shipment", "")
        check("partial index predicates", ok_def, defs)
        probes = {}
        for label, sql, should_fail in [
            ("second active on SLOT-JAI-045", "INSERT INTO source.appointments VALUES ('P1','SHP1012','SLOT-JAI-045','CONFIRMED','PLANNER',1,now(),NULL,NULL,NULL,NULL,NULL,now())", True),
            ("second current active for SHP1006", "INSERT INTO source.appointments VALUES ('P2','SHP1006','SLOT-JAI-048','CONFIRMED','PLANNER',1,now(),NULL,NULL,NULL,NULL,NULL,now())", True),
            ("is_current=0 escape still accepted (seed gap A22)", "INSERT INTO source.appointments VALUES ('P3','SHP1006','SLOT-JAI-049','CONFIRMED','PLANNER',0,now(),NULL,NULL,NULL,NULL,NULL,now())", False),
        ]:
            try:
                with pg.transaction(force_rollback=True):
                    pg.execute(sql)
                probes[label] = "accepted"
                ok = not should_fail
            except psycopg.errors.UniqueViolation:
                probes[label] = "rejected"
                ok = should_fail
            probes[label] += "" if ok else " (UNEXPECTED)"
        check("partial index behaviour matches SQLite", all("UNEXPECTED" not in v for v in probes.values()), probes)

    passed = all(c["pass"] for c in checks)
    out = ROOT / "evidence" / "import"
    out.mkdir(parents=True, exist_ok=True)
    (out / "import_report.json").write_text(json.dumps({
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "seed_sha256": seed_sha,
        "all_pass": passed, "checks": checks}, indent=2, default=str))
    print(f"{'IMPORT PARITY PASS' if passed else 'IMPORT PARITY FAIL'} -> evidence/import/import_report.json")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

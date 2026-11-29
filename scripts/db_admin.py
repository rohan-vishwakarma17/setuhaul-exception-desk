"""Create, migrate and reset the local database (owner connection).

  python scripts/db_admin.py create   # create database if missing
  python scripts/db_admin.py migrate  # apply migrations/*.sql not yet applied
  python scripts/db_admin.py reset    # drop + create + migrate (+ import + default fixture)
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.settings import pg_kwargs, settings  # noqa: E402

DBNAME = os.environ.get("SETUHAUL_DB", "setuhaul")
SERVER_URL = settings.admin_database_url.rsplit("/", 1)[0] + "/postgres"


def create() -> None:
    with psycopg.connect(SERVER_URL, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DBNAME,)).fetchone():
            c.execute(f'CREATE DATABASE "{DBNAME}"')
            print(f"created database {DBNAME}")


def drop() -> None:
    with psycopg.connect(SERVER_URL, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{DBNAME}" WITH (FORCE)')


def migrate() -> None:
    with psycopg.connect(settings.admin_database_url, autocommit=True, **pg_kwargs(settings.admin_database_url)) as c:
        c.execute("CREATE SCHEMA IF NOT EXISTS meta")
        c.execute("CREATE TABLE IF NOT EXISTS meta.schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        done = {r[0] for r in c.execute("SELECT name FROM meta.schema_migrations")}
        for f in sorted((ROOT / "migrations").glob("*.sql")):
            if f.name in done:
                continue
            with c.transaction():
                c.execute(f.read_text())
                c.execute("RESET search_path")
                c.execute("INSERT INTO meta.schema_migrations (name) VALUES (%s)", (f.name,))
            print(f"applied {f.name}")


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "migrate"
    if cmd == "create":
        create()
    elif cmd == "migrate":
        create()
        migrate()
    elif cmd == "reset":
        drop()
        create()
        migrate()
        py = sys.executable
        subprocess.run([py, str(ROOT / "scripts" / "import_pg.py")], check=True)
        subprocess.run([py, "-m", "app.fixture", "--fixture", "morning"], check=True, cwd=ROOT)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()

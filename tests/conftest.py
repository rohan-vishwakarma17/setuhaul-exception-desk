"""Test harness: a dedicated database (setuhaul_test) and a real multi-worker API server.

Integrity tests go through the same HTTP entry point, service code and database constraints as the
product. Nothing is mocked; each worker process has its own connection pool.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psycopg
import pytest

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("SETUHAUL_DB", "setuhaul_test")
os.environ.setdefault("SETUHAUL_ENV", "test")
os.environ["LLM_PROVIDER"] = "none"     # the test server never calls a live model; chat tests inject REPLAY adapters
sys.path.insert(0, str(ROOT))

from app import fixture  # noqa: E402
from app.auth import mint_dev_token  # noqa: E402
from app.settings import settings  # noqa: E402

PORT = int(os.environ.get("SETUHAUL_TEST_PORT", "8765"))
BASE = f"http://127.0.0.1:{PORT}"


@pytest.fixture(scope="session", autouse=True)
def database():
    py = sys.executable
    env = {**os.environ}
    subprocess.run([str(ROOT / "scripts" / "pg_local.sh"), "start"], check=True, capture_output=True)
    subprocess.run([py, str(ROOT / "scripts" / "rebuild_sqlite.py")], check=True, capture_output=True, env=env)
    subprocess.run([py, "-c", "import scripts.db_admin as d; d.drop(); d.create(); d.migrate()"], check=True, cwd=ROOT, env=env,
                   capture_output=True)
    subprocess.run([py, str(ROOT / "scripts" / "import_pg.py")], check=True, cwd=ROOT, env=env, capture_output=True)
    fixture.build("morning")
    yield


@pytest.fixture(scope="session")
def server(database):
    env = {**os.environ, "SETUHAUL_RACE_BARRIER": "1", "SETUHAUL_WORKER": "0"}
    log = open(ROOT / "data" / "test_server.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", str(PORT),
                             "--workers", "4", "--log-level", "warning"], cwd=ROOT, env=env, stdout=log, stderr=log)
    for _ in range(100):
        try:
            if httpx.get(f"{BASE}/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    else:
        proc.kill()
        raise RuntimeError("API server did not start; see data/test_server.log")
    yield BASE
    proc.terminate()
    proc.wait(10)


def client(principal: str) -> httpx.Client:
    """An independent HTTP client (own TCP connection) authenticated as `principal`."""
    return httpx.Client(base_url=BASE, timeout=30, headers={"Authorization": f"Bearer {mint_dev_token(principal)}"})


@pytest.fixture
def db():
    with psycopg.connect(settings.admin_database_url, autocommit=True) as c:
        yield c


def q(conn, sql, *args):
    cur = conn.execute(sql, args)
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


from app.tower import INVARIANTS  # noqa: E402  (one definition, also run live by /integrity)


def assert_invariants(conn) -> dict:
    out = {name: q(conn, sql) for name, sql in INVARIANTS.items()}
    bad = {k: v for k, v in out.items() if v}
    assert not bad, bad
    return {k: len(v) for k, v in out.items()}

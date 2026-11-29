"""Failure drills against real processes (M4): database pause, model timeout, model-usage cap, worker crash + restart.

  python scripts/failure_drills.py        # uses the test database; starts and kills its own API servers

Each drill starts a real uvicorn server, breaks something for real (stops Postgres, makes the model time out, kills the
worker with SIGKILL), and records what drivers and the database saw. Evidence: evidence/drills/drills.{json,md}.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("SETUHAUL_DB", "setuhaul_test")
os.environ.setdefault("SETUHAUL_ENV", "test")
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import psycopg  # noqa: E402

from app import fixture  # noqa: E402
from app.auth import mint_dev_token  # noqa: E402
from app.settings import settings  # noqa: E402

PORT = 8790
BASE = f"http://127.0.0.1:{PORT}"
OUT = ROOT / "evidence" / "drills"
INVARIANTS = {
    "overlapping_active_claims": """SELECT count(*) FROM ops.claims a JOIN ops.claims b ON a.dock_id = b.dock_id AND a.claim_id < b.claim_id
                                    AND a.during && b.during WHERE a.state = 'ACTIVE' AND b.state = 'ACTIVE'""",
    "multiple_current_bookings": """SELECT count(*) FROM (SELECT shipment_id FROM ops.appointments WHERE is_current
                                    AND status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') GROUP BY 1 HAVING count(*) > 1) x""",
}


def server(**env) -> subprocess.Popen:
    e = {**os.environ, "SETUHAUL_WORKER": "0", "LLM_PROVIDER": "none", **{k: str(v) for k, v in env.items()}}
    log = open(ROOT / "data" / "drill_server.log", "a")
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", str(PORT), "--workers", "2",
                          "--log-level", "warning"], cwd=ROOT, env=e, stdout=log, stderr=log, start_new_session=True)
    for _ in range(100):
        try:
            if httpx.get(f"{BASE}/api/health", timeout=1).status_code in (200, 503):
                return p
        except httpx.HTTPError:
            time.sleep(0.2)
    p.kill()
    raise RuntimeError("drill server did not start")


def stop(p: subprocess.Popen, sig=signal.SIGTERM):
    """Signal the whole server (parent + its worker processes), as a host crash or shutdown would."""
    try:
        os.killpg(p.pid, sig)
    except ProcessLookupError:
        pass
    p.wait(10)
    for _ in range(50):                    # wait until the port is free (workers gone)
        try:
            httpx.get(f"{BASE}/api/health", timeout=0.3)
            time.sleep(0.2)
        except httpx.HTTPError:
            return


def dotenv(*keys):
    vals = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            if k.strip() in keys:
                vals[k.strip()] = v.strip()
    return vals


def client(principal):
    return httpx.Client(base_url=BASE, timeout=30, headers={"Authorization": f"Bearer {mint_dev_token(principal)}"})


def key():
    return {"Idempotency-Key": uuid.uuid4().hex}


def invariants():
    with psycopg.connect(settings.admin_database_url) as c:
        return {k: c.execute(sql).fetchone()[0] for k, sql in INVARIANTS.items()}


def pg(cmd):
    subprocess.run([str(ROOT / "scripts" / "pg_local.sh"), cmd], check=True, capture_output=True)


def drill_db_pause():
    fixture.build("morning")
    p = server()
    drv = client("driver:DRV006")
    try:
        before = httpx.get(f"{BASE}/api/health").status_code
        opts = drv.post("/api/driver/trips/SHP1006/options", json={"earliest_start": "2026-08-04T12:00:00+05:30"}).json()["options"]
        pg("stop")
        t0 = time.monotonic()
        down_health = httpx.get(f"{BASE}/api/health", timeout=20)
        down_cmd = drv.post(f"/api/driver/quotes/{opts[0]['quote_id']}/select", json={"commit": True}, headers=(k := key()))
        down_s = round(time.monotonic() - t0, 1)
        pg("start")
        t1 = time.monotonic()
        while httpx.get(f"{BASE}/api/health", timeout=20).status_code != 200 and time.monotonic() - t1 < 60:
            time.sleep(0.5)
        recovery_s = round(time.monotonic() - t1, 1)
        retry = drv.post(f"/api/driver/quotes/{opts[0]['quote_id']}/select", json={"commit": True}, headers=k)      # same key
        again = drv.post(f"/api/driver/quotes/{opts[0]['quote_id']}/select", json={"commit": True}, headers=k)
        return {"drill": "Database pause (Postgres stopped under a running 2-worker API)",
                "health_before": before, "health_while_down": down_health.status_code, "health_body": down_health.json(),
                "command_while_down": {"status": down_cmd.status_code, "body": down_cmd.json()}, "seconds_to_answer_while_down": down_s,
                "seconds_to_recover_after_restart": recovery_s,
                "retry_same_key_after_recovery": {"status": retry.status_code, "outcome": retry.json().get("outcome")},
                "second_retry": {"replayed": again.json().get("replayed"), "same_appointment": again.json().get("appointment_id") == retry.json().get("appointment_id")},
                "invariants": invariants(),
                "pass": before == 200 and down_health.status_code == 503 and down_cmd.status_code == 503
                        and down_cmd.json()["code"] == "DB_UNAVAILABLE" and retry.json().get("outcome") == "CONFIRMED"
                        and again.json().get("replayed") is True and not any(invariants().values())}
    finally:
        pg("start")
        stop(p)


def stored_guard(turn_id: int) -> str | None:
    """The guard verdict is internal (drivers no longer receive it), so read it from the stored turn."""
    with psycopg.connect(settings.admin_database_url) as c:
        return c.execute("SELECT guard FROM ops.chat_turns WHERE turn_id = %s", (turn_id,)).fetchone()[0]


def drill_model_timeout():
    fixture.build("morning")
    p = server(LLM_PROVIDER="openrouter", OPENROUTER_TIMEOUT_S="0.001", **dotenv("OPENROUTER_API_KEY", "OPENROUTER_MODEL"))
    drv = client("driver:DRV006")
    try:
        cid = drv.post("/api/chat/conversations", json={"shipment_id": "SHP1006"}).json()["conversation_id"]
        v = drv.post(f"/api/chat/conversations/{cid}/messages", json={"text": "Tyre burst, about 90 minutes late"}, headers=key()).json()
        turn = [t for t in v["turns"] if t["role"] == "ASSISTANT"][-1]
        b = drv.post(f"/api/chat/conversations/{cid}/actions", json={"action": "show_options"}, headers=key()).json()
        bt = [t for t in b["turns"] if t["role"] == "ASSISTANT"][-1]
        return {"drill": "Model timeout (OpenRouter timeout forced to 1 ms)", "turn_mode": turn["mode"], "guard": stored_guard(turn["turn_id"]),
                "reply": turn["text"], "degraded_buttons_offered": any(c["type"] == "degraded" for c in turn["cards"]),
                "show_options_button": {"mode": bt["mode"], "cards": [c["type"] for c in bt["cards"]], "text": bt["text"]},
                "pass": turn["mode"] == "DEGRADED" and "TIMEOUT" in (stored_guard(turn["turn_id"]) or "")
                        and any(c["type"] == "options" for c in bt["cards"])}
    finally:
        stop(p)


def drill_model_cap():
    fixture.build("morning")
    p = server(LLM_PROVIDER="openrouter", SETUHAUL_MAX_MODEL_CALLS_PER_CONVERSATION="0", **dotenv("OPENROUTER_API_KEY", "OPENROUTER_MODEL"))
    drv = client("driver:DRV006")
    try:
        cid = drv.post("/api/chat/conversations", json={"shipment_id": "SHP1006"}).json()["conversation_id"]
        v = drv.post(f"/api/chat/conversations/{cid}/messages", json={"text": "Running late"}, headers=key()).json()
        turn = [t for t in v["turns"] if t["role"] == "ASSISTANT"][-1]
        with psycopg.connect(settings.admin_database_url) as c:
            calls = c.execute("SELECT model_calls FROM ops.conversations WHERE conversation_id = %s", (cid,)).fetchone()[0]
        return {"drill": "Model usage cap / quota exhausted (per-conversation cap 0)", "turn_mode": turn["mode"], "guard": stored_guard(turn["turn_id"]),
                "reply": turn["text"], "model_calls_recorded": calls,
                "pass": turn["mode"] == "DEGRADED" and "CAP_REACHED" in (stored_guard(turn["turn_id"]) or "")}
    finally:
        stop(p)


def drill_worker_crash():
    """An ETA is reported (batch job queued for the 5-min window); the server is SIGKILLed; time passes; a new server with
    the background worker runs the overdue job exactly once."""
    fixture.build("morning")
    p = server()
    drv = client("driver:DRV006")
    drv.post("/api/driver/trips/SHP1006/eta", json={"eta_start": "2026-08-04T11:40:00+05:30", "note": "drill"})
    with psycopg.connect(settings.admin_database_url, autocommit=True) as c:
        job = c.execute("SELECT job_id, run_at, state FROM ops.jobs WHERE kind = 'FACILITY_BATCH' ORDER BY job_id DESC LIMIT 1").fetchone()
    stop(p, signal.SIGKILL)                                       # crash, no graceful shutdown
    with psycopg.connect(settings.admin_database_url, autocommit=True) as c:
        c.execute("UPDATE ops.clock SET scenario_now = scenario_now + interval '10 minutes'")      # the window passes while down
    p2 = server(SETUHAUL_WORKER="1")
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            with psycopg.connect(settings.admin_database_url) as c:
                st = c.execute("SELECT state, attempts FROM ops.jobs WHERE job_id = %s", (job[0],)).fetchone()
            if st[0] != "PENDING":
                break
            time.sleep(0.5)
        time.sleep(3)                                             # let both workers' pollers tick several more times
        with psycopg.connect(settings.admin_database_url) as c:
            runs = c.execute("""SELECT count(*) FROM ops.batch_runs WHERE facility_id = 'FAC-JAI-01'
                                AND window_start = %s - interval '5 minutes'""", (job[1],)).fetchone()[0]
            st = c.execute("SELECT state, attempts FROM ops.jobs WHERE job_id = %s", (job[0],)).fetchone()
        return {"drill": "Worker crash (SIGKILL) with a queued batch, restart after the window passed",
                "job_before_crash": job[2], "job_after_restart": st[0], "attempts": st[1], "batch_runs_for_window": runs,
                "pass": job[2] == "PENDING" and st[0] == "DONE" and runs == 1}
    finally:
        stop(p2)


def main() -> int:
    results = []
    for d in (drill_db_pause, drill_model_timeout, drill_model_cap, drill_worker_crash):
        try:
            r = d()
        except Exception as exc:
            r = {"drill": d.__name__, "pass": False, "error": f"{type(exc).__name__}: {exc}"}
        results.append(r)
        print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['drill']}")
    fixture.build("morning")
    OUT.mkdir(parents=True, exist_ok=True)
    doc = {"ran_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "results": results}
    (OUT / "drills.json").write_text(json.dumps(doc, indent=2, default=str, ensure_ascii=False))
    L = ["# Failure drills (M4)", "", f"Run {doc['ran_at_utc']} by `scripts/failure_drills.py` — real servers, real Postgres stop/start, "
         "real SIGKILL. No mocks.", ""]
    for r in results:
        L += [f"## {'PASS' if r['pass'] else 'FAIL'}: {r['drill']}", "", "```json", json.dumps({k: v for k, v in r.items() if k not in ("drill",)},
              indent=2, default=str, ensure_ascii=False)[:3000], "```", ""]
    (OUT / "drills.md").write_text("\n".join(L))
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())

"""Interactive load run (M4): 5 drivers at once, each a full chat journey, through a 4-worker API with the real model.

  python scripts/load_run.py            # test database; live model from .env (OpenRouter :free); zero spend

Answers a different question from the 10-client race: does the system stay correct and usable with a handful of people
chatting at the same time (latency, model errors under free-tier rate limits, double bookings)? Evidence:
evidence/load/load_run.{json,md}.
"""
from __future__ import annotations

import json
import os
import signal
import statistics
import subprocess
import sys
import threading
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
from scripts.failure_drills import INVARIANTS, dotenv  # noqa: E402

PORT = 8791
BASE = f"http://127.0.0.1:{PORT}"
USERS = [("DRV006", "SHP1006", "Tyre was punctured, fixed now. Reaching about 90 minutes late, any slot after 1 pm?"),
         ("DRV012", "SHP1012", "Repair done, I will reach the gate at 11:10. Need unloading after 1 pm."),
         ("DRV013", "SHP1013", "Reaching the gate at 11, delay won't grow. Any slot after 1?"),
         ("DRV001", "SHP1017", "Traffic, reaching around 12:45. What slots are there after 1 pm?"),
         ("DRV014", "SHP1014", "Running 70 minutes late, will arrive 11:25. Anything after 1 pm?")]


def journey(driver, sid, first_msg, out):
    c = httpx.Client(base_url=BASE, timeout=180, headers={"Authorization": f"Bearer {mint_dev_token('driver:' + driver)}"})
    rec = {"driver": driver, "shipment": sid, "steps": [], "errors": []}

    def step(name, fn):
        t = time.perf_counter()
        try:
            r = fn()
            rec["steps"].append({"step": name, "ms": round((time.perf_counter() - t) * 1000), "status": r.status_code})
            return r.json() if r.status_code < 500 else None
        except Exception as exc:
            rec["errors"].append(f"{name}: {type(exc).__name__}")
            return None
    v = step("open chat", lambda: c.post("/api/chat/conversations", json={"shipment_id": sid}))
    cid = v and v["conversation_id"]
    if cid:
        v = step("message", lambda: c.post(f"/api/chat/conversations/{cid}/messages", json={"text": first_msg}, headers={"Idempotency-Key": uuid.uuid4().hex}))
        v = step("show options", lambda: c.post(f"/api/chat/conversations/{cid}/actions", json={"action": "show_options"}, headers={"Idempotency-Key": uuid.uuid4().hex}))
        v = step("choose 1", lambda: c.post(f"/api/chat/conversations/{cid}/actions", json={"action": "choose", "option_number": 1}, headers={"Idempotency-Key": uuid.uuid4().hex}))
        view = c.get(f"/api/chat/conversations/{cid}").json()
        asst = [t for t in view["turns"] if t["role"] == "ASSISTANT"]
        rec["modes"] = [t["mode"] for t in asst]
        cards = [c2["type"] for t in asst for c2 in t["cards"]]
        rec["outcome"] = "CONFIRMED" if "confirmed" in cards else "HELD/AWAITING" if "held" in cards or "awaiting" in cards else \
            "REFUSED" if "refused" in cards else "CASE" if "case" in cards else "OTHER"
        rec["last_reply"] = asst[-1]["text"][:200] if asst else None
    out.append(rec)


def main() -> int:
    fixture.build("morning")
    env = {**os.environ, "SETUHAUL_WORKER": "1", "LLM_PROVIDER": "openrouter", **dotenv("OPENROUTER_API_KEY", "OPENROUTER_MODEL",
                                                                                          "OPENROUTER_FALLBACK_MODELS", "OPENROUTER_REASONING_TOKENS")}
    log = open(ROOT / "data" / "load_server.log", "w")
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", str(PORT), "--workers", "4",
                            "--log-level", "warning"], cwd=ROOT, env=env, stdout=log, stderr=log, start_new_session=True)
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{BASE}/api/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        out, t0 = [], time.perf_counter()
        threads = [threading.Thread(target=journey, args=(*u, out)) for u in USERS]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        wall = round(time.perf_counter() - t0, 1)
    finally:
        os.killpg(srv.pid, signal.SIGTERM)
        srv.wait(10)
    with psycopg.connect(settings.admin_database_url) as c:
        inv = {k: c.execute(sql).fetchone()[0] for k, sql in INVARIANTS.items()}
        confirmed = c.execute("""SELECT count(*) FROM ops.appointments WHERE provenance = 'RUNTIME' AND status = 'CONFIRMED'""").fetchone()[0]
    fixture.build("morning")
    lat = {s: [x["ms"] for r in out for x in r["steps"] if x["step"] == s] for s in ("open chat", "message", "show options", "choose 1")}
    modes = [m for r in out for m in r.get("modes", [])]
    summary = {"users": len(USERS), "wall_s": wall, "errors": sum(len(r["errors"]) for r in out),
               "http_5xx": sum(1 for r in out for x in r["steps"] if x["status"] >= 500),
               "latency_ms": {s: {"median": round(statistics.median(v)), "max": max(v)} for s, v in lat.items() if v},
               "assistant_turns": len(modes), "live_turns": modes.count("LIVE"), "degraded_turns": modes.count("DEGRADED"),
               "outcomes": {r["driver"]: r.get("outcome") for r in out}, "confirmed_bookings": confirmed, "invariants": inv,
               "pass": all(v == 0 for v in inv.values()) and not any(x["status"] >= 500 for r in out for x in r["steps"])}
    doc = {"ran_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "summary": summary, "journeys": out}
    od = ROOT / "evidence" / "load"
    od.mkdir(parents=True, exist_ok=True)
    (od / "load_run.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str))
    L = ["# Interactive load run — 5 concurrent drivers (M4)", "",
         f"Run {doc['ran_at_utc']} · 4-worker API · live model (OpenRouter :free, zero spend) · morning fixture · `scripts/load_run.py`.",
         "Different question from the 10-client race: concurrent *conversations*, not one contended slot.", "",
         "| Measure | Result |", "|---|---|",
         f"| Users / wall time | {summary['users']} / {summary['wall_s']} s |",
         f"| HTTP 5xx / client errors | {summary['http_5xx']} / {summary['errors']} |"]
    L += [f"| Latency: {s} (median / max) | {v['median']} / {v['max']} ms |" for s, v in summary["latency_ms"].items()]
    L += [f"| Assistant turns: LIVE / DEGRADED | {summary['live_turns']} / {summary['degraded_turns']} of {summary['assistant_turns']} |",
          f"| Outcomes | {', '.join(f'{k} {v}' for k, v in summary['outcomes'].items())} |",
          f"| Confirmed bookings / invariant violations | {summary['confirmed_bookings']} / {sum(inv.values())} |",
          f"| **Pass** (no 5xx, no double booking) | **{summary['pass']}** |", "",
          "Latency is dominated by the free model (each chat step is 1–3 model calls); bookings and options are decided in "
          "milliseconds by the backend. Degraded turns, if any, are free-tier rate limits, shown honestly to the driver."]
    (od / "load_run.md").write_text("\n".join(L))
    print(json.dumps(summary, indent=1))
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())

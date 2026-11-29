"""Live model smoke test (acceptance M3-AT1). Needs GEMINI_API_KEY and GEMINI_MODEL in .env or the environment.

Runs the SHP1006 multi-turn chat through the real Gemini API and the real tools on the test database, then
writes a redacted transcript with provider, model, timestamp and correlation id. Without credentials it
records PENDING and exits 2 — it never substitutes a replay.

  python scripts/live_smoke.py
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("SETUHAUL_DB", "setuhaul_test")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
env_file = ROOT / ".env"
if env_file.exists():
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

import psycopg  # noqa: E402
from psycopg_pool import ConnectionPool  # noqa: E402

from app import conversation, fixture  # noqa: E402
from app.booking import Ctx  # noqa: E402
from app.llm import default_adapter  # noqa: E402
from app.settings import settings  # noqa: E402

TURNS = ["Tyre damaged near Shahpura, around 90 minutes late",
         "fixed now, 90 min is total. anything after 7",
         "the second one works, but I must leave by 9"]
OUT = ROOT / "evidence" / "live"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    adapter = default_adapter()
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not adapter.available:
        (OUT / "smoke.json").write_text(json.dumps({"status": "PENDING", "reason": "no model credentials in .env", "checked_at_utc": stamp}, indent=2))
        print("PENDING: set OPENROUTER_API_KEY and OPENROUTER_MODEL (or GEMINI_*) in .env (never paste the key into chat)")
        return 2
    fixture.build("morning")
    cid_run = f"live-{uuid.uuid4().hex[:8]}"
    with ConnectionPool(settings.database_url, min_size=1, max_size=4) as pool, psycopg.connect(settings.admin_database_url) as a:
        cur = a.execute("SELECT * FROM ops.principals WHERE principal_id = 'driver:DRV006'")
        ctx = Ctx(dict(zip([d.name for d in cur.description], cur.fetchone())), cid_run)
        with pool.connection() as conn:
            cid = conversation.start(conn, ctx, "SHP1006")["conversation_id"]
        for t in TURNS:
            conversation.handle_message(pool, ctx, cid, t, uuid.uuid4().hex, adapter)
        cur = a.execute("""SELECT role, text_redacted, mode, provider, model, guard, tool_trace FROM ops.chat_turns
                           WHERE conversation_id = %s ORDER BY turn_id""", (cid,))
        turns = [dict(zip([d.name for d in cur.description], r)) for r in cur.fetchall()]
    assistant = [t for t in turns if t["role"] == "ASSISTANT"]
    tools = [tr["tool"] for t in assistant for tr in (t["tool_trace"] or [])]
    ok = all(t["mode"] == "LIVE" for t in assistant) and "get_options" in tools and len(assistant) >= 2
    result = {"status": "PASS" if ok else "FAIL", "provider": adapter.provider, "model": adapter.model,
              "served_by": getattr(adapter, "served_by", None), "checked_at_utc": stamp,
              "correlation_id": cid_run, "conversation_id": cid, "assistant_modes": [t["mode"] for t in assistant],
              "guards": [t["guard"] for t in assistant if t["guard"]], "tools_called": tools,
              "transcript_redacted": [{"role": t["role"], "text": t["text_redacted"], "mode": t["mode"]} for t in turns]}
    (OUT / "smoke.json").write_text(json.dumps(result, indent=2, default=str))
    print(json.dumps({k: result[k] for k in ("status", "model", "assistant_modes", "tools_called", "guards")}, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

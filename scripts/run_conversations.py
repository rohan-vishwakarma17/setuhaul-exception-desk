"""Replay the scripted conversations through the real tools and export redacted transcripts.

Every transcript is labelled REPLAY: the model's words are scripted; tool calls, feasibility, bookings and
cases are real. Runs against the test database by default so the dev demo is not reset.

  SETUHAUL_DB=setuhaul_test python scripts/run_conversations.py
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

import psycopg  # noqa: E402
from psycopg_pool import ConnectionPool  # noqa: E402

from app import conversation, fixture, worker  # noqa: E402
from app.booking import Ctx  # noqa: E402
from app.llm import ScriptedAdapter  # noqa: E402
from app.settings import settings  # noqa: E402
from tests import scenarios  # noqa: E402

OUT = ROOT / "evidence" / "conversations"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    index = []
    with ConnectionPool(settings.database_url, min_size=1, max_size=4) as pool:
        for name, sc in scenarios.ALL.items():
            fixture.build(sc["fixture"])
            with psycopg.connect(settings.admin_database_url) as a:
                cur = a.execute("SELECT * FROM ops.principals WHERE principal_id = %s", (sc["principal"],))
                p = dict(zip([d.name for d in cur.description], cur.fetchone()))
            run_id = f"replay-{name}-{uuid.uuid4().hex[:6]}"
            ctx = Ctx(p, run_id)
            with pool.connection() as conn:
                cid = conversation.start(conn, ctx, sc["shipment"])["conversation_id"]
            for text, script in sc["turns"]:
                conversation.handle_message(pool, ctx, cid, text, uuid.uuid4().hex, ScriptedAdapter(script, name))
                worker.tick(pool)
            with psycopg.connect(settings.admin_database_url) as a:
                cur = a.execute("""SELECT role, text_redacted, mode, provider, model, guard, tool_trace, correlation_id,
                                   to_char(scenario_ts AT TIME ZONE 'Asia/Kolkata','HH24:MI') AS at
                                   FROM ops.chat_turns WHERE conversation_id = %s ORDER BY turn_id""", (cid,))
                turns = [dict(zip([d.name for d in cur.description], r)) for r in cur.fetchall()]
                case = a.execute("SELECT case_id, trigger, owner_role, status, notification_status FROM ops.cases WHERE conversation_id = %s",
                                 (cid,)).fetchone()
            md = [f"# Conversation replay — {name}\n\n> **REPLAY, not a live model run.** The assistant's words and tool choices are "
                  f"scripted (`tests/scenarios.py`); every tool call ran for real against fixture `{sc['fixture']}` "
                  f"(scenario clock {fixture.FIXTURES[sc['fixture']].strftime('%H:%M')}). Text is PII-redacted. "
                  f"Run `{run_id}`, generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}.\n"]
            for t in turns:
                who = {"DRIVER": "Driver", "ASSISTANT": f"Assistant ({t['mode']})", "OPERATIONS": "Coordinator", "SYSTEM": "Notification"}[t["role"]]
                md.append(f"\n**{t['at']} · {who}:** {t['text_redacted']}\n")
                for tr in t["tool_trace"] or []:
                    res = json.dumps(tr["result"], ensure_ascii=False)
                    md.append(f"\n  - tool `{tr['tool']}`({json.dumps(tr.get('args') or {}, ensure_ascii=False)}) → `{res[:400]}{'…' if len(res) > 400 else ''}`")
                if t["guard"]:
                    md.append(f"\n  - guard: `{t['guard']}`")
            if case:
                md.append(f"\n\n**Case:** {case[0]} · {case[1]} · owner {case[2]} · {case[3]} · notification: {case[4]}\n")
            (OUT / f"{name}.md").write_text("".join(md) + "\n")
            index.append({"scenario": name, "run_id": run_id, "turns": len(turns), "case": case[0] if case else None,
                          "modes": sorted({t["mode"] for t in turns if t["role"] == "ASSISTANT"})})
            print(f"{name}: {len(turns)} turns -> evidence/conversations/{name}.md")
    (OUT / "index.json").write_text(json.dumps({"label": "REPLAY (scripted model, real tools)", "runs": index}, indent=2))


if __name__ == "__main__":
    main()

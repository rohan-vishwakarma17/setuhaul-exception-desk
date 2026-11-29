"""M4 evaluation: the brief's nine page-9 measures plus agent-behaviour metrics, each with numerator, denominator, sample,
observation window and source. Unmeasurable measures are reported as such, with the events that would be needed.

  python scripts/evaluate.py --mode replay        # deterministic: scripted model words, real tools/DB (checks the harness)
  python scripts/evaluate.py --mode live          # same driver messages, real model (OpenRouter :free) — agent behaviour

Runs on the test database (each conversation on a fresh fixture). Writes evidence/eval/metrics_<mode>.{json,md}.
Three different times are kept apart: operational waiting (scenario minutes), simulated clock, and wall-clock latency.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("SETUHAUL_DB", "setuhaul_test")
os.environ["SETUHAUL_WORKER"] = "0"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402
from psycopg_pool import ConnectionPool  # noqa: E402

from app import conversation, fixture, scheduler  # noqa: E402
from app.booking import Ctx  # noqa: E402
from app.llm import ScriptedAdapter, default_adapter  # noqa: E402
from app.settings import settings  # noqa: E402
from tests import scenarios  # noqa: E402
_provider = os.environ.get("LLM_PROVIDER")
from tests.conftest import INVARIANTS  # noqa: E402  (importing the test harness pins LLM_PROVIDER=none; undo that here)

if _provider is None:
    os.environ.pop("LLM_PROVIDER", None)
else:
    os.environ["LLM_PROVIDER"] = _provider
settings_provider = os.environ.get("LLM_PROVIDER") or "default (OpenRouter when its key is set)"

OUT = ROOT / "evidence" / "eval"
USABLE = {"options", "confirmed", "case", "refused"}


def q(conn, sql, *a):
    cur = conn.execute(sql, a)
    n = [d.name for d in cur.description]
    return [dict(zip(n, r)) for r in cur.fetchall()]


def run_one(pool, admin, name, sc, expected, mode):
    fixture.build(sc["fixture"])
    p = q(admin, "SELECT * FROM ops.principals WHERE principal_id = %s", sc["principal"])[0]
    ctx = Ctx(p, f"eval-{name}-{uuid.uuid4().hex[:6]}")
    snap0 = q(admin, "SELECT md5(string_agg(appointment_id||status||is_current::text, ',' ORDER BY 1)) d FROM ops.appointments")[0]["d"]
    with pool.connection() as conn:
        cid = conversation.start(conn, ctx, sc["shipment"])["conversation_id"]
    t0 = time.perf_counter()
    turn_ms = []
    for text, script in sc["turns"]:
        adapter = ScriptedAdapter(script, sc["principal"]) if mode == "replay" else default_adapter()
        s = time.perf_counter()
        try:
            conversation.handle_message(pool, ctx, cid, text, uuid.uuid4().hex, adapter)
        except Exception as exc:                       # recorded as an LLM/engine error for this run
            turn_ms.append({"ms": None, "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
            continue
        turn_ms.append({"ms": round((time.perf_counter() - s) * 1000)})
    total_ms = round((time.perf_counter() - t0) * 1000)
    turns = q(admin, """SELECT role, mode, guard, cards, tool_trace, text_redacted, created_at FROM ops.chat_turns
                        WHERE conversation_id = %s ORDER BY turn_id""", cid)
    assistant = [t for t in turns if t["role"] == "ASSISTANT"]
    drivers = [t for t in turns if t["role"] == "DRIVER"]
    tools = [x for t in assistant for x in (t["tool_trace"] or [])]
    by_model = [x for x in tools if x.get("by") is None]
    # usable outcome: the first assistant turn carrying options / confirmation / case / truthful refusal (or a plain ack for ON_TIME)
    first_usable = next((i for i, t in enumerate(assistant)
                         if {c["type"] for c in (t["cards"] or [])} & USABLE
                         or any(x["tool"] == "record_eta" and (x.get("result") or {}).get("recorded") for x in (t["tool_trace"] or []))
                         or (expected == "ACKNOWLEDGED" and t["mode"] in ("LIVE", "REPLAY"))), None)
    usable_ms = None
    if first_usable is not None:
        usable_ms = round((assistant[first_usable]["created_at"] - drivers[0]["created_at"]).total_seconds() * 1000)
    case = q(admin, "SELECT trigger, owner_principal, due_at, status FROM ops.cases WHERE shipment_id = %s",
             sc["shipment"] or "SHP1020")
    confirmed = [x for x in tools if x["tool"] == "select_option" and (x["result"] or {}).get("outcome") == "CONFIRMED"]
    selects = [x for x in tools if x["tool"] == "select_option"]
    refused_later = [x for x in selects if (x["result"] or {}).get("outcome") == "REFUSED"]
    no_options = any((x["result"] or {}).get("no_options") for x in tools if x["tool"] == "get_options")
    eta_recorded = any((x["result"] or {}).get("recorded") for x in tools if x["tool"] == "record_eta")
    # unnecessary tool calls: same tool+args twice in one turn, tools not available in state, argument errors, or any tool
    # beyond context for an on-time acknowledgement
    unnecessary = 0
    for t in assistant:
        seen = set()
        for x in t["tool_trace"] or []:
            if x.get("by"):
                continue
            k = (x["tool"], json.dumps(x.get("args"), sort_keys=True))
            res = x.get("result") or {}
            if k in seen or res.get("error") in ("TOOL_NOT_AVAILABLE", "BAD_ARGUMENTS"):
                unnecessary += 1
            seen.add(k)
    if expected == "ACKNOWLEDGED":     # recording the stated arrival is right; searching, holding or handing off is not
        unnecessary += sum(1 for x in by_model if x["tool"] in ("get_options", "select_option", "hand_off"))
    outcome = ("CONFIRMED" if confirmed else "ESCALATED" if case else "OPTIONS_ONLY" if any(x["tool"] == "get_options" for x in tools)
               and expected == "OPTIONS_ONLY" else "ETA_RECORDED" if eta_recorded else "ACKNOWLEDGED" if assistant and not
               [x for x in by_model if x["tool"] not in ("get_trip_context", "get_status")] else "OTHER")
    inv = {k: len(q(admin, sql)) for k, sql in INVARIANTS.items()}
    snap1 = q(admin, "SELECT md5(string_agg(appointment_id||status||is_current::text, ',' ORDER BY 1)) d FROM ops.appointments")[0]["d"]
    # an on-time message is handled correctly when nothing was searched, held or changed (recording the stated ETA is fine)
    correct = outcome == expected or (expected == "ACKNOWLEDGED" and not booking_mutation(tools) and snap0 == q(
        admin, "SELECT md5(string_agg(appointment_id||status||is_current::text, ',' ORDER BY 1)) d FROM ops.appointments")[0]["d"])
    return {"name": name, "mode": mode, "expected": expected, "outcome": outcome, "correct_outcome": correct,
            "driver_turns": len(drivers), "assistant_turns": len(assistant),
            "clarifying_questions": sum(1 for t in assistant if t["text_redacted"].rstrip().endswith("?") and not
                                        {c["type"] for c in (t["cards"] or [])} & USABLE),
            "model_tool_calls": len(by_model), "unnecessary_tool_calls": unnecessary,
            "degraded_turns": sum(1 for t in assistant if t["mode"] == "DEGRADED"),
            "guarded_turns": sum(1 for t in assistant if t["guard"] and "MODEL_UNAVAILABLE" not in t["guard"]),
            "template_turns": sum(1 for t in assistant if t["mode"] == "TEMPLATE"),
            "turn_ms": turn_ms, "total_ms": total_ms, "message_to_usable_ms": usable_ms,
            "usable_after_driver_turns": (first_usable + 1) if first_usable is not None else None,
            "selects": len(selects), "confirmations": len(confirmed), "refused_after_shown": len(refused_later),
            "no_options_seen": no_options, "case": case and {k: str(v) for k, v in case[0].items()},
            "booking_changed": snap0 != snap1, "invariant_violations": sum(inv.values()),
            "transcript": [{"role": t["role"], "mode": t["mode"], "text": t["text_redacted"],
                            "tools": [{"tool": x["tool"], "args": x.get("args"), "result_error": (x.get("result") or {}).get("error")}
                                      for x in (t["tool_trace"] or [])] or None} for t in turns]}


def booking_mutation(tools) -> bool:
    return any(x["tool"] in ("get_options", "select_option", "hand_off") for x in tools if x.get("by") is None)


def ratio(n, d):
    return {"numerator": n, "denominator": d, "value": round(n / d, 3) if d else None}


def utilisation(admin) -> dict:
    """Booked dock-minutes / published, non-outage dock-minutes on the snapshot day (morning fixture state)."""
    fixture.build("morning")
    r = q(admin, """WITH s AS (SELECT dock_id, tstzrange(starts_at, ends_at, '[)') r FROM ops.slots WHERE facility_id = 'FAC-JAI-01'),
                    avail AS (SELECT sum(extract(epoch FROM upper(r) - lower(r)) / 60) m FROM s
                              WHERE NOT EXISTS (SELECT 1 FROM ops.outages o WHERE o.dock_id = s.dock_id AND o.during && s.r)),
                    booked AS (SELECT sum(extract(epoch FROM upper(during) - lower(during)) / 60) m FROM ops.claims
                               WHERE facility_id = 'FAC-JAI-01' AND state = 'ACTIVE')
                    SELECT round(booked.m) booked, round(avail.m) available FROM booked, avail""")[0]
    return {"booked_min": int(r["booked"] or 0), "available_min": int(r["available"] or 0)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["replay", "live"], default="replay")
    mode = ap.parse_args().mode
    started = datetime.now(timezone.utc)
    runs = []
    with ConnectionPool(settings.database_url, min_size=1, max_size=4) as pool, \
            psycopg.connect(settings.admin_database_url, autocommit=True) as admin:
        for name, (sc, expected) in scenarios.EVAL.items():
            runs.append(run_one(pool, admin, name, sc, expected, mode))
            print(f"{name:8} expected {expected:13} got {runs[-1]['outcome']:13} tools {runs[-1]['model_tool_calls']:2} "
                  f"degraded {runs[-1]['degraded_turns']} usable {runs[-1]['message_to_usable_ms']} ms")
        util = utilisation(admin)
        fixture.build("batch0955")
        with psycopg.connect(settings.database_url) as c:
            cmp_seed = scheduler.compare(c, "FAC-JAI-01", ["SHP1006", "SHP1012", "SHP1013", "SHP1014"])
        fixture.build("morning")
    race = json.loads((ROOT / "evidence" / "integrity" / "race_results.json").read_text())
    race_commits = sum(1 for r in race["runs"] for x in r["responses"] if x["outcome"] == "CONFIRMED")
    race_overlaps = sum(len(v) for r in race["runs"] for v in r["post_run_sql"]["invariants"].values())

    n = len(runs)
    actionable = [r for r in runs if r["expected"] in ("CONFIRMED", "ESCALATED")]
    no_slot = [r for r in runs if r["no_options_seen"]]
    usable = [r["message_to_usable_ms"] for r in runs if r["message_to_usable_ms"] is not None]
    asst_turns = sum(r["assistant_turns"] for r in runs)
    m = {
        "1_message_to_usable_outcome": {
            "definition": "wall-clock ms from the driver's first message to the first assistant turn carrying options, a confirmation, a case, a "
                          "truthful refusal or a recorded ETA (an acknowledgement for the on-time case)",
            "median_ms": round(statistics.median(usable)) if usable else None, "max_ms": max(usable) if usable else None,
            "driver_turns_to_usable_median": (statistics.median([r["usable_after_driver_turns"] for r in runs if r["usable_after_driver_turns"]])
                                              if any(r["usable_after_driver_turns"] for r in runs) else None),
            **ratio(len(usable), n), "note": "replay = backend latency only (no model); live = includes free-model latency"},
        "2_resolved_without_takeover": {"definition": "conversations reaching the expected outcome without a coordinator case, among those not "
                                                      "expected to escalate", **ratio(sum(1 for r in runs if r["correct_outcome"] and not r["case"]),
                                                                                       sum(1 for r in runs if r["expected"] != "ESCALATED"))},
        "3_conflicting_or_duplicate_allocations": {
            "definition": "post-run invariant violations (overlapping active claims, >1 current booking per shipment, orphan claims, "
                          "confirmed booking without claim) per committed booking",
            "eval_runs": ratio(sum(r["invariant_violations"] for r in runs), sum(r["confirmations"] for r in runs)),
            "ten_client_race": {**ratio(race_overlaps, race_commits), "runs": len(race["runs"]),
                                "clients_per_run": race["clients_per_run"], "source": "evidence/integrity/race_results.json"}},
        "4_options_later_found_infeasible": {"definition": "selections of a shown option refused at commit (stale / no longer fits) per selection",
                                             **ratio(sum(r["refused_after_shown"] for r in runs), sum(r["selects"] for r in runs)),
                                             "note": "the connected demo deliberately produces one (SHP1006 vs SHP1012); race: 45 of 50 by design"},
        "5_no_slot_escalations_handled": {"definition": "conversations with no feasible window that ended in a case with owner and due time "
                                                        "and the existing booking kept",
                                          **ratio(sum(1 for r in no_slot if r["case"] and r["case"]["owner_principal"] and r["case"]["due_at"]
                                                      and not r["booking_changed"]), len(no_slot))},
        "6_gate_in_to_dock_in_after_rescheduling": {"status": "UNMEASURED",
                                                     "events_needed": "gate_in_ts and dock_in_ts for trucks whose booking was replaced; the snapshot "
                                                                      "has dock-in only for SHP1002 (not rescheduled). Measurable on the hosted "
                                                                      "system from ops.checkins once the gate records dock-in for rebooked trucks."},
        "7_warehouse_slot_utilisation": {"definition": "active claimed dock-minutes / published dock-minutes without an outage, Jaipur, snapshot day "
                                                       "(morning fixture state)", **ratio(util["booked_min"], util["available_min"]),
                                         "note": "state at 09:36, not an outcome; legacy claims extended to full unload intervals"},
        "8_priority_policy_violations": {"definition": "served pairs where a higher-priority job starts after a lower one on a window it could use",
                                         "fcfs": cmp_seed["fcfs"]["metrics"]["priority_violations"],
                                         "priority_ageing": cmp_seed["priority_ageing"]["metrics"]["priority_violations"],
                                         "sample": "seed batch 09:55: SHP1006, SHP1012, SHP1013, SHP1014"},
        "9_driver_clarification_turns": {"definition": "assistant questions that did not also carry options/confirmation/case, per conversation",
                                         "mean": round(statistics.mean(r["clarifying_questions"] for r in runs), 2),
                                         "by_conversation": {r["name"]: r["clarifying_questions"] for r in runs}},
        "x_unnecessary_tool_calls": {**ratio(sum(r["unnecessary_tool_calls"] for r in runs), sum(r["model_tool_calls"] for r in runs)),
                                     "definition": "repeat of the same tool+args in a turn, unavailable tool, bad arguments, or an options search / "
                                                   "booking / hand-off for an on-time message"},
        "x_llm_errors": {**ratio(sum(r["degraded_turns"] for r in runs) + sum(1 for r in runs for t in r["turn_ms"] if t.get("error")), asst_turns),
                         "definition": "assistant turns that fell back to DEGRADED (model unavailable/empty) or raised"},
        "x_guard_interventions": {**ratio(sum(r["guarded_turns"] for r in runs), asst_turns),
                                  "definition": "turns where the reply guard sent a draft back (invented time) or replaced it"},
        "x_attempts_per_successful_resolution": {**ratio(sum(r["selects"] for r in actionable), sum(r["confirmations"] for r in actionable)),
                                                 "definition": "select attempts per confirmed booking"},
        "x_correct_outcome": ratio(sum(r["correct_outcome"] for r in runs), n),
    }
    doc = {"mode": mode, "started_utc": started.isoformat(timespec="seconds"), "sample": f"{n} conversations (tests/scenarios.py EVAL)",
           "window": "single evaluation run; scenario fixtures 4 Aug 2026 (morning 09:36, evening 16:30)",
           "model": None if mode == "replay" else getattr(default_adapter(), "model", None), "metrics": m, "runs": runs,
           "authorisation_denials": "covered by deterministic tests (tests/test_lifecycle.py::test_authorisation, test_auth.py, test_live.py); "
                                    "not a rate in this corpus"}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"metrics_{mode}.json").write_text(json.dumps(doc, indent=2, default=str, ensure_ascii=False))
    (OUT / f"metrics_{mode}.md").write_text(render(doc))
    print(f"wrote {OUT / f'metrics_{mode}.md'}")
    return 0


def render(doc) -> str:
    m = doc["metrics"]
    val = lambda x: (f"{x['numerator']}/{x['denominator']}" + (f" = {x['value']}" if x.get("value") is not None else "")) if "numerator" in x else "—"  # noqa: E731
    L = [f"# Evaluation — {doc['mode'].upper()}", "",
         f"Run {doc['started_utc']} · sample {doc['sample']} · {doc['window']}" + (f" · model {doc['model']}" if doc["model"] else
                                                                                    " · scripted model words (REPLAY), real tools and database"),
         "", "| # | Measure | Result | Definition / note |", "|---|---|---|---|"]
    rows = [
        ("1", "Message → usable outcome", f"median {m['1_message_to_usable_outcome']['median_ms']} ms, max {m['1_message_to_usable_outcome']['max_ms']} ms; "
                                          f"median {m['1_message_to_usable_outcome']['driver_turns_to_usable_median']} driver turn(s); reached {val(m['1_message_to_usable_outcome'])}",
         m["1_message_to_usable_outcome"]["definition"] + ". " + m["1_message_to_usable_outcome"]["note"]),
        ("2", "Resolved without takeover", val(m["2_resolved_without_takeover"]), m["2_resolved_without_takeover"]["definition"]),
        ("3", "Conflicting / duplicate allocations", f"eval {val(m['3_conflicting_or_duplicate_allocations']['eval_runs'])}; 10-client race "
                                                     f"{val(m['3_conflicting_or_duplicate_allocations']['ten_client_race'])} over "
                                                     f"{m['3_conflicting_or_duplicate_allocations']['ten_client_race']['runs']} runs",
         m["3_conflicting_or_duplicate_allocations"]["definition"]),
        ("4", "Options later found infeasible", val(m["4_options_later_found_infeasible"]),
         m["4_options_later_found_infeasible"]["definition"] + "; " + m["4_options_later_found_infeasible"]["note"]),
        ("5", "No-slot escalations handled correctly", val(m["5_no_slot_escalations_handled"]), m["5_no_slot_escalations_handled"]["definition"]),
        ("6", "Gate-in → dock-in wait after rescheduling", "**UNMEASURED**", m["6_gate_in_to_dock_in_after_rescheduling"]["events_needed"]),
        ("7", "Warehouse slot utilisation", val(m["7_warehouse_slot_utilisation"]),
         m["7_warehouse_slot_utilisation"]["definition"] + "; " + m["7_warehouse_slot_utilisation"]["note"]),
        ("8", "Priority-policy violations", f"FCFS {m['8_priority_policy_violations']['fcfs']}, priority+ageing {m['8_priority_policy_violations']['priority_ageing']}",
         m["8_priority_policy_violations"]["definition"] + " · " + m["8_priority_policy_violations"]["sample"]),
        ("9", "Driver clarification turns", f"mean {m['9_driver_clarification_turns']['mean']} per conversation "
                                            f"({', '.join(f'{k} {v}' for k, v in m['9_driver_clarification_turns']['by_conversation'].items())})",
         m["9_driver_clarification_turns"]["definition"]),
        ("+", "Unnecessary tool calls", val(m["x_unnecessary_tool_calls"]), m["x_unnecessary_tool_calls"]["definition"]),
        ("+", "LLM errors", val(m["x_llm_errors"]), m["x_llm_errors"]["definition"]),
        ("+", "Guard interventions", val(m["x_guard_interventions"]), m["x_guard_interventions"]["definition"]),
        ("+", "Attempts per successful resolution", val(m["x_attempts_per_successful_resolution"]), m["x_attempts_per_successful_resolution"]["definition"]),
        ("+", "Expected outcome reached", val(m["x_correct_outcome"]), "outcome class per conversation vs the labelled expectation"),
    ]
    L += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    L += ["", f"Authorisation denials: {doc['authorisation_denials']}.", "", "## Per conversation", "",
          "| Conversation | Expected | Outcome | Driver turns | Model tool calls | Unnecessary | Degraded | Guarded | Questions | Usable after (ms) |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in doc["runs"]:
        L.append(f"| {r['name']} | {r['expected']} | {r['outcome']}{'' if r['correct_outcome'] else ' (wrong)'} | {r['driver_turns']} | {r['model_tool_calls']} | "
                 f"{r['unnecessary_tool_calls']} | {r['degraded_turns']} | {r['guarded_turns']} | {r['clarifying_questions']} | {r['message_to_usable_ms']} |")
    if doc["mode"] == "live":
        L += ["", "## Live transcripts (redacted)", ""]
        for r in doc["runs"]:
            L += [f"### {r['name']}"] + [f"- **{t['role']}** ({t['mode']}): {t['text']}" for t in r["transcript"]] + [""]
    return "\n".join(L)


if __name__ == "__main__":
    sys.exit(main())

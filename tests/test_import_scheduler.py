"""M2-AT1 (import parity, idempotent) and decisions 7/8 (two policies, same inputs, proposals only)."""
import json
import subprocess
import sys
from datetime import datetime

from app import fixture, scheduler
from tests.conftest import ROOT, q

T = lambda h: datetime.fromisoformat(f"2026-08-04T{h}:00+05:30")  # noqa: E731
FOUR = ["SHP1006", "SHP1012", "SHP1013", "SHP1014"]


def test_import_is_idempotent_and_parity_holds():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "import_pg.py")], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "noop (same seed already imported)" in r.stdout and "IMPORT PARITY PASS" in r.stdout


def test_fixture_records_every_derivation(db):
    fixture.build("morning")
    log = {(x["kind"], x["entity_id"]) for x in q(db, "SELECT kind, entity_id FROM ops.fixture_log")}
    assert ("DERIVED_STATE", "APT1018") in log and ("EXCLUDED_LATER", "APT1014A") in log
    assert ("QUARANTINED", "APT1012A") in log and ("FLAG", "APT1005") in log
    assert all(p["provenance"] for p in q(db, "SELECT provenance FROM ops.appointments"))


def test_policies_on_seed_batch_and_disruption(db):
    fixture.build("batch0955")
    before = q(db, "SELECT (SELECT count(*) FROM ops.holds) h, (SELECT count(*) FROM ops.appointments) a, (SELECT count(*) FROM ops.outages) o")
    seed = scheduler.compare(db, "FAC-JAI-01", FOUR)
    disrupted = scheduler.compare(db, "FAC-JAI-01", FOUR, [("DOCK-JAI-D3", T("13:00"), T("14:00")),
                                                           ("DOCK-JAI-D4", T("13:00"), T("14:00"))])
    after = q(db, "SELECT (SELECT count(*) FROM ops.holds) h, (SELECT count(*) FROM ops.appointments) a, (SELECT count(*) FROM ops.outages) o")
    assert before == after                                         # planning never books (or leaks what-if outages)

    # seed batch: every standard dock's first usable window is 13:00 -> a tie on every metric
    assert seed["fcfs"]["metrics"] == seed["priority_ageing"]["metrics"]
    assert seed["fcfs"]["released_pending"] == ["SHP1013", "SHP1014"]  # their pending legacy requests are re-planned

    f, p = disrupted["fcfs"]["metrics"], disrupted["priority_ageing"]["metrics"]
    assert f["served"] == p["served"] == 4
    assert f["priority_violations"] == 3 and p["priority_violations"] == 0
    assert p["weighted_delay_min"] < f["weighted_delay_min"]
    jobs = {j["shipment_id"]: j for j in disrupted["priority_ageing"]["jobs"]}
    assert jobs["SHP1014"]["local"].startswith("13:00")
    assert jobs["SHP1006"]["reason_codes"] == ["YIELDED_TO_PROTECT_LATER_DEADLINE"]
    assert "NEEDS_DRIVER_LATEST" in jobs["SHP1012"]["reason_codes"]   # the deadline being protected is itself unconfirmed

    out = ROOT / "evidence" / "scheduler"
    out.mkdir(parents=True, exist_ok=True)
    (out / "comparison.json").write_text(json.dumps({"seed_batch_0955": seed, "what_if_D3_D4_out_13_14": disrupted}, indent=2, default=str))

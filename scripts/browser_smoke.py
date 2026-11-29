"""Browser smoke tests (M4) with real Chromium, plus the screenshots used in the README.

  python scripts/browser_smoke.py local    # local 4-worker server, dev sign-in, model off (deterministic)
  python scripts/browser_smoke.py hosted   # the deployed site: driver phone OTP (Supabase test number) + coordinator email login

Hosted credentials come from .env (SUPABASE_TEST_EMAIL/PASSWORD) and data/private/driver_test_logins.csv; nothing is printed.
Screenshots: docs/screenshots/<target>-*.png (contain the academy's dummy data — keep private until redistribution is confirmed).
Evidence: evidence/browser/smoke_<target>.json.
"""
from __future__ import annotations

import csv
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("SETUHAUL_DB", "setuhaul_test")
os.environ.setdefault("SETUHAUL_ENV", "test")
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

SHOTS = ROOT / "docs" / "screenshots"
HOSTED = "https://setuhaul-exception-desk.vercel.app"
PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True}


def dotenv():
    out = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class Run:
    def __init__(self, target):
        self.target, self.checks = target, []

    def check(self, name, fn):
        t = time.perf_counter()
        try:
            fn()
            self.checks.append({"check": name, "pass": True, "s": round(time.perf_counter() - t, 1)})
        except Exception as exc:
            self.checks.append({"check": name, "pass": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
        print(("PASS " if self.checks[-1]["pass"] else "FAIL ") + name)

    def shot(self, page, name):
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{self.target}-{name}.png"), full_page=False)


def local(run: Run):
    from app import fixture
    fixture.build("morning")
    port = 8792
    env = {**os.environ, "SETUHAUL_WORKER": "1", "LLM_PROVIDER": "none"}
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", str(port), "--workers", "4",
                            "--log-level", "warning"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           start_new_session=True)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            staff = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
            run.check("coordinator dev sign-in → exceptions board", lambda: (
                staff.goto(base + "/"), staff.get_by_role("button", name="Coordinator FAC-JAI-01").first.click(),
                expect(staff.get_by_text("Exceptions")).to_be_visible(timeout=15000), staff.wait_for_timeout(1500), run.shot(staff, "coordinator-board")))
            run.check("manage tab lists shipments", lambda: (
                staff.get_by_role("navigation", name="Sections").get_by_role("link", name="Manage").click(), expect(staff.get_by_text("SHP1006").first).to_be_visible(timeout=15000),
                run.shot(staff, "manage")))
            drv = b.new_context(**PHONE).new_page()
            run.check("driver page: pick DRV006, choose trip, send a message, get a reply", lambda: (
                drv.goto(base + "/driver"), drv.get_by_role("button", name="DRV006").first.click(),
                drv.get_by_role("button", name="ORD-260804-006").first.click(),
                drv.get_by_placeholder("Type a message").fill("Tyre punctured near Shahpura, about 90 minutes late"),
                drv.get_by_role("button", name="Send").click(),
                expect(drv.get_by_text("Tyre punctured near Shahpura")).to_be_visible(timeout=15000),
                expect(drv.locator(".bubble.bot").last).to_be_visible(timeout=30000),
                run.shot(drv, "driver-chat")))
            run.check("driver taps Show options → option cards", lambda: (
                drv.get_by_role("button", name="Show options").last.click(), drv.wait_for_timeout(2500),
                expect(drv.get_by_text("13:00").first).to_be_visible(timeout=20000), run.shot(drv, "driver-options")))
            run.check("coordinator Driver chats shows that chat with transcript", lambda: (
                staff.get_by_role("navigation", name="Sections").get_by_role("link", name="Driver chats").click(),
                expect(staff.get_by_text("Manoj Sharma").first).to_be_visible(timeout=15000), staff.get_by_text("Manoj Sharma").first.click(),
                expect(staff.get_by_text("Tyre punctured near Shahpura").first).to_be_visible(timeout=15000), run.shot(staff, "driver-chats")))
            b.close()
    finally:
        os.killpg(srv.pid, signal.SIGTERM)
        srv.wait(10)
        fixture.build("morning")


def hosted(run: Run):
    env = dotenv()
    d = next(r for r in csv.DictReader(open(ROOT / "data" / "private" / "driver_test_logins.csv")) if r["driver_id"] == "DRV012")
    with sync_playwright() as p:
        b = p.chromium.launch()
        drv = b.new_context(**PHONE).new_page()
        run.check("hosted /driver: phone + code sign-in (Supabase test number)", lambda: (
            drv.goto(HOSTED + "/driver"), drv.locator("#ph").fill(d["phone_for_login"].replace("+91", "")),
            drv.get_by_role("button", name="Send code").click(), drv.locator("#otp").fill(d["otp_code"]),
            drv.get_by_role("button", name="Sign in").click(), expect(drv.get_by_placeholder("Type a message")).to_be_visible(timeout=30000),
            run.shot(drv, "driver-signed-in")))
        def live_reply():
            drv.wait_for_timeout(2000)                              # let the chat finish loading
            mine, bots = drv.locator(".bubble.me").count(), drv.locator(".bubble.bot").count()
            msg = f"Mera tyre theek ho gaya, 11:10 tak gate pe pahunch jaunga. 1 baje ke baad slot milega? (check {time.strftime('%H%M%S')})"
            drv.get_by_placeholder("Type a message").fill(msg)
            expect(drv.get_by_role("button", name="Send")).to_be_enabled(timeout=30000)
            drv.get_by_role("button", name="Send").click()
            drv.wait_for_function(f"() => document.querySelectorAll('.bubble.me').length > {mine}", timeout=30000)
            drv.wait_for_function(f"() => document.querySelectorAll('.bubble.bot').length > {bots}", timeout=150000)
            drv.wait_for_timeout(1500)
            run.shot(drv, "driver-live-reply")
        run.check("hosted driver chat: live model replies", live_reply)
        staff = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
        run.check("hosted coordinator: email sign-in → exceptions board", lambda: (
            staff.goto(HOSTED + "/"), staff.locator("#em").fill(env["SUPABASE_TEST_EMAIL"]), staff.locator("#pw").fill(env["SUPABASE_TEST_PASSWORD"]),
            staff.get_by_role("button", name="Sign in").click(), expect(staff.get_by_text("Exceptions")).to_be_visible(timeout=30000),
            expect(staff.get_by_text("Loading…")).to_have_count(0, timeout=60000), staff.wait_for_timeout(1000),
            run.shot(staff, "coordinator-board")))
        run.check("hosted coordinator: Driver chats shows the driver's chat", lambda: (
            staff.get_by_role("navigation", name="Sections").get_by_role("link", name="Driver chats").click(),
            expect(staff.get_by_text("Arjun Das").first).to_be_visible(timeout=30000), staff.get_by_text("Arjun Das").first.click(),
            expect(staff.get_by_text("Mera tyre theek ho gaya").first).to_be_visible(timeout=20000), run.shot(staff, "driver-chats")))
        run.check("hosted coordinator: Manage", lambda: (
            staff.get_by_role("navigation", name="Sections").get_by_role("link", name="Manage").click(), expect(staff.get_by_text("SHP1012").first).to_be_visible(timeout=20000),
            run.shot(staff, "manage")))
        run.check("driver account refused on the coordinator portal", lambda: (
            drv.goto(HOSTED + "/"), expect(drv.locator("#em")).to_be_visible(timeout=15000)))
        b.close()


def main() -> int:
    target = sys.argv[1] if len(sys.argv) > 1 else "local"
    run = Run(target)
    (local if target == "local" else hosted)(run)
    out = ROOT / "evidence" / "browser"
    out.mkdir(parents=True, exist_ok=True)
    doc = {"target": target, "ran_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "checks": run.checks,
           "screenshots": sorted(str(x.relative_to(ROOT)) for x in SHOTS.glob(f"{target}-*.png"))}
    (out / f"smoke_{target}.json").write_text(json.dumps(doc, indent=2))
    return 0 if all(c["pass"] for c in run.checks) else 1


if __name__ == "__main__":
    sys.exit(main())

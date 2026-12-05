"""Reset to today now, with the presentation cast (app/demo_cast.py): 13 extra drivers and 14 trips.

  python scripts/demo_extras.py            # local dev database
  python scripts/demo_extras.py --hosted   # hosted Supabase database + registers the drivers' test phone numbers

The hosted site already rebuilds the cast on every daily reload (SETUHAUL_DEMO_CAST=1); run this shortly before a
presentation so the story clock restarts at 09:36, or once after adding drivers to CAST so their phone numbers work.
Driver test codes are kept in data/private/driver_test_logins.csv (git-ignored) and published in the README;
nothing secret is printed. Writes a presenter's cheat sheet to data/private/demo_cast.md.
"""
from __future__ import annotations

import csv
import os
import secrets
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
HOSTED = "--hosted" in sys.argv
if HOSTED:
    from scripts.deploy import dotenv, urls
    _session, _, _ = urls(dotenv())
    os.environ["ADMIN_DATABASE_URL"] = os.environ["DATABASE_URL"] = _session
os.environ["SETUHAUL_DEMO_CAST"] = "1"

import psycopg  # noqa: E402

from app import demo_cast, live  # noqa: E402
from app.feasibility import IST  # noqa: E402
from app.settings import pg_kwargs, settings  # noqa: E402

LOGINS = ROOT / "data" / "private" / "driver_test_logins.csv"
CHEATSHEET = ROOT / "data" / "private" / "demo_cast.md"


def main() -> None:
    print(f"target: {'HOSTED Supabase' if HOSTED else 'local dev database'}")
    out = live.reload_day()
    c = out["demo_cast"]
    print(f"1/3 base reloaded for {out['day']} · clock {out['story_clock_now']} · {out['feed_items']} seed events queued; "
          f"cast: {c['cleared_trips']} old trips removed, {c['drivers']} drivers, {c['trips']} trips ({c['booked']} booked)")
    with psycopg.connect(settings.admin_database_url, **pg_kwargs(settings.admin_database_url)) as conn:
        trips = conn.execute("""SELECT s.shipment_id, s.driver_id, d.display_name, d.phone, s.destination_facility_id, s.load_weight_kg,
                                s.required_dock_type, s.priority_code, s.current_status,
                                COALESCE(a.status, h.state), k.dock_code, COALESCE(lower(a.service), lower(h.service))
                                FROM ops.shipments s JOIN ops.drivers d USING (driver_id)
                                LEFT JOIN ops.appointments a ON a.shipment_id = s.shipment_id AND a.is_current
                                LEFT JOIN ops.holds h ON h.shipment_id = s.shipment_id AND h.state = 'AWAITING_WAREHOUSE'
                                LEFT JOIN ops.docks k ON k.dock_id = COALESCE(a.dock_id, h.dock_id)
                                WHERE s.order_reference LIKE %s ORDER BY s.order_reference""", (demo_cast.REF + "%",)).fetchall()
    stories = demo_cast.trips(datetime.now(IST))
    for t, st in zip(trips, stories):
        appt = f"{t[9]} {t[10]} {t[11].astimezone(IST):%d %b %H:%M}" if t[9] else "no booking"
        print(f"    {t[0]} {t[1]} {t[2]:<18} {t[4][4:7]} {t[5]:>6,} kg {t[7]:<8} {t[8]:<10} {appt:<36} {st['story']}")
    codes = register_logins(sorted({(t[1], t[2], t[3]) for t in trips}))
    write_cheatsheet(trips, stories, codes)
    print(f"3/3 cheat sheet: {CHEATSHEET.relative_to(ROOT)} (git-ignored)")


def register_logins(cast: list[tuple]) -> dict:
    """Hosted only: give every cast driver a test code (kept if already set) and push all test numbers to Supabase."""
    rows = list(csv.DictReader(LOGINS.open())) if LOGINS.exists() else []
    have = {r["driver_id"]: r for r in rows}
    if not HOSTED:
        print("2/3 local run: test logins and Supabase phone auth not touched")
        return {}
    for did, name, phone in cast:
        if did not in have or have[did]["phone_for_login"] != phone:
            have[did] = {"driver_id": did, "name": name, "phone_for_login": phone, "otp_code": f"{secrets.randbelow(900000) + 100000}"}
    rows = sorted(have.values(), key=lambda r: r["driver_id"])
    with LOGINS.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["driver_id", "name", "phone_for_login", "otp_code"])
        w.writeheader()
        w.writerows(rows)
    import httpx
    env = dotenv()
    token, url = env.get("SUPABASE_ACCESS_TOKEN"), env["SUPABASE_URL"].rstrip("/")
    if not token:
        print("2/3 SUPABASE_ACCESS_TOKEN not set: new drivers cannot sign in by phone until supabase_phone_setup.py runs")
        return have
    ref = url.split("//")[1].split(".")[0]
    patch = {"sms_test_otp": ",".join(f"{r['phone_for_login'].lstrip('+')}={r['otp_code']}" for r in rows),
             "sms_test_otp_valid_until": (datetime.now(IST) + timedelta(days=90)).isoformat(timespec="seconds")}
    r = httpx.patch(f"https://api.supabase.com/v1/projects/{ref}/config/auth", json=patch,
                    headers={"Authorization": f"Bearer {token}"}, timeout=30)
    print(f"2/3 Supabase phone test numbers: {len(rows)} registered, valid until {patch['sms_test_otp_valid_until'][:10]} "
          f"-> HTTP {r.status_code}" + ("" if r.status_code == 200 else f" {r.text[:200]}"))
    return have


def write_cheatsheet(trips: list[tuple], stories: list[dict], codes: dict) -> None:
    lines = [f"# Presentation cast ({datetime.now(IST):%d %b %Y %H:%M} IST; story clock restarted at 09:36)", "",
             "Sign in at /driver with the phone number and code. Times move in real time after the reload.", "",
             "| Driver | Phone | Code | Trip | Facility | Load | Situation | Try saying |", "|---|---|---|---|---|---|---|---|"]
    for t, st in zip(trips, stories):
        code = codes.get(t[1], {}).get("otp_code", "see driver_test_logins.csv")
        lines.append(f"| {t[1]} {t[2]} | {t[3]} | {code} | {t[0]} | {t[4]} | {t[5]:,} kg {t[6]} {t[7]} | {st['story']} | {st['ask']} |")
    CHEATSHEET.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()

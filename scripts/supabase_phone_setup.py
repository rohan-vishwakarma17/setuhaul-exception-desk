"""Enable Supabase phone sign-in for the dummy drivers (test numbers, no SMS) and verify the whole driver journey.

  python scripts/supabase_phone_setup.py

Uses SUPABASE_ACCESS_TOKEN (Management API) once. Test numbers + codes come from data/private/driver_test_logins.csv
(git-ignored). The SMS provider fields get placeholder values only if none are set: Supabase requires a provider before test
numbers work, and never uses it for them. Test numbers expire (required for hosted projects). Prints no secrets.
"""
from __future__ import annotations

import csv
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
env = {}
for line in (ROOT / ".env").read_text().splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
TOKEN = env.get("SUPABASE_ACCESS_TOKEN") or sys.exit("SUPABASE_ACCESS_TOKEN is empty in .env")
URL = env["SUPABASE_URL"].rstrip("/")
REF = URL.split("//")[1].split(".")[0]
PUB = env.get("SUPABASE_PUBLISHABLE_KEY") or env.get("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY") or env.get("SUPABASE_ANON_KEY")
SITE = "https://setuhaul-exception-desk.vercel.app"
logins = list(csv.DictReader(open(ROOT / "data" / "private" / "driver_test_logins.csv")))

mgmt = httpx.Client(base_url="https://api.supabase.com/v1", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30)
cfg = mgmt.get(f"/projects/{REF}/config/auth")
if cfg.status_code != 200:
    sys.exit(f"Management API refused ({cfg.status_code}): {cfg.text[:200]}")
cur = cfg.json()
patch = {"external_phone_enabled": True,
         "sms_test_otp": ",".join(f"{r['phone_for_login'].lstrip('+')}={r['otp_code']}" for r in logins),
         "sms_test_otp_valid_until": (datetime.now(timezone.utc) + timedelta(days=90)).isoformat(timespec="seconds")}
if not cur.get("sms_provider") or not cur.get("sms_twilio_account_sid"):
    patch.update({"sms_provider": "twilio", "sms_twilio_account_sid": "AC" + "0" * 32, "sms_twilio_auth_token": "0" * 32,
                  "sms_twilio_message_service_sid": "MG" + "0" * 32})
r = mgmt.patch(f"/projects/{REF}/config/auth", json=patch)
print("1 phone provider + test numbers:", r.status_code, "ok" if r.status_code == 200 else r.text[:300])
if r.status_code != 200:
    sys.exit(1)
print(f"  {len(logins)} test numbers, valid until {patch['sms_test_otp_valid_until'][:10]}")

# verify: OTP sign-in as a dummy driver → hosted API → chat → coordinator inbox
drv = next(x for x in logins if x["driver_id"] == "DRV006")
auth = httpx.Client(base_url=f"{URL}/auth/v1", headers={"apikey": PUB}, timeout=30)
s = auth.post("/otp", json={"phone": drv["phone_for_login"]})
print("2 request code for", drv["driver_id"], "->", s.status_code, "" if s.status_code == 200 else s.text[:200])
v = auth.post("/verify", json={"type": "sms", "phone": drv["phone_for_login"], "token": drv["otp_code"]})
print("3 verify code ->", v.status_code, "" if v.status_code == 200 else v.text[:200])
if v.status_code != 200:
    sys.exit(1)
app = httpx.Client(base_url=SITE, headers={"Authorization": f"Bearer {v.json()['access_token']}"}, timeout=120)
me = app.get("/api/me").json()
print("4 hosted /api/me ->", me.get("role"), me.get("driver_id"))
trips = app.get("/api/driver/trips").json().get("trips", [])
print("  trips:", [t["shipment_id"] for t in trips], "| staff API:", app.get("/api/admin/drivers").status_code)
cid = app.post("/api/chat/conversations", json={}).json()["conversation_id"]
view = app.post(f"/api/chat/conversations/{cid}/messages", json={"text": "Shahpura ke paas tyre puncture, SHP1006 wali trip, approx 90 min late"},
                headers={"Idempotency-Key": uuid.uuid4().hex}).json()
last = [t for t in view["turns"] if t["role"] == "ASSISTANT"][-1]
print(f"5 chat reply [{last['mode']}]: {last['text'][:300]}")
# the wrong number is refused
bad = auth.post("/verify", json={"type": "sms", "phone": drv["phone_for_login"], "token": "000000"})
print("6 wrong code refused ->", bad.status_code)

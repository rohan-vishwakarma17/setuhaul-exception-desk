"""Check the hosted Supabase Auth setup from .env (no secrets are printed).

1. JWKS reachable at <SUPABASE_URL>/auth/v1/.well-known/jwks.json and which algorithms it publishes
2. Optional: sign in with SUPABASE_TEST_EMAIL / SUPABASE_TEST_PASSWORD (a test account you created), verify the
   returned access token with the server's own verifier, and report the linked role (or that it is unlinked)

  python scripts/supabase_check.py
Writes evidence/auth/supabase_check.json.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import auth  # noqa: E402
from app.settings import settings  # noqa: E402


def main() -> int:
    out = {"checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if not settings.supabase_url or not settings.supabase_publishable_key:
        out["status"] = "PENDING: set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY in .env"
        print(out["status"])
        return 2
    r = httpx.get(f"{settings.supabase_url}/auth/v1/.well-known/jwks.json", timeout=10)
    keys = r.json().get("keys", []) if r.status_code == 200 else []
    out["jwks"] = {"http": r.status_code, "algorithms": sorted({k.get("alg") for k in keys}), "key_count": len(keys)}
    if not keys:
        out["jwks"]["note"] = ("no asymmetric keys published: the project still signs with the legacy HS256 secret; "
                               "either migrate to signing keys in the dashboard or set SUPABASE_LEGACY_JWT_SECRET")
    email, pw = os.environ.get("SUPABASE_TEST_EMAIL"), os.environ.get("SUPABASE_TEST_PASSWORD")
    if email and pw:
        t = httpx.post(f"{settings.supabase_url}/auth/v1/token?grant_type=password", timeout=10,
                       headers={"apikey": settings.supabase_publishable_key, "Content-Type": "application/json"},
                       json={"email": email, "password": pw})
        out["sign_in_http"] = t.status_code
        if t.status_code == 200:
            tok = t.json()["access_token"]
            try:
                claims = auth.decode(tok)
                out["token"] = {"verified": True, "alg": auth.jwt.get_unverified_header(tok).get("alg"), "issuer": claims["iss"]}
                with psycopg.connect(settings.database_url) as c:
                    try:
                        p = auth.verify(c, f"Bearer {tok}")
                        out["role"] = {"role": p["role"], "driver_id": p["driver_id"], "facility_id": p["facility_id"]}
                    except auth.DomainError as e:
                        out["role"] = {"error": e.code, "message": e.message}
            except auth.DomainError as e:
                out["token"] = {"verified": False, "error": e.message}
    else:
        out["sign_in"] = "skipped (set SUPABASE_TEST_EMAIL and SUPABASE_TEST_PASSWORD in .env to test a real sign-in)"
    out["status"] = "OK" if keys or settings.supabase_legacy_jwt_secret else "NEEDS_SIGNING_KEYS"
    if "token" in out and not out["token"].get("verified"):
        out["status"] = "TOKEN_NOT_VERIFIED"
    (ROOT / "evidence" / "auth").mkdir(parents=True, exist_ok=True)
    (ROOT / "evidence" / "auth" / "supabase_check.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=1))
    return 0 if out["status"] == "OK" else 1


if __name__ == "__main__":
    sys.exit(main())

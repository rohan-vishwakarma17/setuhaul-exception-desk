"""Create (or reset) the hosted read-only reviewer login and link it to the REVIEWER role.

  python scripts/reviewer_account.py [email]      # default: setuhaul.reviewer@example.com

Applies pending migrations to the hosted database (080 adds the REVIEWER role), creates a confirmed Supabase e-mail
account with a fresh random password through the Auth admin API (service key fetched with SUPABASE_ACCESS_TOKEN via
the Management API, kept in memory only), links the e-mail to the `reviewer` template principal, and writes the login
to data/private/reviewer_login.txt (git-ignored). Prints no secret.
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.deploy import dotenv, urls  # noqa: E402


def main() -> int:
    email = (sys.argv[1] if len(sys.argv) > 1 else "setuhaul.reviewer@example.com").lower()
    env = dotenv()
    session, app_url, _ = urls(env)
    os.environ.update({"ADMIN_DATABASE_URL": session, "DATABASE_URL": app_url, "SETUHAUL_ENV": "deploy"})
    from scripts import db_admin
    print("1/4 hosted migrations …")
    db_admin.migrate()

    ref = urlsplit(env["SUPABASE_URL"]).hostname.split(".")[0]
    keys = httpx.get(f"https://api.supabase.com/v1/projects/{ref}/api-keys?reveal=true",
                     headers={"Authorization": f"Bearer {env['SUPABASE_ACCESS_TOKEN']}"}, timeout=30)
    keys.raise_for_status()
    service = next((k.get("api_key") for k in keys.json() if k.get("name") == "service_role"), None) \
        or next((k.get("api_key") for k in keys.json() if k.get("type") == "secret"), None)
    if not service:
        print("no service key available from the Management API")
        return 2
    h = {"apikey": service, "Authorization": f"Bearer {service}"}
    auth = env["SUPABASE_URL"].rstrip("/") + "/auth/v1"
    password = secrets.token_urlsafe(18)
    users = httpx.get(f"{auth}/admin/users?per_page=1000", headers=h, timeout=30).json().get("users", [])
    existing = next((u for u in users if (u.get("email") or "").lower() == email), None)
    if existing:
        r = httpx.put(f"{auth}/admin/users/{existing['id']}", headers=h, json={"password": password, "email_confirm": True}, timeout=30)
    else:
        r = httpx.post(f"{auth}/admin/users", headers=h, json={"email": email, "password": password, "email_confirm": True}, timeout=30)
    if r.status_code >= 300:
        print(f"2/4 account: failed ({r.status_code}): {r.text[:200]}")
        return 1
    print(f"2/4 account {'reset' if existing else 'created'}: {email} (confirmed)")

    with psycopg.connect(session, autocommit=True) as c:
        c.execute("""INSERT INTO ops.principals VALUES ('reviewer','REVIEWER',NULL,NULL,'Reviewer (read-only)','DEV_IDENTITY')
                     ON CONFLICT (principal_id) DO NOTHING""")
        c.execute("""INSERT INTO meta.auth_links (email, template_principal_id) VALUES (%s,'reviewer')
                     ON CONFLICT (email) DO UPDATE SET template_principal_id = 'reviewer'""", (email,))
    print("3/4 linked to the read-only REVIEWER role")

    out = ROOT / "data" / "private" / "reviewer_login.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"SetuHaul reviewer (read-only)\nsite: https://setuhaul-exception-desk.vercel.app\nemail: {email}\npassword: {password}\n")
    out.chmod(0o600)
    print(f"4/4 login saved to {out.relative_to(ROOT)} (git-ignored)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

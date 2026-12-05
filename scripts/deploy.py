"""Deploy to the hosted stack: Supabase (Postgres + Auth) and Vercel (React static + FastAPI function).

  python scripts/deploy.py supabase   # migrate, app-role password, private seed import, today's base data + cast, admin links
  python scripts/deploy.py vercel     # copy configuration into Vercel's encrypted env store (production), then deploy

Reads .env. Never prints a secret: values go to subprocesses through stdin or environment, never argv or stdout.
Needs in .env: SUPABASE_DB_URL (Supabase → Connect → Transaction pooler URI, password filled in), SUPABASE_URL,
a publishable key, OPENROUTER_API_KEY; optional ADMIN_EMAILS (comma-separated Supabase accounts to link as demo admin).
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"


def dotenv() -> dict:
    out = {}
    for line in ENV.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def remember(key: str, value: str) -> None:
    """Append a generated secret to .env (git-ignored) so a re-run reuses it."""
    with ENV.open("a") as f:
        f.write(f"\n{key}={value}\n")


def urls(env: dict) -> tuple[str, str, str]:
    raw = env.get("SUPABASE_DB_URL") or sys.exit("SUPABASE_DB_URL missing in .env (Supabase → Connect → Transaction pooler URI)")
    if "[YOUR-PASSWORD]" in raw:
        sys.exit("SUPABASE_DB_URL still contains [YOUR-PASSWORD]; put the database password in it")
    u = urlsplit(raw)
    user, host, db = unquote(u.username or "postgres"), u.hostname, (u.path or "/postgres").lstrip("/") or "postgres"
    ref = user.split(".", 1)[1] if "." in user else None
    owner_pw = unquote(u.password or "")
    session = f"postgresql://{quote(user)}:{quote(owner_pw)}@{host}:5432/{db}?sslmode=require"          # migrations, imports, reload
    pw = env.get("SETUHAUL_APP_DB_PASSWORD")
    if not pw:
        pw = secrets.token_urlsafe(24)
        remember("SETUHAUL_APP_DB_PASSWORD", pw)
    app_user = f"setuhaul_app.{ref}" if ref else "setuhaul_app"
    app = f"postgresql://{quote(app_user)}:{quote(pw)}@{host}:{u.port or 6543}/{db}?sslmode=require"   # the API (pooled)
    return session, app, pw


def supabase() -> None:
    env = dotenv()
    session, app_url, app_pw = urls(env)
    os.environ.update({"ADMIN_DATABASE_URL": session, "DATABASE_URL": app_url, "SETUHAUL_ENV": "deploy"})
    sys.path.insert(0, str(ROOT))
    import psycopg

    from scripts import db_admin
    print("1/6 migrations …")
    db_admin.migrate()
    with psycopg.connect(session, autocommit=True) as c:
        c.execute("SELECT set_config('setuhaul.pw', %s, false)", (app_pw,))
        c.execute("DO $$ BEGIN EXECUTE format('ALTER ROLE setuhaul_app WITH LOGIN PASSWORD %L', current_setting('setuhaul.pw')); END $$")
    print("2/6 app role password set (stored only in .env and Vercel)")
    print("3/6 private seed import (from local inputs/, never uploaded to git or Vercel) …")
    for script in ("rebuild_sqlite.py", "import_pg.py"):
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / script)], env=os.environ, capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"{script} failed:\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
    from app import live
    print("4/6 base data for today + presentation cast …")
    os.environ["SETUHAUL_DEMO_CAST"] = "1"        # the hosted deployment rebuilds the cast on every reload (docs/03, 2026-12-05)
    out = live.reload_day()
    print(f"    day {out['day']}, seed moved {out['offset_days']} days, {out['slots_generated']} slots, {out['feed_items']} seed events queued"
          f", cast {out.get('demo_cast', {}).get('trips', 0)} trips")
    admins = [e.strip().lower() for e in env.get("ADMIN_EMAILS", "").split(",") if e.strip()]
    with psycopg.connect(session, autocommit=True) as c:
        for e in admins:
            c.execute("""INSERT INTO meta.auth_links (email, template_principal_id) VALUES (%s,'admin')
                         ON CONFLICT (email) DO UPDATE SET template_principal_id = 'admin'""", (e,))
    print(f"5/6 {len(admins)} admin account(s) linked" + ("" if admins else " — add ADMIN_EMAILS to .env to sign in as admin"))
    with psycopg.connect(app_url, prepare_threshold=None) as c:
        n = c.execute("SELECT count(*) FROM ops.shipments").fetchone()[0]
        try:
            c.execute("SELECT 1 FROM source.shipments LIMIT 1")
            sys.exit("SECURITY: the app role can read source.* — stop")
        except psycopg.errors.InsufficientPrivilege:
            pass
    print(f"6/6 app role connects through the pooler ({n} shipments visible) and cannot read source.*")


VERCEL_VARS = ["SUPABASE_URL", "OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_FALLBACK_MODELS", "OPENROUTER_TIMEOUT_S",
               "OPENROUTER_MAX_OUTPUT_TOKENS", "OPENROUTER_REASONING_TOKENS", "SETUHAUL_MAX_MODEL_CALLS_PER_CONVERSATION"]


def vercel() -> None:
    env = dotenv()
    session, app_url, _ = urls(env)
    pub = env.get("SUPABASE_PUBLISHABLE_KEY") or env.get("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY") or env.get("SUPABASE_ANON_KEY")
    for k in ("SETUHAUL_JWT_SECRET_PROD", "CRON_SECRET"):
        if not env.get(k):
            env[k] = secrets.token_urlsafe(32)
            remember(k, env[k])
    values = {k: env[k] for k in VERCEL_VARS if env.get(k)}
    values.update({"DATABASE_URL": app_url, "ADMIN_DATABASE_URL": session, "SUPABASE_PUBLISHABLE_KEY": pub or "",
                   "SETUHAUL_JWT_SECRET": env["SETUHAUL_JWT_SECRET_PROD"], "CRON_SECRET": env["CRON_SECRET"],
                   "SETUHAUL_ENV": "prod", "SETUHAUL_ALLOW_DEV_AUTH": "0", "SETUHAUL_WORKER": "0", "LLM_PROVIDER": "openrouter",
                   "SETUHAUL_ENABLE_DEMO_RESET": "0", "SETUHAUL_DEMO_CAST": "1", "OPENROUTER_REASONING_TOKENS": env.get("OPENROUTER_REASONING_TOKENS", "1024")})
    tok = ["--token", env["VERCEL_TOKEN"]] if env.get("VERCEL_TOKEN") else []
    vc = ["npx", "--yes", "vercel@latest", *tok]
    if not (ROOT / ".vercel" / "project.json").exists():
        subprocess.run([*vc, "link", "--yes", "--project", "setuhaul-exception-desk"], cwd=ROOT, check=True)
    # The Vercel CLI no longer removes a variable without a person approving it (--yes is refused), so existing
    # variables are left as they are; change a value in the Vercel dashboard. Only missing variables are added.
    listed = subprocess.run([*vc, "env", "ls", "production"], cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    existing = {ln.split()[0] for ln in listed.stdout.splitlines() if ln.strip() and ln.split()[0].isupper()}
    for k, v in values.items():
        if k in existing:
            print(f"  env {k}: already set (left unchanged)")
            continue
        r = subprocess.run([*vc, "env", "add", k, "production"], cwd=ROOT, input=v, text=True, capture_output=True)
        if r.returncode:
            raise SystemExit(f"Failed to set Vercel environment variable {k}; deployment stopped.")
        print(f"  env {k}: set")
    r = subprocess.run([*vc, "deploy", "--prod", "--yes"], cwd=ROOT, capture_output=True, text=True)
    print(r.stdout[-800:] if r.returncode == 0 else f"deploy failed:\n{r.stderr[-1500:]}")
    if r.returncode:
        raise SystemExit(r.returncode)


if __name__ == "__main__":
    {"supabase": supabase, "vercel": vercel}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()

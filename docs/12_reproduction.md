# 12 · Reproduction from a clean checkout

Verified twice on 29 Nov 2026, from a fresh clone with only the private academy inputs added and no `.env`:

- **macOS** (Homebrew PostgreSQL 16, Python 3.12, Node 22), commit `cd530ff`: `make test` 111 passed, `make race` 13 passed,
  `make scenarios` 14/14 — 26 s wall time, isolated Postgres on `PGPORT=54339`.
- **Ubuntu 24.04 GitHub Actions runner** (CI run `46278308991`, private repository): UI build, then 111 passed, race 13
  passed, scenarios 14/14. The runner receives only the SQL dump, the shipped `.db` and `MANIFEST.sha256` (an encrypted
  secret); the input check reports the other official files as not present instead of failing.

```bash
git clone <repo> setuhaul && cd setuhaul
cp /path/to/official/inputs/* inputs/          # the five official files (private)
make setup                                     # venv + pinned deps + Chromium for browser tests + local Postgres
make test                                      # → 111 passed (4-worker API + Postgres, no model needed)
make race                                      # → 13 passed; integrity report regenerated
make scenarios                                 # → 14/14 scenarios passed
```

Result: all green in 34 s wall time (packages from the local pip cache), on an isolated Postgres (`PGPORT=54339`) so it
could not touch an existing database. To explore the app: `make dev` → http://127.0.0.1:8000 (dev sign-in; the driver app is
at `/driver`). With a free OpenRouter key in `.env`, `make smoke` and `make eval-live` exercise the real model; without one
the assistant shows its honest degraded state and the buttons still work.

Hosted deployment (Supabase + Vercel): [docs/07](07_hosted_auth_setup.md) and `make deploy` (needs `SUPABASE_DB_URL`, a
Vercel token, and — for driver phone login — `SUPABASE_ACCESS_TOKEN` once for `scripts/supabase_phone_setup.py`).

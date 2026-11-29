# 12 · Reproduction from a clean checkout

Verified 29 Nov 2026 (macOS, Homebrew PostgreSQL 16, Python 3.12, Node 22): a fresh `git clone` of commit `7853083` into an
empty directory, with only the private academy inputs copied into `inputs/` (they are git-ignored), and no `.env`.

```bash
git clone <repo> setuhaul && cd setuhaul
cp /path/to/official/inputs/* inputs/          # the five official files (private)
make setup                                     # venv + pinned deps + Chromium for browser tests + local Postgres
make test                                      # → 96 passed (4-worker API + Postgres, no model needed)
make race                                      # → 13 passed; integrity report regenerated
make scenarios                                 # → 14/14 scenarios passed
```

Result: all green in 34 s wall time (packages from the local pip cache), on an isolated Postgres (`PGPORT=54339`) so it
could not touch an existing database. To explore the app: `make dev` → http://127.0.0.1:8000 (dev sign-in; the driver app is
at `/driver`). With a free OpenRouter key in `.env`, `make smoke` and `make eval-live` exercise the real model; without one
the assistant shows its honest degraded state and the buttons still work.

Hosted deployment (Supabase + Vercel): [docs/07](07_hosted_auth_setup.md) and `make deploy` (needs `SUPABASE_DB_URL`, a
Vercel token, and — for driver phone login — `SUPABASE_ACCESS_TOKEN` once for `scripts/supabase_phone_setup.py`).

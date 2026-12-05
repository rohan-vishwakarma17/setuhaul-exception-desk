# 12 · Reproduction from a clean checkout

The initial release was verified on 29 Nov 2026 from a fresh clone with only the academy's input files added and no `.env`. These baseline results predate the three deployment regression tests added below:

- **macOS** (Homebrew PostgreSQL 16, Python 3.12, Node 22): `make test` 117 passed, `make race` 13 passed,
  `make scenarios` 14/14 - 36 s wall time, isolated Postgres on `PGPORT=54339`.
- **Ubuntu 24.04 GitHub Actions runner** (GitHub Actions run `46284412128`): UI build, then 117 passed, race 13
  passed, scenarios 14/14. The runner receives only the SQL dump, the shipped `.db` and `MANIFEST.sha256` (an encrypted
  secret); the input check reports the other official files as not present instead of failing.

```bash
git clone https://github.com/rohan-vishwakarma17/setuhaul-exception-desk.git
cd setuhaul-exception-desk
cp /path/to/official/inputs/* inputs/          # the six files from the FDE Academy challenge pack
make setup                                     # venv + pinned deps + Chromium for browser tests + local Postgres
make test                                      # → 121 passed (4-worker API + Postgres, no model needed)
make race                                      # → 13 passed; integrity report regenerated
make scenarios                                 # → 14/14 scenarios passed
```

The macOS checks used an isolated Postgres port (`PGPORT=54339`). Timings depend on the machine and dependency cache. To explore the app: `make dev` → http://127.0.0.1:8000 (dev sign-in; the driver app is
at `/driver`). With a free OpenRouter key in `.env`, `make smoke` and `make eval-live` exercise the real model; without one
the assistant shows its honest degraded state and the buttons still work.

Hosted deployment (Supabase + Vercel): [docs/07](07_hosted_auth_setup.md) and `make deploy` (needs `SUPABASE_DB_URL`, a
Vercel token, and - for driver phone login - `SUPABASE_ACCESS_TOKEN` once for `scripts/supabase_phone_setup.py`).

## Local setup notes

The commands require `initdb`, `pg_ctl` and `psql` on `PATH`. With Homebrew PostgreSQL 16, add
`$(brew --prefix postgresql@16)/bin` to `PATH` before running `make setup`. The local cluster uses port 54329 by default.
`make dev` rebuilds the local development database; use it with a local configuration, not hosted database credentials.

For an independent test run, set `SETUHAUL_ENV=test`, a separate `SETUHAUL_DB` name and `SETUHAUL_TEST_PORT`.
The test harness rebuilds that database. `make test` and `make race` preserve failures through their logging pipelines.

## Current release validation

The portfolio review adds three deployment regression tests, bringing the suite to **120 passing tests**. The patched
Python dependency set was checked in a separate Python 3.12 environment against a separate local audit database.

| Check | Result | Evidence |
|---|---|---|
| Backend, booking and concurrency tests | 120 passed | [test output](../evidence/portfolio/backend-tests.txt) |
| Documentation browser checks | Seven diagrams render; invalid syntax falls back; mobile width, rapid navigation and error recovery pass | [browser output](../evidence/portfolio/documentation-browser.txt) |
| Dependency advisories | No findings for the checked Python pins or frontend lockfile at the recorded scan time | [advisory results](../evidence/portfolio/dependency-audit.json) |
| Hosted reviewer pages | Six pages plus mobile architecture checked | [reviewer results](../evidence/portfolio/hosted-reviewer.json) |

On 5 Dec 2026 the presentation-cast test (`tests/test_live.py`) brought the suite to **121 passing tests**
locally ([test output](../evidence/test_results.txt)); the table above records the portfolio-review run.

CI builds the UI and runs the documentation browser checks without private inputs. When the academy input secret is
available, it also rebuilds the database and runs the full test suite, race checks and scenario suite. Current runs:
[GitHub Actions](https://github.com/rohan-vishwakarma17/setuhaul-exception-desk/actions/workflows/ci.yml).

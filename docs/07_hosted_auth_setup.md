# 7 · Hosted Supabase Auth — setup (you do steps 1–4 in your own account)

The code is ready: the server verifies Supabase access tokens (asymmetric signing keys via JWKS, or the legacy HS256 secret if your project still uses it), and the sign-in page shows an e-mail/password form whenever `SUPABASE_URL` is set. Nothing here costs money on the Free plan; nothing is created on your behalf. Dashboard menu names below are as of November 2026 and may move.

## Steps

1. **Create a free project** at supabase.com → *New project* → Free plan, region closest to India (e.g. Mumbai). Save the database password in your password manager (it's for Milestone 5 hosting; not needed for auth).
2. **Copy two browser-safe values into `.env`** (copy `.env.example` first; `.env` is git-ignored):
   - `SUPABASE_URL` = your Project URL (`https://<project-ref>.supabase.co`)
   - `SUPABASE_PUBLISHABLE_KEY` = the **publishable** key (`sb_publishable_…`) or, on older projects, the legacy `anon` key.
   Never put the secret / service-role key in `.env.example`, the UI or chat; this milestone doesn't need it.
3. **Signing keys:** *Project Settings → JWT Keys*. New projects sign with asymmetric keys (published at `…/auth/v1/.well-known/jwks.json`) — nothing to do. If the project still uses only the legacy JWT secret, either switch to signing keys there (recommended) or put the legacy secret in `.env` as `SUPABASE_LEGACY_JWT_SECRET` (server-only).
4. **Accounts:** *Authentication → Sign In / Providers*: keep Email enabled and **turn off new-user sign-ups** so only accounts you create can sign in. *Authentication → Users → Add user*: create e.g. `you+driver@…`, `you+coord@…`, `you+wh@…` with *Auto Confirm User* and strong passwords.
5. **Link each account to one demo role** (owner script, local database):
   ```bash
   .venv/bin/python scripts/link_user.py you+driver@example.com driver:DRV006
   ```
   ```bash
   .venv/bin/python scripts/link_user.py you+coord@example.com coord:FAC-JAI-01
   ```
   ```bash
   .venv/bin/python scripts/link_user.py you+wh@example.com wh:FAC-GGN-01
   ```
   Links live in `meta.auth_links` and survive demo resets. An unlinked account that signs in gets "not linked to a SetuHaul role" (403), never data.
6. **Check:**
   ```bash
   .venv/bin/python scripts/supabase_check.py
   ```
   It confirms the JWKS is reachable and which algorithm it publishes. To also test a real sign-in, add `SUPABASE_TEST_EMAIL` / `SUPABASE_TEST_PASSWORD` for one test account to `.env` (local only) and run it again; it verifies the returned token with the server's own verifier and reports the linked role. Output: `evidence/auth/supabase_check.json` (no secrets).
7. **Run:** `make serve`, open http://127.0.0.1:8000 → the e-mail form appears. Locally the dev identity picker stays available below it; with `SETUHAUL_ENV=prod` it is disabled and dev tokens are refused.

## How it works (for the reviewer)

| Concern | Implementation |
|---|---|
| Token verification | `app/auth.py`: issuer must equal `<SUPABASE_URL>/auth/v1`, audience `authenticated`, `exp` required; ES256/RS256 keys from the project JWKS (cached 10 min); HS256 only with an explicit legacy secret; anything else 401 |
| Role and scope | Supabase user id → `ops.principals` created on first verified sign-in from an owner-managed e-mail link; role, driver id and facility scope come from the linked demo identity, never from the token or request |
| Browser | `@supabase/supabase-js` with the publishable key; session in `sessionStorage`; access token sent as `Bearer` and refreshed by the client |
| Local / CI | dev issuer (HS256, `setuhaul-local-dev`) only when `SETUHAUL_ENV != prod`; tests use a locally generated ES256 key in place of the JWKS (`tests/test_auth.py`) |
| Data API exposure | our tables live in `source` / `ops` / `meta`, not `public`; when the database moves to Supabase (Milestone 5) those schemas stay out of the Data API and get RLS enabled with no policies as defence in depth |

**Verified so far:** unit tests with a local ES256 key (signature, issuer, audience, expiry, algorithm, link/unlink, reset survival). **Not yet verified:** a sign-in against your real project — that is `scripts/supabase_check.py` after steps 1–5.

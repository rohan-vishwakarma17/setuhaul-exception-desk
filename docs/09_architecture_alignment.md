# 09 · Architecture requirements and implementation

Principle: probabilistic LLM reasoning is decoupled from deterministic business logic and database writes.

| Recommendation | Status | Where / how |
|---|---|---|
| Mobile web app, not WhatsApp Business API | Done | React driver chat, one-handed phone layout (`web/src/pages/Driver.tsx`). Telegram: not built. |
| Edge / DDoS protection (Cloudflare) | Partial | Vercel's edge network fronts the app (platform DDoS mitigation). A Cloudflare proxy in front is optional and not configured. |
| Size up for the 4–5-user load run, down for the demo | Verified locally | Five-user load results are recorded in [evaluation](10_evaluation.md); hosted serverless scaling has not been load-tested. |
| Real identity (Cognito / Supabase), not static OTP | Done | Supabase Auth, ES256 JWTs verified against the project JWKS (`app/auth.py`). |
| No per-user IAM; one backend identity | Done | Users authenticate to the API; the API alone talks to the database as `setuhaul_app` (least privilege, no `source.*`). Owner credentials only for migrations, the daily reload and the seed feed. |
| Verify an active trip right after login; Session + Trip scoping | Done | `conversation.start` resolves the driver's eligible trips server-side (0 / 1 / several → ask). History is keyed by principal + conversation + shipment; other drivers get 403 without row content. |
| Secrets in SSM Parameter Store | Equivalent | Vercel encrypted env store (`scripts/deploy.py`); `.env` locally (git-ignored). SSM + rotation: documented future AWS path. |
| PII masking: Presidio/regex now, fine-tuned SLM later | Done (PoC level) | Dictionary (names, plates, licences from the data, plus names entered at runtime) + regional regex before every model call and in exports (`app/pii.py`). SLM deferred until measured misses justify it (brief). |
| LiteLLM model gateway | Equivalent | Narrow in-house gateway with provider adapters (OpenRouter, Gemini), zero-spend guard, caps, REPLAY adapter (`app/llm.py`). LiteLLM would be a drop-in if more providers are needed. |
| Dynamic tool binding (classifier for many tools) | Equivalent | Only state-relevant tools are bound per turn (≤ 7; `bound_tools`). A trained classifier is deferred (brief) - the tool set is small. |
| Next Best Action in the system prompt | Done (2026-11-29) | Prompt rule: on-time/informational messages are acknowledged, no option search or booking change. Test: `test_guardrails.py::test_on_time_driver_is_acknowledged_not_rescheduled`. |
| Idempotency | Done | Idempotency-Key on every command; same key + same payload replays, changed payload → 422; semantic resend fold (docs/08 #3). |
| 1–2 nudges, then a human ticket | Done (2026-11-29) | Worker repeats the assistant's open question at 10 and 20 min, then opens `DRIVER_UNRESPONSIVE` (coordinator, 30 min). Test: `test_silent_driver_gets_two_reminders_then_a_coordinator`. |
| Never let the LLM pick slots; deterministic solver | Done | One feasibility function for options, scheduler and commit (`app/feasibility.py`); FCFS baseline + priority/ageing heuristic (`app/scheduler.py`). OptaPlanner/CP-SAT only if the benchmark shows a need (brief). |
| 5-minute batch queue | Done | Durable `FACILITY_BATCH` jobs keyed per 5-min window (`app/worker.py`). |
| Parameterised read tools; deterministic writes | Done | Tools call fixed service functions with validated arguments; no model-generated SQL; every write is a backend command in one transaction with DB constraints (exclusion on dock intervals). |
| Data hygiene (double bookings, anomalies) | Done | Legacy conflicts quarantined/flagged on import, never deleted; invariants asserted after every race test. |
| Company-owned instant booking vs third-party 30-min email flow | Done | JAI confirms immediately; GGN holds `AWAITING_WAREHOUSE` up to 30 min via the labelled sandbox inbox. |
| GPS / FastTag ETA sources | Not built | Absent from the seed. ETA model already stores source, precision and confidence; telematics would be a new `source_kind` with priority over driver-declared ETAs. |
| Traces, unnecessary-tool-call metrics, LLM-as-judge | Partial | Every turn stores its tool trace, guard and mode; audit log for every command. Measured tool-call metrics are in [evaluation](10_evaluation.md). An independent LLM judge is not part of the reported results. |

# 6 · Conversation, hand-off and operations

Verification: [replay transcripts](../evidence/conversations/), [live-model evaluation](../evidence/eval/metrics_live.md), and [clean-checkout test results](12_reproduction.md).

## 6.1 Where the model sits

| Step | Who does it | Guard rail |
|---|---|---|
| Read the driver's words, decide which tool to call, phrase the reply | LLM (OpenRouter via `app/llm.py`) | only tools valid for this state are bound; ≤ 6 tool calls per turn; ≤ 60 model calls per chat; 500-char input; 30 turns |
| Trip resolution, ETA meaning, time parsing ("after 7" → 19:00), constraints | `app/conversation.py` tools | backend validates arguments, ownership and state; a repair time is refused as an arrival |
| Options, selection, booking, refusal text | booking service (`app/booking.py`) | revalidation under locks; DB constraints |
| Facts in the reply | reply guard | any clock time not returned by a tool in this conversation → reply replaced by a template built from tool output (`TIMES_NOT_FROM_TOOLS`) |
| No options / safety words | deterministic guards | auto hand-off (`NO_FEASIBLE_SLOT`, `SAFETY_OR_EMERGENCY`) even if the model forgets |

**Bound tool sets.** Trip unresolved: `get_trip_context`, `choose_trip`, `hand_off`. Trip resolved: + `record_eta`, `set_constraints`, `get_options`, `select_option`, `get_status`. Handed off: `get_trip_context`, `get_status` only. Tools are re-bound after every tool batch (a fix found in testing: choosing a trip mid-turn must unlock the trip tools).

**Structured turn state** (`ops.conversations.state`): eta (value, precision, confidence), constraints (earliest, latest + meaning), numbered shown options → quote ids, pending clarification, confirmed appointment, case id. A chat can resume after a model outage from this state alone.

**Modes are recorded per reply:** `LIVE` (real model), `REPLAY` (scripted model, real tools - tests and evidence only), `TEMPLATE` (built from tool output), `DEGRADED` (model unavailable), `HUMAN` (coordinator). The UI labels each one; a replay never appears as live.

## 6.2 Model choice and limits (verified 2026-11-28)

**Model provider: OpenRouter.** `app/llm.py::OpenRouterAdapter` speaks OpenAI-style chat completions with tools and translates to/from the engine's message shape (tool-call ids round-trip). Zero-spend guard: every model id, including fallbacks, must end in `:free` or the call is refused (`PAID_MODEL_BLOCKED`); no credits are needed. OpenRouter's public catalogue listed 10 free models with tool support on 2026-11-28; default `google/gemma-4-31b-it:free`, fallbacks `nvidia/nemotron-3.5-lightning:free`, `nvidia/nemotron-3.5-super-vl:free` (OpenRouter `models` fallback routing). Free limits: 20 requests/min and 50/day (1,000/day after $10 of credits ever purchased); 429 = rate limit, 402 = credits → both become an honest DEGRADED reply. One driver turn uses 2–5 model calls, so 50/day is roughly 10–20 driver turns: enough for a demo and the smoke test, not for a load test. Free endpoints may log or train on prompts depending on the provider and your OpenRouter privacy settings - only masked synthetic data is sent. Gemini direct remains available with `LLM_PROVIDER=gemini`.

### Gemini notes (alternative provider)


- Google's pricing page lists free-tier text models including `gemini-2.5-flash`, `gemini-2.5-flash-lite` and `gemini-3.5-flash-lite`; free-tier limits are not guaranteed and change. `.env.example` proposes `gemini-2.5-flash-lite`; **tool-use support for the chosen id is only proven when `scripts/live_smoke.py` passes** - that is the acceptance check.
- Free-tier content may be used by Google to improve its products → only masked text and masked tool results are sent (`app/pii.py`; test `test_pii_never_reaches_the_model`).
- No paid fallback, no retries on 429; quota/timeout/auth errors → `DEGRADED` reply, state kept, buttons (Show options / Ask a coordinator) call the same tools without the model.

## 6.3 PII masking

Dictionary (driver and contact names, plates, licences from the seed) + patterns (e-mail, +91 / STD / bare mobile numbers, plates with spaces, licence numbers, PIN codes, house/plot/gali numbers) + English/Hinglish self-introductions ("Main Sandeep bol raha hoon", "Imran here"). Applied before every model call, to tool results sent to the model, to stored redacted turns and to transcript exports. Raw driver text is kept only for the driver and their facility coordinator. **Residual risk:** unknown names without an introduction cue, home landmarks, numbers spelled in words. Order references (ORD-260804-006) are deliberately not masked (a false positive found and fixed: they were matched as PIN codes).

## 6.4 Hand-off (decisions 10 and 12)

| Trigger | Owner role | Due | Raised by |
|---|---|---|---|
| NO_FEASIBLE_SLOT | facility coordinator | 30 min | model or no-slot guard |
| DRIVER_REQUESTED_HUMAN | facility coordinator | 30 min | model or "Ask a coordinator" button |
| CONTRADICTORY_DATA | facility coordinator | 30 min | model |
| UNKNOWN_AUTHORITY | facility coordinator | 15 min | booking service |
| WAREHOUSE_UNREACHABLE | facility coordinator | 15 min | failed warehouse delivery |
| AFTER_HOURS_EXCEPTION / DISPLACEMENT_PROPOSAL | shift manager | 30 / 15 min | model / scheduler |
| SAFETY_OR_EMERGENCY | operations lead | 5 min | safety guard (keywords) or model |
| PENALTY_OR_COMMERCIAL | account owner | 120 min | model |

A case keeps the existing booking, records context (ETA, constraints, options shown, rejected windows with rule details), and notifies the facility through the contact chain. **Out-of-hours chain (assumption):** night-shift coordinator → shift manager → day coordinator; a contact without e-mail is a failed delivery, not a notification. SHP1015: Jaipur has no night-shift contact → `FAILED`, then `SHIFT_MANAGER (CON003): DELIVERED` (sandbox). Driver follow-ups are capped at 2 per case (DB check).

Coordinator actions (`take-over`, `message`, `resolve`) go through the outbox into the driver's chat as `HUMAN` turns; take-over marks the chat HANDED_OFF so the model can only answer status.

## 6.5 Jobs, batching and the free-host constraint (decision 8)

- ETA revisions, confirmations and outages enqueue one `FACILITY_BATCH` job per facility per 5-minute window (events appended to the same job). The batch runs both scheduler policies and stores proposals in `ops.batch_runs` (UNIQUE per window); it never books.
- New outages invalidate holds immediately (synchronous), not at the next batch.
- Outbox delivery: driver messages → chat; warehouse requests → sandbox inbox; escalations → contact chain.
- `worker.tick()` runs on clock advance, on coordinator board/ops-status reads ("on wake"), after chat commands, and from an optional 2-second poller. Jobs are claimed with `FOR UPDATE SKIP LOCKED`, failures retried 3× then `FAILED` and shown. Restart safety: re-running a job whose effect already committed changes nothing (test). The coordinator strip shows last batch, pending/overdue jobs and failed deliveries.
- **A real deployment needs an always-on worker**; on a sleeping free host, expiry is still correct because it is enforced by timestamp at read/commit time.

## 6.6 Local browser verification (28 November 2026)

1. **SHP1006, phone viewport, no model key:** chose trip ORD-260804-006 (DRV006 also holds SHP1021 - audit A11), sent "Tyre damaged near Shahpura, around 90 minutes late" → honest *Assistant unavailable* reply with buttons → Show options → D1/D2/D3 13:00–13:45 (12:00 windows correctly excluded) → Choose 2 → *Confirmed: D2, 13:00–13:45 today. Your earlier booking APT1006 is released.* + outbox notification.
2. **SHP1015 escalation:** evening fixture, no safe reefer window → case CASE-235C66, owner Jaipur coordinator, reply by 17:00, booking kept.
3. **Coordinator action → driver view:** coordinator workbench showed the case first, ETA provenance (plan 17:30 → ETA010 18:30 from MSG009), rejected D5 windows with the maintenance reason, transcript and audit; *Take over* and a message were sent from the UI and appeared in DRV015's chat as "SetuHaul coordinator" turns, with the pill *A coordinator is working on this*.
4. **Multi-turn LLM behaviour** (clarify repair vs arrival → "after 7" → compare → "the second one, but I must leave by 9" with re-quote → changed preference → re-book): proven with REPLAY scripts through the real tools (`evidence/conversations/SHP1006.md`), with separate [live-model evaluation results](../evidence/eval/metrics_live.md).

Bugs found during the browser run and fixed: driver with two trips had no way to choose without the model (added trip buttons); a handed-off chat re-opened as a new empty chat (now reopens the hand-off); night routing ignored the recorded ETA when the chat state had none; stale "Choose" buttons after a booking; at-risk list showed bookings already in the past; `last_batch` rendered "undefined".

## 6.7 Verification and remaining limits

Hosted sign-in and browser journeys are recorded in [browser smoke evidence](../evidence/browser/smoke_hosted.json). Screenshots are in [docs/screenshots](screenshots/); load tests and live-model results are in [evaluation](10_evaluation.md). Hosted browser smoke tests are run separately; documentation rendering and navigation checks run in CI. Free-model availability, real SMS delivery and the absence of an always-on hosted worker remain limitations.

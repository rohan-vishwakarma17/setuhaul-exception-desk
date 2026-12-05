# SetuHaul driver exception desk

A dock-booking prototype for delayed trucks at Jaipur and Gurugram. Drivers report delays in chat; the service
checks compatible windows, revalidates a selection and routes exceptions to a coordinator. The language model interprets
messages and calls tools. Booking rules and PostgreSQL constraints control what can actually be reserved.

Built for the FDE Academy SetuHaul Logistics challenge using its 4 August 2026 operations snapshot. This is a demonstration
with synthetic activity, not a production deployment with real drivers.

**Explore:** [driver app](https://setuhaul-exception-desk.vercel.app/driver) ·
[read-only coordinator portal](https://setuhaul-exception-desk.vercel.app) ·
[architecture](docs/architecture.md) · [submission index](SUBMISSION.md)

![Control Tower: dock schedule and booking status](docs/screenshots/control-tower.png)

## Engineering focus

- **Booking integrity:** a transaction locks the shipment and dock, rechecks feasibility and claims the full unloading
  interval. An exclusion constraint rejects overlapping active claims. The original booking is retained until its
  replacement commits.
- **Bounded model access:** the model can interpret delays, ask for missing facts and request options through scoped
  tools. It cannot invent database records or override booking constraints. Reply checks catch unsupported clock times
  and exposed tool syntax; they do not guarantee that every sentence is correct.
- **Human decisions:** unsafe or unresolved cases carry an owner, response deadline and context. Warehouse approval,
  no-show confirmation and displacement remain explicit actions.
- **Evidence:** the recorded contention test has one winner in each of five ten-client runs, with zero overlapping
  active claims. [Test results](evidence/integrity/integrity_report.md) include the refusals and post-run SQL checks.

## Try the demo

**As a driver.** Open the [driver app](https://setuhaul-exception-desk.vercel.app/driver) (best on a phone), keep +91,
type a number below, tap *Send code* and enter the code. These are test numbers: no SMS is sent.

| Driver | Phone | Code | Good for trying |
|---|---|---|---|
| Manoj Sharma | 90000 10006 | 270023 | the brief's main case: booked 10:00, now arriving 11:20; plus a Gurugram trip that needs warehouse approval |
| Ramesh Choudhary | 90000 10011 | 129530 | heavy load, only the heavy dock fits |
| Mohammed Salim | 90000 10015 | 367149 | reefer arriving after closing: no safe window, so a coordinator takes the case |
| Pradeep Jat | 90000 10014 | 111041 | 21 t load against a 20 t dock limit |
| Sandeep Meena | 90000 10004 | 306217 | two trips today: which one is the message about? |
| Deepak Saini | 90000 10010 | 285129 | reefer with a single compatible dock |
| Kailash Gurjar | 90000 10013 | 881724 | an uncertain delay |
| Rajesh Kumar | 90000 10001 | 248577 | only asking about options |
| Harpreet Kaur | 90000 10019 | 519250 | booked, now 2.5 h late: move the booking |
| Sunita Devi | 90000 10024 | 512888 | Gurugram request waiting for warehouse approval |
| Javed Ansari | 90000 10026 | 410077 | critical-priority load with no booking yet |

<details>
<summary>All 28 demo drivers</summary>

The snapshot's fifteen drivers:

| Driver | Phone | Code |
|---|---|---|
| Rajesh Kumar | 90000 10001 | 248577 |
| Imran Khan | 90000 10002 | 831044 |
| Mukesh Yadav | 90000 10003 | 307533 |
| Sandeep Meena | 90000 10004 | 306217 |
| Gurpreet Singh | 90000 10005 | 316061 |
| Manoj Sharma | 90000 10006 | 270023 |
| Nitin Patil | 90000 10007 | 796846 |
| Ashok Prajapat | 90000 10008 | 951053 |
| Vikram Solanki | 90000 10009 | 213462 |
| Deepak Saini | 90000 10010 | 285129 |
| Ramesh Choudhary | 90000 10011 | 129530 |
| Arjun Das | 90000 10012 | 742021 |
| Kailash Gurjar | 90000 10013 | 881724 |
| Pradeep Jat | 90000 10014 | 111041 |
| Mohammed Salim | 90000 10015 | 367149 |

Thirteen more drivers (presentation cast, `app/demo_cast.py`) with trips covering the remaining situations. These
trips are synthetic, are not part of the academy snapshot, and are rebuilt with the rest of the demo every night:

| Driver | Phone | Code | Situation after the reload |
|---|---|---|---|
| Suresh Bairwa | 90000 10018 | 175985 | On time, confirmed window |
| Harpreet Kaur | 90000 10019 | 519250 | Booked, now 2.5 h late: booking at risk |
| Faizan Qureshi | 90000 10020 | 696797 | Reefer load, booked on the refrigerated dock |
| Bhupendra Rathore | 90000 10021 | 725121 | 28 t heavy load, no booking yet (only the heavy dock fits) |
| Lokesh Meghwal | 90000 10022 | 504455 | At the gate early, booked for later |
| Anil Kumawat | 90000 10023 | 603628 | In the dock, unloading |
| Sunita Devi | 90000 10024 | 512888 | Gurugram (third-party): request sent for warehouse approval |
| Rakesh Tanwar | 90000 10025 | 946951 | Gurugram, no booking yet |
| Javed Ansari | 90000 10026 | 410077 | CRITICAL priority, no booking yet |
| Dinesh Godara | 90000 10027 | 644697 | Not departed yet; evening arrival, no booking |
| Prakash Verma | 90000 10028 | 638061 | Two trips (Jaipur today, booked; Gurugram tomorrow, open): which one? |
| Naveen Shekhawat | 90000 10029 | 564589 | Booked for tomorrow morning |
| Om Prakash Saini | 90000 10030 | 880017 | Unsure delay (low-confidence range), no booking |

The codes are valid until 5 March 2027 (`python scripts/supabase_phone_setup.py` renews them).
</details>

Then write something like *"tyre puncture near Shahpura, around 90 minutes late, anything after 1 pm?"* in English,
Hindi, Hinglish or another language, compare the options and tap *Choose*.

**As a coordinator.** Sign in to the [portal](https://setuhaul-exception-desk.vercel.app) with the read-only reviewer
account: `setuhaul.reviewer@example.com` / `tyaL14zagFybaugYuGCtn8jc`. You can open every page for both facilities; anything
that would change data is disabled and refused by the server.

1. **Driver chats**: the conversation you just had, with the ETA, limits and booking the backend recorded from it.
2. **Exceptions**: Mohammed Salim's case with its evidence: ETA history, rejected windows, the transcript, the owner and
   the due time.
3. **Control Tower**: inspect today's dock grid, booking details and outages. Creating quotes and booking windows
   require coordinator permissions and are disabled for the reviewer account.
4. **Scheduler**: the integrity checks running against the live database, the recorded race, and first-come-first-served
   versus priority-and-ageing on the open requests.

The demo is shared: previous visitors may have changed a trip or handed its chat to a coordinator. Try another driver
if a conversation is already handed off. Activity on the seeded demo trips and the presentation cast's trips resets
nightly at 00:05 IST; separately created runtime records are retained when the base data is rebuilt.
The clock is anchored so the snapshot's 09:36 is the moment of that rebuild, and its later events arrive at their time.
To restart the story at 09:36 just before a presentation, run `python scripts/demo_extras.py --hosted`.

## Product walkthrough

![Live driver conversation: feasible options returned after a delay](docs/screenshots/driver-live.png)

The driver page shows the trip, latest ETA and current booking alongside the conversation. The coordinator portal
contains the dock schedule, exception cases, chat transcripts, scheduling comparisons and project documentation.
The optional scheduler compares first-come-first-served with priority and ageing; its output is a proposal, not a booking.

A [recorded live browser test](evidence/browser/live_llm_20261129.json) sent three new messages, changed the driver's
arrival and gate-out constraints, and requested a human hand-off. All three replies were logged as LIVE, using ten
model calls and seven tool calls. The model retained Hinglish after the driver switched to English; that is an observed
limitation, not a passing language-switch test. The separate [connected scenario](evidence/demo/connected_demo.md) uses
an explicitly labelled replay to reproduce slot contention and a no-safe-slot escalation.

## How it works

```mermaid
flowchart LR
  D["Driver<br/>phone, any language"] --> API
  C["Coordinator"] --> API
  API["FastAPI service<br/>tools · booking · scheduler"] --> PG[("PostgreSQL<br/>claims with an<br/>exclusion constraint")]
  API -- "masked text,<br/>bound tools" --> LLM["Language model<br/>(free tier)"]
  W["5-minute facility batch"] --> PG
```

- **One feasibility function** decides options, the facility plan, the Control Tower check and the final commit:
  dock type and weight, reefer, release time (gate-in or ETA plus a gate-to-dock allowance), the driver's limits,
  opening hours, Jaipur's 21:00 last start, outages, other bookings and trucks already unloading.
- **Booking** locks the truck and the dock, re-checks against committed state and writes the claim. A PostgreSQL
  exclusion constraint rejects overlapping active dock claims under concurrent writes. The old booking stays until a
  replacement commits in the same transaction.
- **The chat** offers the model at most seven tools that fit the conversation's state, masks personal data before every
  call (names in Indian scripts included), checks replies for unsupported clock times, tool syntax and excess questions,
  and falls back to working buttons if the model is down.
- **People stay in control** of cases with an owner and due time, no-show confirmation and warehouse approval at the
  third-party site.

The [architecture document](docs/architecture.md) covers the data model, the select transaction, the conversation
engine, scheduling, jobs and time, access control, failure handling and how the design holds at SetuHaul's scale.

## Results

| Measure | Result | Sample |
|---|---|---|
| Double bookings | **0** | race 10 clients × 5 runs; 5 concurrent driver chats; invariants after every test and live on the hosted database |
| Live assistant reached the right outcome | **6 / 6** expected outcomes, 0 model-call errors | 6 labelled conversations, free model |
| Priority-policy violations in the disruption replay | first-come-first-served **3**, priority + ageing **0** | same inputs, same feasibility function |
| Failure drills (database down, model timeout, usage cap, worker killed) | **4 / 4** pass | real processes |
| Browser journeys with real logins | local 5 / 5, hosted 6 / 6 | Chromium |
| Brief scenarios replayed | **14 / 14** | THR011 … SHP1019 |
| Automated tests | **121** pass, also in CI from a clean checkout | real 4-worker server and PostgreSQL |

Not measured yet: gate-in to dock-in waiting after rescheduling, coordinator time saved (no manual baseline), outcomes
with real drivers. Details and denominators: [evaluation](docs/10_evaluation.md); the brief's rubric mapped to evidence:
[docs/13](docs/13_rubric_map.md).

## Stack and library versions

| Layer | Library | Version |
|---|---|---|
| Runtime | Python | 3.12 |
| API | FastAPI / uvicorn | 0.165.0 / 0.32.1 |
| Validation | pydantic | 2.14.4 |
| Database driver | psycopg (binary, pool) | 3.2.13 |
| Auth tokens | PyJWT (crypto) | 2.15.1 |
| HTTP client (model gateway) | httpx | 0.28.1 |
| Database | PostgreSQL | 16 (Supabase in production) |
| Frontend | React / React DOM | 19.1.0 |
| Build | Vite / TypeScript | 6.4.6 / 5.8.3 |
| Styling | Tailwind CSS | 4.3.5 |
| Sign-in | @supabase/supabase-js | 2.119.2 |
| Icons, docs | lucide-react / react-markdown | 1.84.0 / 10.1.0 |
| Documentation diagrams | Mermaid (loaded on demand) | 12.4.0 |
| Model | OpenRouter free tier (`google/gemma-4-31b-it:free`, NVIDIA Nemotron fallbacks) | set in `.env` |
| Tests | pytest / Playwright (Chromium) | 9.2.0 / 1.58.0 |

Exact pins: [`requirements.lock`](requirements.lock), [`web/package-lock.json`](web/package-lock.json). Hosting: Vercel
(static UI + one Python function) and Supabase (PostgreSQL + Auth), both on free tiers.

## Run it locally

You need Python 3.12, PostgreSQL 16 and Node 22. The academy's input files go in `inputs/` (they are not in the
repository).

```bash
make dev        # install, local PostgreSQL, import, build the UI, serve http://127.0.0.1:8000 (local sign-in)
make test       # 121 integration tests on a real 4-worker server + PostgreSQL
make race       # the ten-client contention proof
make m4         # scenarios, evaluation, failure drills, browser smoke tests
make deploy     # Supabase + Vercel (see docs/07)
```

Without a model key the assistant reports that it is unavailable; permitted booking actions remain accessible through
the buttons. With a free
OpenRouter key in `.env`, `make smoke` and `make eval-live` use the real model.

## Repository

| Path | What |
|---|---|
| `app/` | the service: booking, feasibility, scheduler, conversation, model gateway, masking, cases, worker, live clock, admin |
| `web/` | React app: driver chat and coordinator workbench (visual design started in Lovable) |
| `migrations/` | schema, roles and constraints |
| `tests/` | integration tests, scenarios, race |
| `scripts/` | audit, import, race, evaluation, drills, load run, browser smoke, deploy |
| `docs/` | 01 problem definition · 02 manual process · 03 decision register · 05 booking core · 06 conversation · 08 scenarios and failures · 10 evaluation · 11 client readout · 12 reproduction · 13 rubric map · [architecture](docs/architecture.md) |
| `evidence/` | every generated result: audit, traces, race, scenarios, evaluation, drills, browser runs |

## What real operations would still need

An SMS or WhatsApp channel with verified numbers, telematics or FASTag ETAs instead of declared ones, an always-on
worker, integrations with the warehouses' own systems instead of the sandbox inbox, a model with higher rate limits than
the free tier, masking for unknown names without a cue, and a measured manual baseline before claiming time saved.

## Design trade-offs

The data audit found 23 issues, including unloading intervals that extend beyond their published slots and ETA fields
that mix estimates with observed arrivals. These findings shaped the shared feasibility check and the distinction
between source records, runtime changes and quarantined conflicts.

A small deterministic scheduler was sufficient for the measured workloads, so the project does not add a constraint
solver. Free-tier hosting keeps the demo accessible but has no always-on worker; due work runs on requests and a daily
job. The model is useful for interpreting messages, but its latency and language consistency remain visible limitations.

See [observed failures and regression fixes](docs/08_scenarios_and_failures.md) for the cases that changed the design,
and [evaluation](docs/10_evaluation.md) for sample sizes and results that have not been measured.

# SetuHaul driver exception desk

Truck drivers message SetuHaul when they run late. This service answers them in their own language, finds a dock window
that genuinely works for their truck, books it, and stays correct when ten drivers want the same slot at once.
Coordinators see only what needs a decision.

Built for the FDE Academy challenge brief *SetuHaul Logistics* (a third-party logistics company moving full-truckload
freight across North and West India), using the academy's 4 August 2026 operations snapshot, shared with permission.

**Live demo:** [driver app](https://setuhaul-exception-desk.vercel.app/driver) ·
[coordinator portal](https://setuhaul-exception-desk.vercel.app) ·
[architecture](docs/architecture.md) · [submission index](SUBMISSION.md)

<p>
  <img src="docs/screenshots/driver-held.png" width="24%" alt="Driver chat in Hinglish: options, then a held window">
  <img src="docs/screenshots/driver-hindi.png" width="24%" alt="Driver chat in Hindi ending in an owned escalation">
  <img src="docs/screenshots/control-tower.png" width="50%" alt="Control Tower: live dock grid and rule-by-rule check">
</p>

## Four questions

**Who uses it?** Drivers who are running late, on a phone, typing however they type ("tyre phat gaya, dedh ghanta late,
1 baje ke baad kuch milega?"). And the coordinators at the Jaipur and Gurugram facilities who decide dock windows.

**Which freight decision gets easier?** *Which replacement dock window can this truck be promised right now, and who has
to agree before it is true?* The driver gets a real answer in one chat; the coordinator only sees exceptions.

**Where does the language model earn its place?** At the edges, where the brief puts it: reading messy multi-turn
messages in any language, asking the one question that matters, keeping track of "the second one works, but I must leave
by 9", and explaining results. It never decides feasibility or books anything. Code and database constraints do, and
every time the assistant states must come from a tool result or the reply is sent back.

**How can you verify a booking under contention?** `make race` sends ten independent clients at one dock window through
the real 4-worker API. Exactly one wins, nine get a truthful refusal with the next option, and SQL checks prove nothing
overlaps: 5 runs, 12 of 12 checks each ([integrity report](evidence/integrity/integrity_report.md)). The same database
checks run live on the hosted site under *Scheduler → Booking integrity*.

## Try it (5 minutes)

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

<details>
<summary>All fifteen demo drivers</summary>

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

The codes are valid until 27 February 2027 (`python scripts/supabase_phone_setup.py` renews them).
</details>

Then write something like *"tyre puncture near Shahpura, around 90 minutes late, anything after 1 pm?"* in English,
Hindi, Hinglish or another language, compare the options and tap *Choose*.

**As a coordinator.** Sign in to the [portal](https://setuhaul-exception-desk.vercel.app) with the read-only reviewer
account: `setuhaul.reviewer@example.com` / `tyaL14zagFybaugYuGCtn8jc`. You can open every page for both facilities; anything
that would change data is disabled and refused by the server.

1. **Driver chats**: the conversation you just had, with the ETA, limits and booking the backend recorded from it.
2. **Exceptions**: Mohammed Salim's case with its evidence: ETA history, rejected windows, the transcript, the owner and
   the due time.
3. **Control Tower**: today's dock grid. Click an open window, type a shipment (e.g. `SHP1012`) and run the same
   feasibility check the booking uses, rule by rule.
4. **Scheduler**: the integrity checks running against the live database, the recorded race, and first-come-first-served
   versus priority-and-ageing on the open requests.

The demo is shared. Everything done with these logins is reset every night at 00:05 IST, when the base data is rebuilt.
The clock is anchored so the snapshot's 09:36 is the moment of that rebuild, and its later events arrive at their time.

## What is in it

| | |
|---|---|
| ![Driver options](docs/screenshots/driver-options.png) | **Driver app.** Phone sign-in; the current trip, appointment and latest ETA; a chat that answers in the driver's language and script; option cards that say "available when checked, not reserved", and states for held, awaiting warehouse, confirmed and assigned to a coordinator. |
| ![Exceptions](docs/screenshots/exceptions.png) | **Exceptions.** Cases that need a person (no safe window, a driver asking for someone, silence after two reminders, suspected no-show, emergencies), each with a complete hand-off record and actions: take over, message the driver, confirm a no-show, resolve. |
| ![Driver chats](docs/screenshots/driver-chats.png) | **Driver chats.** Every conversation live, with tool calls, guard verdicts and what the backend recorded. |
| ![Integrity](docs/screenshots/integrity.png) | **Scheduler.** Live database invariants, the recorded race, and the two scheduling policies compared on identical inputs. |
| ![Scheduler plan](docs/screenshots/scheduler-plan.png) | **Facility plan.** Every open rebooking request planned two ways; proposals only, nothing is booked. The chat agent uses the plan's pick when it is still feasible. |
| ![Phases](docs/screenshots/phases.png) | **Phases & Docs.** The decision register, problem definition, evaluation and client readout, inside the portal. |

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
  exclusion constraint makes overlapping dock time impossible even if the code were wrong. The old booking stays until a
  replacement commits in the same transaction.
- **The chat** offers the model at most seven tools that fit the conversation's state, masks personal data before every
  call (names in Indian scripts included), rejects replies with invented times, tool syntax or more than one question,
  and falls back to working buttons if the model is down.
- **People stay in control** of cases with an owner and due time, no-show confirmation and warehouse approval at the
  third-party site.

The [architecture document](docs/architecture.md) covers the data model, the select transaction, the conversation
engine, scheduling, jobs and time, access control, failure handling and how the design holds at SetuHaul's scale.

## Results

| Measure | Result | Sample |
|---|---|---|
| Double bookings | **0** | race 10 clients × 5 runs; 5 concurrent driver chats; invariants after every test and live on the hosted database |
| Live assistant reached the right outcome | **6 / 6**, 0 model errors | 6 labelled conversations, free model |
| Priority-policy violations in the disruption replay | first-come-first-served **3**, priority + ageing **0** | same inputs, same feasibility function |
| Failure drills (database down, model timeout, usage cap, worker killed) | **4 / 4** pass | real processes |
| Browser journeys with real logins | local 5 / 5, hosted 6 / 6 | Chromium |
| Brief scenarios replayed | **14 / 14** | THR011 … SHP1019 |
| Automated tests | **117** pass, also in CI from a clean checkout | real 4-worker server and PostgreSQL |

Not measured yet: gate-in to dock-in waiting after rescheduling, coordinator time saved (no manual baseline), outcomes
with real drivers. Details and denominators: [evaluation](docs/10_evaluation.md); the brief's rubric mapped to evidence:
[docs/13](docs/13_rubric_map.md).

## Stack and library versions

| Layer | Library | Version |
|---|---|---|
| Runtime | Python | 3.12 |
| API | FastAPI / uvicorn | 0.115.14 / 0.32.1 |
| Validation | pydantic | 2.14.4 |
| Database driver | psycopg (binary, pool) | 3.2.13 |
| Auth tokens | PyJWT (crypto) | 2.15.1 |
| HTTP client (model gateway) | httpx | 0.28.1 |
| Database | PostgreSQL | 16 (Supabase in production) |
| Frontend | React / React DOM | 19.1.0 |
| Build | Vite / TypeScript | 6.3.5 / 5.8.3 |
| Styling | Tailwind CSS | 4.3.5 |
| Sign-in | @supabase/supabase-js | 2.119.2 |
| Icons, docs | lucide-react / react-markdown | 1.84.0 / 10.1.0 |
| Documentation diagrams | Mermaid (loaded on demand) | 12.4.0 |
| Model | OpenRouter free tier (`google/gemma-4-31b-it:free`, NVIDIA Nemotron fallbacks) | set in `.env` |
| Tests | pytest, Playwright (Chromium) | pinned in `requirements-dev.txt` |

Exact pins: [`requirements.lock`](requirements.lock), [`web/package-lock.json`](web/package-lock.json). Hosting: Vercel
(static UI + one Python function) and Supabase (PostgreSQL + Auth), both on free tiers.

## Run it locally

You need Python 3.12, PostgreSQL 16 and Node 22. The academy's input files go in `inputs/` (they are not in the
repository).

```bash
make dev        # install, local PostgreSQL, import, build the UI, serve http://127.0.0.1:8000 (local sign-in)
make test       # 117 integration tests on a real 4-worker server + PostgreSQL
make race       # the ten-client contention proof
make m4         # scenarios, evaluation, failure drills, browser smoke tests
make deploy     # Supabase + Vercel (see docs/07)
```

Without a model key the assistant runs in its honest degraded mode and every button still works. With a free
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

## Building it

I started from a coordinator's job, not the model. First the data: an audit of the 18-table snapshot with runnable
queries (three anomalies proved, such as an "ETA" field that silently copies gate-in), a reconstruction of how one real
delay message is handled by hand, and written answers to all 13 decisions in the brief before any UI. Then the booking
core, because a wrong promise is the expensive failure: one feasibility function, dock time claimed under a lock and a
database constraint, the old booking kept until a replacement commits. Only then the conversation, with the model's job
kept narrow on purpose.

Running it against real use is where it improved. Observed failures became fixes with regression tests: a reasoning
model spending its token budget thinking and returning nothing; "late by one hour" recorded against the wrong basis; a
retried message re-running tools; the same truck planned twice; a free model writing a tool call as text instead of
making it; a Gurugram approval card arriving empty. Defining denominators, keeping replays apart from live runs and
stating what is unmeasured is what made those visible.

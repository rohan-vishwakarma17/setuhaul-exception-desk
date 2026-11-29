# SetuHaul driver exception desk

**Who uses it** — truck drivers who are running late, on a phone, in their own language; and SetuHaul coordinators at the
Jaipur and Gurugram facilities who decide dock windows.

**Which freight decision gets easier** — *which replacement dock window can this truck be promised right now, and who has to
agree before it is true.* The driver gets a real answer in one chat; the coordinator sees only what needs a decision.

**Where the LLM earns its place** — reading messy, multilingual, multi-turn driver messages ("tyre phat gaya, dedh ghanta
late, 1 baje ke baad kuch milega?"), asking the one question that matters, and explaining results. It never decides
feasibility or books anything: deterministic code and the database do, and every time it states must come from a tool.

**How to verify a booking under contention** — `make race`: ten independent clients race for one dock window through the
real 4-worker API; exactly one wins, nine get a truthful refusal with the next option, and SQL assertions prove there is no
overlap ([integrity report](evidence/integrity/integrity_report.md), 5 runs, 12/12 checks each).

> Live: **driver app** https://setuhaul-exception-desk.vercel.app/driver · **coordinator portal**
> https://setuhaul-exception-desk.vercel.app — demo logins are shared privately. Full index: [SUBMISSION.md](SUBMISSION.md).

## Demo path (5 minutes)

1. Driver app → sign in with a dummy driver's number and code (e.g. Manoj Sharma, +91 90000 10006) → *"tyre puncture near
   Shahpura, around 90 minutes late, anything after 1 pm?"* → the assistant asks if the delay is total, then shows free
   windows → tap **Choose**.
2. Coordinator portal (email) → **Driver chats**: the same conversation, live, with the recorded ETA, constraints and
   booking → **Exceptions**: at-risk bookings and owned cases → open a case, take over, message the driver.
3. **Control Tower**: today's dock grid, live from the booking database. Click an open window, type a shipment and run
   the same feasibility check the commit uses, rule by rule; book it from there. **Scheduler**: the live integrity
   invariants and the FCFS vs priority+ageing plan for open requests. **Phases & Docs**: decision register, readout.
4. **Manage**: add a driver (their phone becomes their login), a vehicle and a shipment, book it, record gate/dock steps,
   add a dock outage and watch affected holds go stale.

The academy snapshot (4 Aug 2026) is the base data: each day it is rebuilt at its 09:36 state and the clock is anchored so
that moment is *now*; its later events arrive at their time. Everything you add is kept.

| Driver (phone) | Coordinator — driver chats |
|---|---|
| ![driver](docs/screenshots/hosted-driver-live-reply.png) | ![chats](docs/screenshots/hosted-driver-chats.png) |

| Coordinator — exceptions | Manage |
|---|---|
| ![board](docs/screenshots/hosted-coordinator-board.png) | ![manage](docs/screenshots/hosted-manage.png) |

## How it works

[Architecture, booking state diagram and one chat turn](docs/architecture.md). React (Vercel static) · FastAPI (one
Vercel function) · Supabase Postgres + Auth (email for staff, phone OTP for drivers) · OpenRouter free models behind a
narrow gateway with a zero-spend guard · durable jobs, 5-minute facility batches and an outbox in the same database.

## Measured results ([docs/10](docs/10_evaluation.md))

| | Result | Sample |
|---|---|---|
| Double bookings | **0** | 10-client race × 5 runs; 5 concurrent driver chats; post-run SQL after every test |
| Live assistant reached the right outcome | **6/6**, 0 model errors | 6 labelled conversations, free model |
| Priority-policy violations, disruption replay | FCFS **3** → priority+ageing **0** | same inputs, same feasibility function |
| Failure drills (DB pause, model timeout, usage cap, worker SIGKILL) | **4/4** pass | real processes |
| Browser smoke, real logins | local 5/5, hosted 6/6 | Chromium |
| Replayable scenarios | **14/14** | THR011 … SHP1019 |

Not measured: gate-in → dock-in wait after rescheduling, coordinator time saved (no baseline), real-driver outcomes.

## Run it

Python 3.12, PostgreSQL 16 (Homebrew), Node 22. The official inputs go in `inputs/` (private, git-ignored).

```bash
make dev        # install, local Postgres, database + UI build, serve on http://127.0.0.1:8000 (dev sign-in)
make test       # 111 tests on a real 4-worker server + Postgres
make race       # the integrity proof
make m4         # scenarios, evaluation, failure drills, browser smoke
make deploy     # Supabase + Vercel (docs/07; needs SUPABASE_DB_URL and a Vercel token in .env)
```

Reproduced from a fresh clone: [docs/12](docs/12_reproduction.md).

## Case study — one builder

I started from a coordinator's job, not the model: audited the 18-table snapshot with runnable queries (three verified
anomalies, e.g. an "ETA" field that silently copies gate-in), reconstructed the manual process for one real delay message,
and wrote down all 13 page-8 decisions before any UI. The booking core came next, because a wrong promise is the expensive
failure: one feasibility function for options, scheduling and commit; dock time claimed under a lock and a database
exclusion constraint; the old booking kept until a replacement commits. Only then the conversation — and the model's job
stayed narrow on purpose.

Running it against reality is where it got better. Ten observed failures became fixes with regression tests: a reasoning
model spending its whole token budget thinking and returning nothing; "late by one hour" silently recorded against the
wrong basis; a messaging retry re-running tools; the same truck planned twice; a driver told their own trip "isn't
assigned to you"; a second chat for a trip crashing the hosted page. The analytics habit — define the denominator, keep
replays apart from live runs, publish what is unmeasured — is what made those visible.

What real freight operations would still need: an SMS provider and verified phones, telematics/FASTag ETAs, an always-on
worker, warehouse integrations instead of the sandbox inbox, masking for names in Indic scripts, and a measured manual
baseline before claiming time saved.

## Repository map

`app/` service (booking, feasibility, scheduler, conversation, live clock, admin, worker) · `web/` React UI (design ported from the Lovable "Jaipur Dockflow Control Tower" project; Tailwind) ·
`migrations/` schema + roles · `tests/` 111 integration tests · `scripts/` audit, import, race, evaluation, drills, load,
browser, deploy · `docs/` 01–12 + architecture · `evidence/` every generated result · [PROGRESS.md](PROGRESS.md) resume notes.

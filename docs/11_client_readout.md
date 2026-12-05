# Client readout - SetuHaul exception desk

*For: Head of Operations and the Jaipur / Gurugram warehouse planners · one page · demo on the 4 August 2026 snapshot*

**What changes for your team.** A driver who is late types it in their own words - Hindi, Hinglish, English or another
language - on a phone page. The assistant asks at most one question, records the new arrival, shows dock windows that are
genuinely free *for that truck*, and books the one the driver picks. Coordinators open the portal to see only what needs a
decision, every driver chat as it happens, and who owns each open case.

**How allocation works (policy, configurable).**
- Options are checked against the truck's real constraints: dock type and weight limit, reefer, release time (gate-in + 15
  min, or the declared ETA), unload duration, outages, existing bookings, the driver's earliest/latest, Jaipur's 21:00 last
  start. A cargo weight above a dock's limit is never offered.
- Trucks already unloading are protected until a conservative end (expected end or now + 10 min, whichever is later).
- Competing requests in the same 5-minute window are ranked by priority with bounded ageing (+1 per 30 min waited, capped
  at HIGH - a LOW truck cannot wait forever, nothing overtakes CRITICAL), then waiting time.
- Jaipur (company-operated) confirms immediately; Gurugram (third-party) holds the window up to 30 minutes for the
  warehouse's approval. A sent e-mail never counts as a confirmation.

**Results so far (measured, small samples - see docs/10).**
- 0 double bookings: 5 runs of 10 drivers racing for one window (1 winner, 9 truthful refusals each); 5 drivers chatting at
  once; every test run checks the database afterwards.
- Live assistant: 6/6 labelled conversations reached the right outcome; 0 model errors; mean 0.67 clarifying questions.
- Priority policy vs first-come-first-served in a disruption replay: priority violations 3 → 0, weighted delay
  2,000 → 1,640 minutes, nobody unserved.
- Failure drills pass: database outage (clean "try again", no partial bookings), model timeout (buttons still work), worker
  crash (no lost or doubled batch).

**Human control.** Booking status comes from the backend. A reply check rejects unsupported clock times; it does not prove
all natural-language claims correct. Coordinators own cases (no safe slot, unresponsive driver after two reminders, suspected no-show,
emergencies) with a due time; they confirm no-shows and can take over any chat. Displacing a confirmed truck is never
automatic.

**Limits and open risks.**
- Demo data: the academy snapshot, moved to today, plus 13 synthetic presentation drivers rebuilt daily on the hosted
  demo; no real drivers or measured coordinator time saved yet.
- Phone login uses Supabase *test numbers*; real phones need an SMS provider (paid).
- Free-tier model: replies take ~20–60 s and depend on free-tier availability; the honest fallback keeps the booking
  path working.
- No GPS/FASTag feed yet - arrival times come from drivers and gate events.
- Known names and supported name phrases are masked across Indian scripts; unknown names without a cue can be missed.
- Language switching is imperfect: the recorded browser test retained Hinglish after an English follow-up.
- Hosted on free tiers (Vercel + Supabase): no always-on worker; due work runs on requests and a nightly job.

**Policies requiring client confirmation.** Confirm the gate-to-dock allowance and no-show grace per site; whether the 21:00 last-start
rule may be overridden by a shift manager; and the warehouse approval window for third-party sites.

# Architecture

Principle (instructor Q&A, brief §4): probabilistic language understanding is separated from deterministic decisions and
database writes. The model reads and explains; the backend decides what is feasible and what is booked.

## System

```mermaid
flowchart LR
  subgraph Clients
    D["Driver app /driver<br/>phone OTP · any language"]
    C["Coordinator portal /<br/>email sign-in · exceptions · driver chats · manage"]
    W["Warehouse sandbox inbox<br/>(simulated, labelled)"]
  end
  subgraph Supabase
    A["Supabase Auth<br/>JWT (ES256, JWKS)"]
    subgraph Postgres
      OPS[("ops.* — runtime<br/>bookings · claims · chats · cases · outbox · jobs")]
      SRC[("source.* — academy snapshot<br/>read-only evidence")]
      META[("meta.* — sign-in links")]
    end
  end
  subgraph Vercel
    UI["React build (static)"]
    API["FastAPI function<br/>authz · booking service · tools"]
  end
  LLM["LLM gateway → OpenRouter :free<br/>(zero-spend guard, caps, REPLAY adapter)"]
  D & C & W --> UI
  D & C & W -- "bearer JWT" --> API
  D & C -- sign in --> A
  API -- "verify JWKS; email → role link; phone → one active driver" --> A
  API -- "setuhaul_app role (no source.*)" --> OPS
  API -- "owner role: daily base reload + seed feed only" --> SRC
  API -- "masked text + bound tools" --> LLM
  LLM -- "tool calls / words" --> API
```

* **Feasibility, options, holds, confirmation** — `app/feasibility.py`, `app/booking.py`: one feasibility function for
  options, the scheduler and the commit; dock intervals claimed under a dock lock and a database exclusion constraint.
* **Conversation** — `app/conversation.py`: state-bound tools (≤ 7), PII masked before every model call, reply guard
  (times must come from tools; one question per reply), degraded mode with buttons when the model is unavailable.
* **Worker** — `app/worker.py`, `app/live.py`: 5-minute facility batches, outbox, no-show flags, driver nudges, the seed
  feed; on Vercel it runs on ordinary requests (≤ every 20 s) plus a daily cron.
* **Live clock** — the seed (4 Aug 2026) is rebuilt each day at its 09:36 state and the clock is anchored so that moment
  is "now"; everything added at runtime is kept across reloads.

## Booking states

```mermaid
stateDiagram-v2
  direction LR
  [*] --> Quote: get_options (no capacity used)
  Quote --> Refused: select — window taken / rule fails<br/>(truthful reason + next option)
  Quote --> Held: select — dock claimed (5 min)
  Held --> Confirmed: company-operated facility<br/>+ verified gross weight
  Held --> AwaitingWarehouse: third-party facility
  AwaitingWarehouse --> Confirmed: warehouse APPROVE (≤ 30 min)
  AwaitingWarehouse --> Rejected: warehouse REJECT
  Held --> Expired: deadline passes
  AwaitingWarehouse --> Expired: 30 min pass
  Held --> Stale: new outage on that dock
  Confirmed --> InProgress: dock-in
  InProgress --> Completed: gate-out
  Confirmed --> NoShowSuspected: slot + facility grace, no gate-in
  NoShowSuspected --> NoShow: coordinator confirms
  Confirmed --> Superseded: replacement confirmed
  Refused --> [*]
  Rejected --> [*]
  Expired --> [*]
  Stale --> [*]
  Completed --> [*]
  NoShow --> [*]
  Superseded --> [*]
```

The old booking stays current until a replacement commits in the same transaction (supersede + confirm + claim + audit +
notification). Rejection, expiry and staleness release only the hold's claim; the original booking is untouched.

## One chat turn

```mermaid
sequenceDiagram
  participant Dr as Driver
  participant API
  participant M as Model (OpenRouter)
  participant DB as Postgres
  Dr->>API: "Tyre puncture, 90 min late, slot after 1?" (idempotency key)
  API->>DB: authorise principal + conversation; store turn; mask PII
  API->>M: system rules + masked history + bound tools
  M-->>API: record_eta / set_constraints / get_options
  API->>DB: validated commands (parameterised; feasibility in code)
  API->>M: tool results (masked)
  M-->>API: reply in the driver's language
  API->>API: guard: every time from tools? one question?<br/>(else sent back once; else honest fixed text)
  API->>DB: store reply + tool trace + guard; audit
  API-->>Dr: reply + option cards (the card buttons book through the same service)
```

# SetuHaul driver exception desk

**Status: Milestone 3 — driver chat, coordinator workbench and booking core run locally; the live-model run is pending an API key.** See [PROGRESS.md](PROGRESS.md).

- **Who uses it:** truck drivers reporting delays by chat; SetuHaul coordinators deciding replacement dock windows.
- **Decision that gets easier:** which replacement window a truck can be promised, and who must agree before it is true.
- **Where the LLM earns its place:** reading messy multi-turn driver language and explaining tool results — never deciding feasibility or commitment.
- **How to verify a booking under contention:** `make race` — ten independent clients race one dock window through the real API; one wins, nine get a truthful refusal; SQL assertions in [the integrity report](evidence/integrity/integrity_report.md).

## Reproduce

Python 3.12 and Homebrew PostgreSQL 16 (no Docker needed yet):

```bash
make setup
```

```bash
make m1
```

```bash
make test
```

```bash
make race
```

To explore the app (demo sign-in with synthetic identities):

```bash
make web
```

```bash
make serve
```

Then open http://127.0.0.1:8000.

## Milestone 1 detail

Put the official inputs in `inputs/` (see [inputs/README.md](inputs/README.md)), then:

```bash
make m1
```

Outputs: `evidence/audit/rebuild.json`, `evidence/audit/audit_results.md`, `evidence/audit/trace_MSG001.md`, `evidence/audit/trace_MSG016.md`.

## Documents

1. [Problem Definition Sheet and data audit](docs/01_problem_definition.md)
2. [Reconstructed manual process](docs/02_manual_process.md)
3. [Decision register (draft)](docs/03_decision_register.md)
4. [Architecture sketch](docs/04_architecture_sketch.md)
5. [Booking core: import, feasibility, lifecycle, scheduling, integrity](docs/05_booking_core.md)
6. [Conversation, hand-off and operations](docs/06_conversation_and_operations.md)
7. [Hosted Supabase Auth setup](docs/07_hosted_auth_setup.md)

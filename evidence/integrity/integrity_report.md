# Integrity proof — latest real execution

Generated 2026-11-29 14:07 UTC from `evidence/integrity/race_results.json` (written by `make race`). Server: uvicorn, 4 worker processes, one pool each; 10 independent HTTP clients per run; local PostgreSQL 16. **5 runs, all passed.**

Fixture: `morning` (09:36) + `race10` — 10 synthetic drivers/shipments (tagged `SYNTHETIC:race10`; 9 t, 45 min, verified GVW invented), each with an original confirmed booking 15:00–18:00. Target: `SLOT-JAI-021` (D2 14:00–14:45), prevalidated by every client via `/options`. Clients meet at a database-backed barrier at the claim boundary, then commit.

| run | winner | 409 STALE_OPTION | barrier | latency min–max ms | checks |
|---|---|---|---|---|---|
| 1 | client 06 → `APT-RT-9efb64b271` | 9 | 10/10 | 34.4–78.1 | 12/12 |
| 2 | client 09 → `APT-RT-f00bb2a159` | 9 | 10/10 | 32.2–71.8 | 12/12 |
| 3 | client 08 → `APT-RT-a35f933d62` | 9 | 10/10 | 23.2–50.9 | 12/12 |
| 4 | client 06 → `APT-RT-623de51083` | 9 | 10/10 | 22.7–50.2 | 12/12 |
| 5 | client 04 → `APT-RT-7a1f989f8a` | 9 | 10/10 | 21.3–50.2 | 12/12 |

## Assertions per run

- `all_10_responded`: pass
- `exactly_one_confirmed`: pass
- `nine_truthful_refusals`: pass
- `losers_offered_next_option`: pass
- `barrier_met_by_all_10`: pass
- `no_overlapping_active_claims`: pass
- `at_most_one_current_active_per_shipment`: pass
- `no_orphan_claims`: pass
- `one_active_claim_on_target_owned_by_winner`: pass
- `loser_originals_preserved`: pass
- `winner_original_superseded`: pass
- `one_business_notification`: pass

## What a losing driver is told (run 1, client 01, correlation `race-1-989e3b-c01`)

> The 14:00 window on D2 was available when checked at 09:36, but it is no longer free. Your current booking is unchanged. Next option: D1 14:00–14:45.

## Post-run SQL (run 1)

```json
{
 "invariants": {
  "overlapping_active_claims": [],
  "shipments_with_multiple_current_active": [],
  "active_claims_without_live_owner": [],
  "live_appointment_without_claim": []
 },
 "active_claims_on_target": [
  {
   "shipment_id": "SHP-SYN-06",
   "kind": "APPOINTMENT",
   "appointment_id": "APT-RT-9efb64b271"
  }
 ],
 "confirm_notifications": [
  {
   "shipment_id": "SHP-SYN-06",
   "dedupe_key": "CONFIRMED:APT-RT-9efb64b271"
  }
 ],
 "holds_by_state": [
  {
   "state": "CONFIRMED",
   "n": 1
  }
 ]
}
```

## Other concurrency drills (tests/test_concurrency.py)

| drill | result asserted |
|---|---|
| same shipment, two slots, concurrently | serialised by the shipment lock; exactly one current active appointment; chain linked |
| adjacent windows on one dock (75-min from 13:00 vs 45-min from 14:00) | one CONFIRMED, one REFUSED, no overlap |
| outage races booking ×5 | either booking refused STALE, or booking committed first and flagged at-risk by the outage |
| warehouse approval races expiry ×12 | terminal states {'EXPIRED': 2, 'CONFIRMED': 10}; CONFIRMED ⇒ exactly one appointment, EXPIRED ⇒ none |
| duplicate warehouse callback | 409 ALREADY_DECIDED, no change |
| same Idempotency-Key, concurrently and after a lost response | one appointment, identical result returned; changed payload → 422 |
| fault injected after supersede, before commit | APT1006 still current; no hold, appointment, idempotency or outbox row persisted |
| 10 raw DB connections insert one interval (no service, no dock lock), last 20 runs | always 1 inserted; rejections [{'inserted': 1, 'exclusion_violation': 9}, {'exclusion_violation': 9, 'inserted': 1}, {'exclusion_violation': 9, 'inserted': 1}, {'exclusion_violation': 9, 'inserted': 1}, {'exclusion_violation': 9, 'inserted': 1}, {'inserted': 1, 'exclusion_violation': 9}, {'inserted': 1, 'exclusion_violation': 9}, {'exclusion_violation': 9, 'inserted': 1}, {'exclusion_violation': 9, 'inserted': 1}, {'inserted': 1, 'exclusion_violation': 9}, {'exclusion_violation': 9, 'inserted': 1}, {'inserted': 1, 'exclusion_violation': 9}, {'exclusion_violation': 9, 'inserted': 1}, {'inserted': 1, 'exclusion_violation': 9}, {'exclusion_violation': 9, 'inserted': 1}, {'exclusion_violation': 9, 'inserted': 1}, {'inserted': 1, 'exclusion_violation': 9}, {'inserted': 1, 'exclusion_violation': 9}, {'inserted': 1, 'exclusion_violation': 9}, {'exclusion_violation': 9, 'inserted': 1}] — Postgres may abort concurrent exclusion checks with DeadlockDetected, so the service retries those (idempotently) and its dock lock avoids them |
| direct writes | overlapping ACTIVE claim → ExclusionViolation; active appointment with is_current=false → CheckViolation; app role reading source.drivers → InsufficientPrivilege |

**Scope of this proof.** It covers one facility on one database, with dev-issued JWTs (same verification path as Supabase HS256 tokens). It does not cover hosted Postgres, network partitions or a sustained load test (Milestone 4).

# Scheduler comparison — FCFS vs priority-and-ageing (generated)

Same inputs, same feasibility function, same horizon. Fixture `batch0955` (09:55). Requests: SHP1006, SHP1012, SHP1013, SHP1014 (open driver exceptions); SHP1009's CRITICAL D4 11:00 commitment and all confirmed work protected; SHP1013/SHP1014 pending requests released for re-planning.

## seed_batch_0955

| metric | FCFS | priority+ageing |
|---|---|---|
| requests | 4 | 4 |
| served | 4 | 4 |
| unserved | 0 | 0 |
| weighted_delay_min | 1280 | 1280 |
| mean_delay_min | 85.0 | 85.0 |
| changes_to_current | 3 | 3 |
| priority_violations | 0 | 0 |

**fcfs**

| # | shipment | priority (eff.) | waited | ready | proposal | delay min | reason codes |
|---|---|---|---|---|---|---|---|
| 1 | SHP1013 | NORMAL (3) | 36 | 11:15 | D2 13:00–14:00 | 105 | EARLIEST_FEASIBLE, NEEDS_ETA_CONFIDENCE |
| 2 | SHP1012 | NORMAL (2) | 26 | 11:25 | D1 13:00–13:45 | 95 | EARLIEST_FEASIBLE, NEEDS_DRIVER_LATEST |
| 3 | SHP1006 | HIGH (3) | 21 | 11:35 | D3 13:00–13:45 | 60 | EARLIEST_FEASIBLE |
| 4 | SHP1014 | CRITICAL (4) | 11 | 11:40 | D4 13:00–14:15 | 80 | EARLIEST_FEASIBLE, NEEDS_GROSS_WEIGHT |

**priority_ageing**

| # | shipment | priority (eff.) | waited | ready | proposal | delay min | reason codes |
|---|---|---|---|---|---|---|---|
| 1 | SHP1014 | CRITICAL (4) | 11 | 11:40 | D2 13:00–14:15 | 80 | EARLIEST_FEASIBLE, NEEDS_GROSS_WEIGHT |
| 2 | SHP1013 | NORMAL (3) | 36 | 11:15 | D4 13:00–14:00 | 105 | EARLIEST_FEASIBLE, NEEDS_ETA_CONFIDENCE |
| 3 | SHP1006 | HIGH (3) | 21 | 11:35 | D1 13:00–13:45 | 60 | EARLIEST_FEASIBLE |
| 4 | SHP1012 | NORMAL (2) | 26 | 11:25 | D3 13:00–13:45 | 95 | EARLIEST_FEASIBLE, NEEDS_DRIVER_LATEST |

## what_if_D3_D4_out_13_14

| metric | FCFS | priority+ageing |
|---|---|---|
| requests | 4 | 4 |
| served | 4 | 4 |
| unserved | 0 | 0 |
| weighted_delay_min | 2000 | 1640 |
| mean_delay_min | 115.0 | 115.0 |
| changes_to_current | 3 | 3 |
| priority_violations | 3 | 0 |

**fcfs**

| # | shipment | priority (eff.) | waited | ready | proposal | delay min | reason codes |
|---|---|---|---|---|---|---|---|
| 1 | SHP1013 | NORMAL (3) | 36 | 11:15 | D2 13:00–14:00 | 105 | EARLIEST_FEASIBLE, NEEDS_ETA_CONFIDENCE |
| 2 | SHP1012 | NORMAL (2) | 26 | 11:25 | D1 13:00–13:45 | 95 | EARLIEST_FEASIBLE, NEEDS_DRIVER_LATEST |
| 3 | SHP1006 | HIGH (3) | 21 | 11:35 | D1 14:00–14:45 | 120 | EARLIEST_FEASIBLE |
| 4 | SHP1014 | CRITICAL (4) | 11 | 11:40 | D2 14:00–15:15 | 140 | EARLIEST_FEASIBLE, NEEDS_GROSS_WEIGHT |

Violations: SHP1006 (HIGH) after SHP1013 (NORMAL) on a window it could use (D2 13:00); SHP1006 (HIGH) after SHP1012 (NORMAL) on a window it could use (D1 13:00); SHP1014 (CRITICAL) after SHP1013 (NORMAL) on a window it could use (D2 13:00)

**priority_ageing**

| # | shipment | priority (eff.) | waited | ready | proposal | delay min | reason codes |
|---|---|---|---|---|---|---|---|
| 1 | SHP1014 | CRITICAL (4) | 11 | 11:40 | D2 13:00–14:15 | 80 | EARLIEST_FEASIBLE, NEEDS_GROSS_WEIGHT |
| 2 | SHP1013 | NORMAL (3) | 36 | 11:15 | D4 14:00–15:00 | 165 | EARLIEST_FEASIBLE, NEEDS_ETA_CONFIDENCE |
| 3 | SHP1006 | HIGH (3) | 21 | 11:35 | D1 14:00–14:45 | 120 | YIELDED_TO_PROTECT_LATER_DEADLINE |
| 4 | SHP1012 | NORMAL (2) | 26 | 11:25 | D1 13:00–13:45 | 95 | EARLIEST_FEASIBLE, NEEDS_DRIVER_LATEST |

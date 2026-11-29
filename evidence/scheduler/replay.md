# Scheduler before/after replay (decision 8)

Generated 2026-11-29T15:21:19+00:00 by `tests/test_scheduler_replay.py`. Same facility, same feasibility function, injected clock. Planning creates no booking (checked: 0 appointments/holds added).

| | Before (08:25) | After (09:36) |
|---|---|---|
| SHP1002 (unloading) | fixed work D2 since 08:05, protected until 09:18 | fixed work D2 since 08:05, protected until 09:46 |
| SHP1003 (early) | ready 08:35 (GATE_OBSERVED); booking CONFIRMED 09:00; proposal D4 09:00–09:45 | ready 08:35 (GATE_OBSERVED); booking CONFIRMED 09:00; proposal D2 10:00–10:45 |
| SHP1004 (late) | ready 09:00 (PLAN); booking CONFIRMED 09:00; proposal no open request | ready 09:40 (GATE_OBSERVED); booking CONFIRMED 09:00; proposal D1 11:00–12:00 |

SHP1002's protected end grows from 09:18 (expected unload end) to 09:46 (now + 10 min buffer) because the unload overran; no window on D2 is proposed before it. SHP1004's arrival is unknown at 08:25 and observed at 09:25 (ready 09:40 after the 15-min gate-to-dock allowance).
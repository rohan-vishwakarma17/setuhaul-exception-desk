# Interactive load run — 5 concurrent drivers (M4)

Run 2026-11-29T13:45:24+00:00 · 4-worker API · live model (OpenRouter :free, zero spend) · morning fixture · `scripts/load_run.py`.
Different question from the 10-client race: concurrent *conversations*, not one contended slot.

| Measure | Result |
|---|---|
| Users / wall time | 5 / 69.6 s |
| HTTP 5xx / client errors | 0 / 0 |
| Latency: open chat (median / max) | 11 / 12 ms |
| Latency: message (median / max) | 23238 / 34038 ms |
| Latency: show options (median / max) | 17703 / 40889 ms |
| Latency: choose 1 (median / max) | 5463 / 8409 ms |
| Assistant turns: LIVE / DEGRADED | 15 / 0 of 15 |
| Outcomes | DRV013 CONFIRMED, DRV012 CONFIRMED, DRV014 REFUSED, DRV001 REFUSED, DRV006 REFUSED |
| Confirmed bookings / invariant violations | 2 / 0 |
| **Pass** (no 5xx, no double booking) | **True** |

Latency is dominated by the free model (each chat step is 1–3 model calls); bookings and options are decided in milliseconds by the backend. Degraded turns, if any, are free-tier rate limits, shown honestly to the driver.
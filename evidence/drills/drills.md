# Failure drills (M4)

Run 2026-11-29T16:28:09+00:00 by `scripts/failure_drills.py` — real servers, real Postgres stop/start, real SIGKILL. No mocks.

## PASS: Database pause (Postgres stopped under a running 2-worker API)

```json
{
  "health_before": 200,
  "health_while_down": 503,
  "health_body": {
    "code": "DB_UNAVAILABLE",
    "message": "The booking system is briefly unavailable. Nothing was changed — please try again in a moment.",
    "detail": {
      "retryable": true
    }
  },
  "command_while_down": {
    "status": 503,
    "body": {
      "code": "DB_UNAVAILABLE",
      "message": "The booking system is briefly unavailable. Nothing was changed — please try again in a moment.",
      "detail": {
        "retryable": true
      }
    }
  },
  "seconds_to_answer_while_down": 0.0,
  "seconds_to_recover_after_restart": 0.0,
  "retry_same_key_after_recovery": {
    "status": 200,
    "outcome": "CONFIRMED"
  },
  "second_retry": {
    "replayed": true,
    "same_appointment": true
  },
  "invariants": {
    "overlapping_active_claims": 0,
    "multiple_current_bookings": 0
  },
  "pass": true
}
```

## PASS: Model timeout (OpenRouter timeout forced to 1 ms)

```json
{
  "turn_mode": "DEGRADED",
  "guard": "MODEL_UNAVAILABLE:TIMEOUT",
  "reply": "Our assistant is unavailable right now, but your trip is saved. You can tap 'Show options' to see open windows, or 'Ask a coordinator' and a person will pick this up.",
  "degraded_buttons_offered": true,
  "show_options_button": {
    "mode": "DEGRADED",
    "cards": [
      "options"
    ],
    "text": "Windows available when checked at 09:36: 1) D1 13:00–13:45; 2) D2 13:00–13:45; 3) D3 13:00–13:45. Reply with the number you want."
  },
  "pass": true
}
```

## PASS: Model usage cap / quota exhausted (per-conversation cap 0)

```json
{
  "turn_mode": "DEGRADED",
  "guard": "MODEL_UNAVAILABLE:CAP_REACHED",
  "reply": "Our assistant is unavailable right now, but your trip is saved. You can tap 'Show options' to see open windows, or 'Ask a coordinator' and a person will pick this up.",
  "model_calls_recorded": 1,
  "pass": true
}
```

## PASS: Worker crash (SIGKILL) with a queued batch, restart after the window passed

```json
{
  "job_before_crash": "PENDING",
  "job_after_restart": "DONE",
  "attempts": 2,
  "batch_runs_for_window": 1,
  "pass": true
}
```

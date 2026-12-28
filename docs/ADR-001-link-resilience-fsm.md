# ADR-001: Deterministic Link-Resilience Finite State Machine

- **Status:** Accepted
- **Date:** 2026-12-28

## Context
UAV links operating in contested RF/EW environments experience burst packet loss, latency spikes, and complete multi-second blackouts. Naive binary `online/offline` flags either flap noisily under 15–30% loss (causing operator alarm fatigue) or fail to surface autonomous failsafe assumptions (`RTL`) during prolonged silence.

## Decision
Model link health via a pure, clock-injected **`LinkStateMachine`** with six explicit states (`DISCONNECTED`, `CONNECTED`, `DEGRADED`, `LINK_LOST`, `FAILSAFE_RTL`, `RECOVERED`) and hysteresis recovery:
- `DEGRADED`: heartbeat age `>= 1.5s`, rolling packet loss `>= 15%`, or RTT `> 400ms`.
- `LINK_LOST`: heartbeat age `>= 3.5s`; switches UI to dead-reckoning projection and blocks operator command transmission.
- `FAILSAFE_RTL`: blackout duration `>= 10.0s`, aligned with ArduPilot `FS_GCS_ENABLE=1` / `FS_GCS_TIMEOUT=10`.
- **Hysteresis:** `DEGRADED -> CONNECTED` requires `3` consecutive healthy frames (`loss < 5%`, `age <= 1.0s`).

## Consequences
- **Positive:** Zero alert flapping, 100% deterministic millisecond unit tests (clock injected), clean audit trail in `link_incidents`.
- **Tradeoff:** Thresholds must stay aligned with vehicle failsafe parameters (`sitl/params/copter-resilience.parm`).

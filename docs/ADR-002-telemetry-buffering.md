# ADR-002: Bounded Edge Ring Buffer & Idempotent Sequence Reconciliation

- **Status:** Accepted
- **Date:** 2026-12-28

## Context
During an EW blackout, the UAV continues flying and generating 10Hz telemetry (including the critical flight path executed while returning to launch). Unbounded in-memory queues risk OOM crashes on resource-constrained companion computers (Raspberry Pi / Jetson), while naive replay on reconnect creates duplicate rows in flight logs.

## Decision
1. Buffer unacknowledged frames in a bounded **`TelemetryRingBuffer`** (`maxlen=2000` frames ≈ 3.3 minutes at 10Hz, ~500 KB RAM), evicting oldest frames if exceeded (`drop-oldest` beats edge OOM).
2. Assign monotonically increasing `seq_id` per flight session (`session_id` UUID generated per adapter lifecycle) and persist telemetry using composite primary key `(uav_id, session_id, seq_id)` with `INSERT OR IGNORE` — preventing silent data drops across process restarts while keeping replay 100% idempotent.
3. Upon transitioning into `RECOVERED` (or stabilizing back to `CONNECTED` after partial loss in `DEGRADED`), drain all buffered dropped frames (`drain_all()`), tag `replayed=True`, bulk-insert idempotently, and reconcile link state.

## Consequences
- **Positive:** Constant memory ceiling on edge hardware, zero duplicate flight-log rows even if a reconnect drops mid-replay, full post-mission trajectory reconstruction.
- **Tradeoff:** Blackouts longer than ~3.3 minutes at 10Hz lose the oldest buffered ticks (tracked via `evicted_count`).
- **v3 Evolution:** Extended in [`ADR-004-cpp20-edge-companion-agent.md`](ADR-004-cpp20-edge-companion-agent.md), which moves store-and-forward durability onto the onboard C++20 `edge-agent` backed by disk **SQLite WAL** (`pending_frames`) and `AckTelemetryUpTo` while preserving ground-side `(uav_id, session_id, seq_id)` idempotency.

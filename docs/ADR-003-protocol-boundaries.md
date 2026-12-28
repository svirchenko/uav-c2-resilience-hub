# ADR-003: Hexagonal Protocol Boundary Between MAVLink UDP and C2 Core

- **Status:** Accepted
- **Date:** 2026-12-28

## Context
MAVLink binary/UDP dialects (`pymavlink` / `mavsdk`) are tightly coupled to flight-controller specifics and require running ArduPilot SITL or hardware for end-to-end verification. Coupling C2 Core directly to MAVLink slows CI, complicates cross-platform (Windows/Apple Silicon) evaluation, and makes unit testing brittle.

## Decision
Isolate flight-controller protocols behind **`UavLinkProtocol`** (`src/uav_c2/gateway/ports.py`). Provide two first-class implementations:
- **`MavlinkAdapter`**: Real UDP MAVLink integration for ArduPilot Copter SITL (`docker-compose.yml`).
- **`MockUavAdapter`**: Zero-dependency 10Hz kinematics simulator mirroring ArduPilot's arm/takeoff/AUTO/10s-GCS-loss-RTL lifecycle (`docker-compose.mock.yml` and local dev/CI).

## Consequences
- **Positive:** Any reviewer can run the full C2 stack locally in <5 seconds (`UAV_ADAPTER=mock`) or switch to real ArduPilot SITL (`UAV_ADAPTER=mavlink`) with zero code changes; future PX4 or gRPC/mTLS edge adapters plug in cleanly.
- **Tradeoff:** `MockUavAdapter` approximates copter kinematics rather than full aerodynamic/wind physics (covered by SITL mode).

# ADR-003: Hexagonal Protocol Boundary Between MAVLink 2 and C2 Core

- **Status:** Accepted
- **Date:** 2026-12-28

## Context
MAVLink binary dialects (`pymavlink` / `mavsdk`) are tightly coupled to flight-controller specifics and require running ArduPilot SITL or hardware for end-to-end verification. Coupling C2 Core directly to MAVLink slows CI, complicates cross-platform (Windows/Apple Silicon) evaluation, and makes unit testing brittle.

## Decision
Isolate flight-controller protocols behind **`UavLinkProtocol`** (`src/uav_c2/gateway/ports.py`). Provide two first-class implementations:
- **`MavlinkAdapter`**: Real MAVLink 2 integration over TCP (`tcp:sitl:5760`) or UDP for ArduPilot Copter SITL (`docker-compose.yml`), supporting `COMMAND_ACK` / `MISSION_ACK` validation, `TIMESYNC` RTT probing, `RADIO_STATUS` RSSI/noise telemetry, and optional MAVLink v2 message signing, paired with `QgcMavlinkProxy` (`:5762`) for parallel QGroundControl access.
- **`MockUavAdapter`**: Zero-dependency 10Hz kinematics simulator mirroring ArduPilot's arm/takeoff/AUTO/10s-GCS-loss-RTL lifecycle (`make run-local` and unit/integration CI).

## Consequences
- **Positive:** Any reviewer can run the full C2 stack locally in <5 seconds (`UAV_ADAPTER=mock`) or run real containerized ArduPilot SITL (`docker compose up --build -d`) with zero code changes; future PX4 or gRPC/mTLS edge adapters plug in cleanly.
- **Tradeoff:** `MockUavAdapter` approximates copter kinematics rather than full aerodynamic/wind physics (covered by SITL mode).
- **v3 Evolution:** Realized in [`ADR-004-cpp20-edge-companion-agent.md`](ADR-004-cpp20-edge-companion-agent.md) via `GrpcEdgeAdapter` (`UAV_ADAPTER=grpc_edge`), implementing `UavLinkProtocol` for outbound mTLS streams from the C++20 `edge-agent`.

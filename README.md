# UAV C2 Telemetry & Link-Resilience Hub

[![CI](https://github.com/svirchenko/uav-c2-resilience-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/svirchenko/uav-c2-resilience-hub/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://docs.astral.sh/ruff/)
[![Typecheck: mypy strict](https://img.shields.io/badge/mypy-strict-blue.svg)](https://mypy-lang.org/)

A production-style **UAV Command & Control (C2)** backend and Ground Control Station demonstrating how distributed software systems remain deterministic, safe, and observable under **Electronic Warfare (EW)** radio degradation, burst packet loss, and full link blackouts.

Built with **Python 3.12**, **FastAPI**, **ArduPilot SITL / MAVLink 2**, **QGroundControl**, **WebSockets**, **SQLite WAL**, **Prometheus**, **Grafana**, and a **Leaflet tactical map UI** — runnable locally with zero hardware and zero paid Docker Desktop license (works natively with free Docker Engine in WSL2/Linux).

---

## Live Demo Showcase

| Leaflet Tactical Map UI (`http://localhost:8000`) | Parallel QGroundControl v4.4 (`TCP 127.0.0.1:5762`) |
| :---: | :---: |
| ![Leaflet Tactical Map UI](docs/screenshots/ui-tactical-map.jpg) | ![QGroundControl Synced Flight](docs/screenshots/qgc-synced-flight.jpg) |

*Real ArduPilot Copter SITL flying a 4-waypoint `AUTO` mission synchronized simultaneously across the WebSocket Tactical Map UI (`150` replayed frames after EW blackout) and QGroundControl v4.4 Stable.*

---

## Core Engineering Highlights

- **Deterministic Link-Resilience FSM (`LinkStateMachine`):** Clock-injected 6-state FSM (`DISCONNECTED → CONNECTED → DEGRADED → LINK_LOST → FAILSAFE_RTL → RECOVERED → CONNECTED`) with recovery hysteresis (anti-flapping), post-recovery degradation checks, time-growing **CEP uncertainty circle**, and **home-vector dead-reckoning** during `FAILSAFE_RTL`.
- **Programmable EW Channel Simulator (`EwFaultInjector`):** Deterministic seeded Bernoulli loss, **2-state Gilbert-Elliott Markov burst-loss** (`GOOD ↔ BAD`), non-blocking async latency/jitter (zero Head-of-Line blocking), and timed full radio blackouts.
- **Bounded Edge Buffering & Session-Scoped Idempotent Replay (`TelemetryRingBuffer`):** Fixed-ceiling ring buffer prevents edge OOM while buffering dropped frames during partial loss (`DEGRADED`) and blackouts; on recovery, buffered frames reconcile idempotently via SQLite WAL composite PK `(uav_id, session_id, seq_id)` (`INSERT OR IGNORE`).
- **Tactical Safety Envelope & Contested-Env Security:** Pre-upload geofence radius, altitude, and speed validation (`SafetyEnvelope`), command gating in `DISCONNECTED`/`LINK_LOST`/`FAILSAFE_RTL`, optional **API Key RBAC** (`observer` / `operator` / `ew_sim` / `admin`), and optional **MAVLink v2 message signing**.
- **Hexagonal MAVLink 2 / SITL & QGroundControl Proxy (`UavLinkProtocol`):**
  - **`MavlinkAdapter`**: Real MAVLink 2 TCP/UDP integration with serialized writes, `COMMAND_ACK` & `MISSION_ACK` validation, `TIMESYNC` RTT probing, `RADIO_STATUS` RSSI/noise metrics, and reconnect supervision.
  - **`QgcMavlinkProxy` (`:5762`)**: Async MAVLink 2 bridge enabling parallel **QGroundControl v4.4 Stable** flight control while preventing ArduCopter 4.0.3 FTP thread crashes, filtering `sysid=255` heartbeat echoes, and gating QGC heartbeats during active EW blackouts.
  - **`MockUavAdapter`**: Zero-dependency 10Hz kinematics simulator for instant local runs (`make run-local`) and CI.
- **Observability & Governance:** Built-in **Prometheus** (`:9090`, 1s scrape) + auto-provisioned **Grafana** dashboard (`:3000`, 8 live panels), `/api/v1/health` & `/api/v1/readyz` probes, persistent link-incident audit log, C4 diagrams & ADRs (`docs/`), and strict `mypy --strict` + `ruff` + `pytest` (≥80% coverage) CI.

---

## High-Level Architecture

```mermaid
flowchart LR
    SITL["ArduPilot Copter SITL\n(or MockUavAdapter)"] <-->|"MAVLink 2 TCP 5760"| EW["EW Fault Injector\n(Markov Burst / Latency / Blackout)"]
    EW <-->|"Impaired Link"| GW["Gateway & RingBuffer\n(Edge Store-and-Forward)"]
    GW <-->|"Telemetry & Commands"| COORD["C2Coordinator\n(FastAPI + SafetyEnvelope + RBAC)"]
    COORD <--> FSM["LinkStateMachine\n(Hysteresis + CEP Dead-Reckoning)"]
    COORD --> DB["SQLite WAL\n(Session-Scoped Telemetry + Incidents)"]
    COORD --> PROM["Prometheus\n(:9090 /metrics)"]
    PROM --> GRAF["Grafana Dashboard\n(:3000 Live Telemetry & EW)"]
    COORD -->|"10Hz WebSocket"| UI["Leaflet Tactical Map UI\n(HUD + CEP + EW Controls)"]
    COORD <-->|"MAVLink 2 Proxy :5762"| QGC["QGroundControl v4.4\n(Optional Desktop GCS)"]
```

For **C4 System Context & Container diagrams**, **FSM state diagrams**, **EW jamming sequence diagrams**, **database ER schema**, and **v1-to-production gap analysis**, see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Quickstart — Full Stack (ArduPilot Copter SITL + C2 + Prometheus + Grafana)

Runs the real containerized **ArduPilot Copter SITL** (`MAVLink 2 TCP 5760`), **C2 Core + Tactical Map UI** (`:8000`) + **QGC Proxy** (`:5762`), **Prometheus** (`:9090`), and a pre-provisioned **Grafana** observability dashboard (`:3000`).

> **No paid Docker Desktop required on Windows:** Runs cleanly with free, open-source **Docker Engine (`docker.io`) + Docker Compose v2 (`docker-compose-v2`)** inside WSL2 Ubuntu. See [`docs/LOCAL_DEV_AND_DEMO.md`](docs/LOCAL_DEV_AND_DEMO.md) for the one-time WSL2 setup.

```bash
git clone https://github.com/svirchenko/uav-c2-resilience-hub.git
cd uav-c2-resilience-hub
cp .env.example .env

# Start full 4-container stack (Linux / macOS / WSL2 Ubuntu):
docker compose up --build -d
```

*(Prefer a zero-Docker instant check? Run `pip install -e ".[dev]" && make run-local` to boot in <3s with `MockUavAdapter`.)*

---

## Interactive Verification (60-Second Local Demo)

Once all 4 containers are running (`sitl`, `c2-core`, `prometheus`, `grafana`):

1. **Operator Map UI:** Open [`http://localhost:8000`](http://localhost:8000)
   - Verify the quadcopter icon is centered at home with badge **`CONNECTED`** (`adapter: ardupilot_mavlink`).
   - Click **`Arm & Takeoff (30m)`** (icon turns green as it climbs to 30m in `GUIDED` mode).
   - Click 3 points on the map to drop waypoints, then click **`Start Mission`** (validates geofence envelope, completes ArduPilot `MISSION_REQUEST` handshake, switches to `AUTO`).
   - Click **`15s EW Blackout`**:
     - Watch the link badge transition **`CONNECTED → LINK_LOST`** (3.5s, orange dashed dead-reckoning line + growing CEP circle appear) → **`FAILSAFE_RTL`** (10s, home-vector projection activates).
     - At 15s, the link restores → **`RECOVERED → CONNECTED`** with automatic idempotent replay of all buffered telemetry frames while the UAV returns home in **`RTL`** mode.
2. **Grafana Live Observability Dashboard:** Open [`http://localhost:3000`](http://localhost:3000) *(no login required — auto-loads the 8-panel **UAV C2 Telemetry & Link-Resilience** dashboard)*
3. **Prometheus UI & Raw Metrics:** [`http://localhost:9090`](http://localhost:9090) and [`http://localhost:8000/metrics`](http://localhost:8000/metrics)
4. **Interactive Swagger Docs:** [`http://localhost:8000/docs`](http://localhost:8000/docs)
5. **QGroundControl v4.4 Stable (Optional Desktop GCS):** Connect via **Comm Links → Add → TCP `127.0.0.1:5762`** (bridged via `c2-core`'s MAVLink 2 proxy) to fly and monitor the same live SITL copter & waypoints in parallel with the C2 UI.
6. **Automated E2E Demo Script** (optional, run in a second terminal):
   ```bash
   python3 scripts/run_demo_scenario.py --base-url http://localhost:8000
   ```

---

## Running Tests & Quality Checks

```bash
pytest -v --cov=uav_c2       # Unit (FSM, RingBuffer, FaultInjector, Safety, MAVLink, QGC Proxy, Repo) + Integration
ruff check src tests scripts # Lint & import checks
mypy src                     # Strict static type checking
```

---

## Documentation & ADRs

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — C4 diagrams, FSM, sequence, class, ER diagrams, QGC proxy & production gap analysis
- [`docs/ADR-001-link-resilience-fsm.md`](docs/ADR-001-link-resilience-fsm.md) — Deterministic FSM with hysteresis & dead-reckoning
- [`docs/ADR-002-telemetry-buffering.md`](docs/ADR-002-telemetry-buffering.md) — Bounded edge ring buffer & session-scoped idempotent replay
- [`docs/ADR-003-protocol-boundaries.md`](docs/ADR-003-protocol-boundaries.md) — Hexagonal adapter boundary between MAVLink 2 and C2 Core
- [`docs/LOCAL_DEV_AND_DEMO.md`](docs/LOCAL_DEV_AND_DEMO.md) — Free WSL2 Docker Engine setup, QGroundControl guide, and troubleshooting
- [`AGENTS.md`](AGENTS.md) — Vendor-agnostic AI coding harness rules and verification workflow

---

## Post-v2 Roadmap (Planned Follow-Ups)

- **Process-Separated Edge Companion Agent (`edge-agent`):** Standalone durable SQLite store-and-forward daemon bridging SITL and C2 Core over gRPC/Protobuf + mTLS across container network partitions (`tc netem`).
- **Multi-UAV Fleet Coordination:** Concurrent SITL instances keyed by `sysid` with per-UAV tracks and inter-vehicle geofence deconfliction alerts.
- **CV Edge Worker (`RTSP + YOLO11n + ByteTrack`):** Containerized object-detection/tracking pipeline streaming bounding boxes and FPS/latency telemetry into the C2 HUD.

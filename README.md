# UAV C2 Telemetry & Link-Resilience Hub

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://docs.astral.sh/ruff/)
[![Typecheck: mypy strict](https://img.shields.io/badge/mypy-strict-blue.svg)](https://mypy-lang.org/)

A production-style **UAV Command & Control (C2)** backend and Ground Control Station demonstrating how distributed software systems remain predictable and observable under **Electronic Warfare (EW)** radio degradation, packet loss, and full link blackouts.

Built with **Python 3.12**, **FastAPI**, **ArduPilot SITL / MAVLink**, **WebSockets**, **SQLite WAL**, **Prometheus**, **Grafana**, and a **Leaflet tactical map UI** — runnable locally with zero hardware and zero paid Docker Desktop license (works natively with free Docker Engine in WSL2/Linux).

---

## Core Engineering Highlights

- **Deterministic Link-Resilience FSM (`LinkStateMachine`):** Clock-injected finite state machine (`DISCONNECTED → CONNECTED → DEGRADED → LINK_LOST → FAILSAFE_RTL → RECOVERED → CONNECTED`) with hysteresis recovery to prevent alert flapping and dead-reckoning trajectory projection during blackouts.
- **Programmable EW Fault Injector (`EwFaultInjector`):** Simulates RF packet loss %, latency/jitter, and timed full radio blackouts without modifying flight logic.
- **Edge Store-and-Forward & Idempotent Replay (`TelemetryRingBuffer`):** Bounded ring buffer prevents edge OOM while buffering unacknowledged frames during blackouts; on reconnect, buffered frames replay idempotently using composite key `(uav_id, seq_id)`.
- **Dual Hexagonal Adapters (`UavLinkProtocol`):**
  - **`MockUavAdapter`** (default): zero-dependency 10Hz UAV kinematics simulator mirroring ArduPilot's `FS_GCS_ENABLE=1` autonomous RTL failsafe — boots in **<3 seconds** on any OS/ARM/x86 laptop.
  - **`MavlinkAdapter`**: real UDP MAVLink integration against containerized **ArduPilot Copter SITL** (`docker-compose.yml`).
- **Observability & Governance:** Built-in **Prometheus** (`:9090`, 1s scrape) + auto-provisioned **Grafana** dashboard (`:3000`, zero login) visualizing link-state transitions, heartbeat age, telemetry latency percentiles (p50/p95/p99), packet drop/replay rates, and edge buffer depth; persistent link-incident audit log, Architecture Decision Records (`docs/ADR-*.md`), strict `mypy` + `ruff` + `pytest` CI, and `AGENTS.md` AI coding harness rules.

---

## High-Level Architecture

```mermaid
flowchart LR
    SITL["ArduPilot Copter SITL\n(or MockUavAdapter)"] <-->|"MAVLink UDP 14550"| EW["EW Fault Injector\n(Loss / Latency / Blackout)"]
    EW <-->|"Impaired Link"| GW["Gateway & RingBuffer\n(Edge Store-and-Forward)"]
    GW <-->|"Telemetry & Commands"| COORD["C2Coordinator\n(FastAPI + AsyncIO)"]
    COORD <--> FSM["LinkStateMachine\n(Hysteresis + Dead-Reckoning)"]
    COORD --> DB["SQLite WAL\n(Idempotent Telemetry + Incidents)"]
    COORD --> PROM["Prometheus\n(:9090 /metrics)"]
    PROM --> GRAF["Grafana Dashboard\n(:3000 Live Telemetry & EW)"]
    COORD -->|"10Hz WebSocket"| UI["Leaflet Tactical Map UI\n(HUD + EW Controls)"]
    COORD <-->|"MAVLink2 Proxy :5762"| QGC["QGroundControl v4.4\n(Optional Desktop GCS)"]
```

For detailed **FSM state diagrams**, **EW jamming sequence diagrams**, **Python class diagrams**, and **database ER schema**, see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Quickstart — Full Stack (ArduPilot Copter SITL + C2 + Prometheus + Grafana)

Runs the real containerized **ArduPilot Copter SITL** (`MAVLink TCP 5760`), **C2 Core + Tactical Map UI** (`:8000`), **Prometheus** (`:9090`), and a pre-provisioned **Grafana** observability dashboard (`:3000`).

> **No paid Docker Desktop required on Windows:** You can run this stack using free, open-source **Docker Engine (`docker.io`) + Docker Compose v2 (`docker-compose-v2`)** inside WSL2 Ubuntu. See [`docs/LOCAL_DEV_AND_DEMO.md`](docs/LOCAL_DEV_AND_DEMO.md) for the one-time WSL2 setup.

```bash
git clone https://github.com/svirchenko/uav-c2-resilience-hub.git
cd uav-c2-resilience-hub
cp .env.example .env

# Linux / macOS / WSL2 Ubuntu:
docker compose up --build -d

# Windows PowerShell (driving free Docker Engine in WSL2 Ubuntu):
wsl -d Ubuntu -u root -- docker compose --project-directory /mnt/c/WORK/AI/miltech up --build -d
```

---

## Interactive Verification (60-Second Local Demo)

Once all 4 containers are running (`sitl`, `c2-core`, `prometheus`, `grafana`):

1. **Operator Map UI:** Open [`http://localhost:8000`](http://localhost:8000)
   - Verify the quadcopter icon is centered at home with badge **`CONNECTED`** (`adapter: ardupilot_mavlink`).
   - Click **`Arm & Takeoff (30m)`** (icon turns green as it climbs to 30m in `GUIDED` mode).
   - Click 3 points on the map to drop waypoints, then click **`Start Mission`** (switches to `AUTO` and flies the route).
   - Click **`15s EW Blackout`**:
     - Watch the link badge transition **`CONNECTED → LINK_LOST`** (3.5s, orange dashed dead-reckoning projection appears) → **`FAILSAFE_RTL`** (10s).
     - At 15s, the link restores → **`RECOVERED → CONNECTED`** with automatic replay of all buffered telemetry frames while the UAV returns home in **`RTL`** mode.
2. **Grafana Live Observability Dashboard:** Open [`http://localhost:3000`](http://localhost:3000) *(no login required — auto-loads the 8-panel **UAV C2 Telemetry & Link-Resilience** dashboard)*
   - Watch **Link State**, **Heartbeat Age**, **Edge Buffer Depth**, **Received vs Dropped vs Replayed Rate**, **Latency (p50/p95/p99)**, and **Link Incidents** react in real time during the EW blackout.
3. **Prometheus UI & Raw Metrics:** [`http://localhost:9090`](http://localhost:9090) (PromQL explorer) and [`http://localhost:8000/metrics`](http://localhost:8000/metrics)
4. **Interactive Swagger Docs:** [`http://localhost:8000/docs`](http://localhost:8000/docs)
5. **QGroundControl v4.4 Stable (Optional Desktop GCS):** Connect via **Comm Links → Add → TCP `127.0.0.1:5762`** (bridged via `c2-core`'s MAVLink proxy) to fly and monitor the same live SITL copter & waypoints in parallel with the C2 UI.
6. **Automated E2E Demo Script** (optional, run in a second terminal):
   ```bash
   python3 scripts/run_demo_scenario.py --base-url http://localhost:8000
   ```

---

## Running Tests & Quality Checks

```bash
pytest -v --cov=uav_c2       # Unit (FSM, RingBuffer, FaultInjector) + Integration tests
ruff check src tests scripts # Lint & import checks
mypy src                     # Strict static type checking
```

---

## Documentation & ADRs

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — System architecture, FSM, sequence, class, and ER diagrams
- [`docs/ADR-001-link-resilience-fsm.md`](docs/ADR-001-link-resilience-fsm.md) — Deterministic FSM with hysteresis & dead-reckoning
- [`docs/ADR-002-telemetry-buffering.md`](docs/ADR-002-telemetry-buffering.md) — Bounded edge ring buffer & idempotent sequence replay
- [`docs/ADR-003-protocol-boundaries.md`](docs/ADR-003-protocol-boundaries.md) — Hexagonal adapter boundary between MAVLink UDP and C2 Core
- [`docs/LOCAL_DEV_AND_DEMO.md`](docs/LOCAL_DEV_AND_DEMO.md) — Detailed local setup, Windows/macOS tips, and troubleshooting
- [`AGENTS.md`](AGENTS.md) — Vendor-agnostic AI coding harness rules and verification workflow

---

## Post-v1 Roadmap (Planned Follow-Ups)

- **CV Edge Worker (`RTSP + YOLO11n + ByteTrack`):** Containerized object-detection/tracking pipeline streaming bounding boxes and FPS/latency telemetry into the C2 HUD.
- **Multi-UAV Fleet Coordination:** Concurrent SITL instances with per-UAV tracks and geofence deconfliction alerts.
- **gRPC / Protobuf + mTLS Edge Transport:** Hardened bi-directional gRPC stream between edge companion computers and C2 Core.

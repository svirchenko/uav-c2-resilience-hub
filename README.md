# UAV C2 Telemetry & Link-Resilience Hub

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://docs.astral.sh/ruff/)
[![Typecheck: mypy strict](https://img.shields.io/badge/mypy-strict-blue.svg)](https://mypy-lang.org/)

A production-style **UAV Command & Control (C2)** backend and Ground Control Station demonstrating how distributed software systems remain predictable and observable under **Electronic Warfare (EW)** radio degradation, packet loss, and full link blackouts.

Built with **Python 3.12**, **FastAPI**, **ArduPilot SITL / MAVLink**, **WebSockets**, **SQLite WAL**, **Prometheus**, and a **Leaflet tactical map UI** — runnable locally in seconds with zero hardware.

---

## Core Engineering Highlights

- **Deterministic Link-Resilience FSM (`LinkStateMachine`):** Clock-injected finite state machine (`DISCONNECTED → CONNECTED → DEGRADED → LINK_LOST → FAILSAFE_RTL → RECOVERED → CONNECTED`) with hysteresis recovery to prevent alert flapping and dead-reckoning trajectory projection during blackouts.
- **Programmable EW Fault Injector (`EwFaultInjector`):** Simulates RF packet loss %, latency/jitter, and timed full radio blackouts without modifying flight logic.
- **Edge Store-and-Forward & Idempotent Replay (`TelemetryRingBuffer`):** Bounded ring buffer prevents edge OOM while buffering unacknowledged frames during blackouts; on reconnect, buffered frames replay idempotently using composite key `(uav_id, seq_id)`.
- **Dual Hexagonal Adapters (`UavLinkProtocol`):**
  - **`MockUavAdapter`** (default): zero-dependency 10Hz UAV kinematics simulator mirroring ArduPilot's `FS_GCS_ENABLE=1` autonomous RTL failsafe — boots in **<3 seconds** on any OS/ARM/x86 laptop.
  - **`MavlinkAdapter`**: real UDP MAVLink integration against containerized **ArduPilot Copter SITL** (`docker-compose.yml`).
- **Observability & Governance:** Prometheus `/metrics`, persistent link-incident audit log, Architecture Decision Records (`docs/ADR-*.md`), strict `mypy` + `ruff` + `pytest` CI, and `CLAUDE.md` AI coding harness rules.

---

## High-Level Architecture

```mermaid
flowchart LR
    SITL["ArduPilot Copter SITL\n(or MockUavAdapter)"] <-->|"MAVLink UDP 14550"| EW["EW Fault Injector\n(Loss / Latency / Blackout)"]
    EW <-->|"Impaired Link"| GW["Gateway & RingBuffer\n(Edge Store-and-Forward)"]
    GW <-->|"Telemetry & Commands"| COORD["C2Coordinator\n(FastAPI + AsyncIO)"]
    COORD <--> FSM["LinkStateMachine\n(Hysteresis + Dead-Reckoning)"]
    COORD --> DB["SQLite WAL\n(Idempotent Telemetry + Incidents)"]
    COORD --> PROM["Prometheus\n(/metrics)"]
    COORD -->|"10Hz WebSocket"| UI["Leaflet Tactical Map UI\n(HUD + EW Controls)"]
```

For detailed **FSM state diagrams**, **EW jamming sequence diagrams**, **Python class diagrams**, and **database ER schema**, see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Quickstart (Run Locally in Under 30 Seconds)

### Option A — Instant Run (Python 3.12, Mock UAV Simulator, No Docker Needed)
```bash
git clone https://github.com/svirchenko/uav-c2-resilience-hub.git
cd uav-c2-resilience-hub
cp .env.example .env

python3 -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -e ".[dev]"
UAV_ADAPTER=mock uvicorn uav_c2.core.app:app --reload --port 8000
```

### Option B — Docker Compose (Lightweight Mock Mode, <10s Build)
```bash
docker compose -f docker-compose.mock.yml up --build
```

### Option C — Full Stack with Real ArduPilot Copter SITL (MAVLink UDP)
```bash
docker compose up --build
```

---

## Interactive Verification (60-Second Local Demo)

Once running on `http://localhost:8000`:

1. **Operator Map UI:** Open [`http://localhost:8000`](http://localhost:8000)
   - Click **`Arm & Takeoff (30m)`**.
   - Click 3 points on the map to drop waypoints, then click **`Start Mission`**.
   - Click **`15s EW Blackout`**:
     - Watch the link badge transition **`CONNECTED → LINK_LOST`** (3.5s, orange dashed dead-reckoning projection appears) → **`FAILSAFE_RTL`** (10s).
     - At 15s, the link restores → **`RECOVERED → CONNECTED`** with automatic replay of all buffered telemetry frames while the UAV returns home in **`RTL`** mode.
2. **Automated E2E Demo Script** (run in a second terminal):
   ```bash
   python3 scripts/run_demo_scenario.py --base-url http://localhost:8000
   ```
3. **Interactive Swagger Docs:** [`http://localhost:8000/docs`](http://localhost:8000/docs)
4. **Prometheus Metrics:** [`http://localhost:8000/metrics`](http://localhost:8000/metrics)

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
- [`CLAUDE.md`](CLAUDE.md) — AI coding harness rules and verification workflow

---

## Post-v1 Roadmap (Planned Follow-Ups)

- **CV Edge Worker (`RTSP + YOLO11n + ByteTrack`):** Containerized object-detection/tracking pipeline streaming bounding boxes and FPS/latency telemetry into the C2 HUD.
- **Multi-UAV Fleet Coordination:** Concurrent SITL instances with per-UAV tracks and geofence deconfliction alerts.
- **gRPC / Protobuf + mTLS Edge Transport:** Hardened bi-directional gRPC stream between edge companion computers and C2 Core.

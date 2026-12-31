# UAV C2 Telemetry & Link-Resilience Hub

[![CI](https://github.com/svirchenko/uav-c2-resilience-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/svirchenko/uav-c2-resilience-hub/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![C++20](https://img.shields.io/badge/C%2B%2B-20-00599C.svg)](edge-agent/CMakeLists.txt)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://docs.astral.sh/ruff/)
[![Typecheck: mypy strict](https://img.shields.io/badge/mypy-strict-blue.svg)](https://mypy-lang.org/)

A production-style **UAV Command & Control (C2)** backend and Ground Control Station demonstrating how distributed software systems remain deterministic, safe, and observable under **Electronic Warfare (EW)** radio degradation, burst packet loss, and full link blackouts.

Built with **Modern C++20**, **Python 3.12**, **FastAPI**, **gRPC/Protobuf + mTLS**, **ArduPilot SITL / MAVLink 2**, **QGroundControl**, **WebSockets**, **SQLite WAL**, **Prometheus**, **Grafana**, and a **Leaflet tactical map UI** — runnable locally with zero hardware and zero paid Docker Desktop license (works natively with free Docker Engine in WSL2/Linux).

---

## Live Demo Showcase

| Leaflet Tactical Map UI (`http://localhost:8000`) | Parallel QGroundControl v4.4 (`TCP 127.0.0.1:5762`) |
| :---: | :---: |
| ![Leaflet Tactical Map UI](docs/screenshots/ui-tactical-map.jpg) | ![QGroundControl Synced Flight](docs/screenshots/qgc-synced-flight.jpg) |

*Real ArduPilot Copter SITL flying a 4-waypoint `AUTO` mission synchronized simultaneously across the WebSocket Tactical Map UI (`150` replayed frames after EW blackout) and QGroundControl v4.4 Stable.*

<details>
<summary><strong>View Dual-Node SQLite WAL Proof — Onboard C++20 Edge Outbox &amp; Ground C2 Persistence</strong></summary>

<br/>

| Onboard C++20 `edge-agent` SQLite WAL (`pending_frames`, captured mid-outage) | Ground `c2-core` SQLite WAL (`link_incidents` — full blackout &amp; replay audit) |
| :---: | :---: |
| ![Onboard Edge SQLite WAL pending_frames](docs/screenshots/sqlite-edge-pending.png) | ![Ground C2 SQLite WAL link_incidents](docs/screenshots/sqlite-ground-incidents.png) |

*Left: 59 serialized 107-byte Protobuf frames queued durably on disk (`PK: session_id, seq_id`) while uplink was disconnected — drained to `0` after `AckTelemetryUpTo`. Right: persistent `link_incidents` audit log (`CONNECTED → DEGRADED → LINK_LOST → FAILSAFE_RTL → RECOVERED → CONNECTED`).*

![Ground C2 SQLite WAL telemetry_log](docs/screenshots/sqlite-ground-telemetry.png)

*Ground `telemetry_log` (32,509 rows) enforcing idempotent replay via composite primary key `(uav_id, session_id, seq_id)` (`INSERT OR IGNORE`).*

</details>

---

## Core Engineering Highlights

- **Deterministic Link-Resilience FSM (`LinkStateMachine`):** Clock-injected 6-state FSM (`DISCONNECTED → CONNECTED → DEGRADED → LINK_LOST → FAILSAFE_RTL → RECOVERED → CONNECTED`) with recovery hysteresis (anti-flapping), post-recovery degradation checks, time-growing **CEP uncertainty circle**, and **home-vector dead-reckoning** during `FAILSAFE_RTL`.
- **Programmable EW Channel Simulator (`EwFaultInjector`):** Deterministic seeded Bernoulli loss, **2-state Gilbert-Elliott Markov burst-loss** (`GOOD ↔ BAD`), non-blocking async latency/jitter (zero Head-of-Line blocking), and timed full radio blackouts.
- **Bounded Edge Buffering & Session-Scoped Idempotent Replay (`TelemetryRingBuffer`):** Fixed-ceiling ring buffer prevents edge OOM while buffering dropped frames during partial loss (`DEGRADED`) and blackouts; on recovery, buffered frames reconcile idempotently via SQLite WAL composite PK `(uav_id, session_id, seq_id)` (`INSERT OR IGNORE`).
- **Tactical Safety Envelope & Contested-Env Security:** Pre-upload geofence radius, altitude, and speed validation (`SafetyEnvelope`), command gating in `DISCONNECTED`/`LINK_LOST`/`FAILSAFE_RTL`, optional **API Key RBAC** (`observer` / `operator` / `ew_sim` / `admin`), and optional **MAVLink v2 message signing**.
- **Process-Separated C++20 Edge Companion Agent (`edge-agent/`):** Standalone compiled C++20 daemon simulating an onboard companion computer (Raspberry Pi / NVIDIA Jetson) on an isolated `airframe_net`:
  - **Crash-Safe Onboard SQLite WAL (`SqliteWalStore`):** Persists telemetry to disk (`pending_frames(session_id, seq_id, payload)`) under bounded `StorePolicy` (max frames / max bytes, oldest-first eviction) so flight logs survive both real RF blackouts and companion power cycles.
  - **Outbound gRPC/Protobuf + mTLS (`GrpcUplinkClient` ↔ `GrpcEdgeAdapter`):** Dials outbound over `rf_link_net` (NAT/Starlink/LTE-safe) with a `2.5s` `GcsHeartbeat` watchdog that stops forwarding GCS heartbeats to ArduPilot on blackout (triggering authentic onboard `FAILSAFE_RTL`) and deletes buffered SQLite rows **only** after ground-side `AckTelemetryUpTo`. *(Single encrypted stream avoids raw-UDP/DTLS dual-channel complexity; QUIC RFC 9221 datagrams + reliable streams tradeoff documented in [`ADR-004`](docs/ADR-004-cpp20-edge-companion-agent.md).)*
  - **Signed OTA Config & Observability:** Zero-dependency FIPS 180-4 / RFC 2104 HMAC-SHA256 `SignedConfigVerifier` with monotonic anti-rollback + atomic rollback on apply failure, embedded HTTP `:9101` `/healthz` + `/metrics`, and kernel-level EW drills (`scripts/netem_ew.sh` using Linux `tc netem` with automatic WSL2 `iptables` fallback).
- **Hexagonal MAVLink 2 / SITL & QGroundControl Proxy (`UavLinkProtocol`):**
  - **`GrpcEdgeAdapter`**: Outbound mTLS gRPC server adapter (`UAV_ADAPTER=grpc_edge`) bridging the C++20 `edge-agent` into `C2Coordinator` with durable post-commit `AckTelemetryUpTo`.
  - **`MavlinkAdapter`**: Direct MAVLink 2 TCP/UDP integration with serialized writes, `COMMAND_ACK` & `MISSION_ACK` validation, `TIMESYNC` RTT probing, `RADIO_STATUS` RSSI/noise metrics, and reconnect supervision.
  - **`QgcMavlinkProxy` (`:5762`)**: Async MAVLink 2 bridge enabling parallel **QGroundControl v4.4 Stable** flight control while preventing ArduCopter 4.0.3 FTP thread crashes, filtering `sysid=255` heartbeat echoes, and gating QGC heartbeats during active EW blackouts.
  - **`MockUavAdapter`**: Zero-dependency 10Hz kinematics simulator for instant local runs (`make run-local`) and CI.
- **Observability & Governance:** Built-in **Prometheus** (`:9090`, 1s scrape of both `c2-core:8000` and `edge-agent:9101`) + auto-provisioned **Grafana** dashboard (`:3000`, 10 live panels including Edge SQLite Buffer Depth & Edge Agent RSS/Reconnects), `/api/v1/health` & `/api/v1/readyz` probes, persistent link-incident audit log, C4 diagrams & ADRs (`docs/`), strict `mypy --strict` + `ruff` + `pytest` (≥80% coverage), and C++20 `-Wall -Wextra -Werror -Wpedantic` + `clang-format` + `clang-tidy` + GoogleTest under `ASan + UBSan`.

---

## High-Level Architecture (C4)

### System Context (C4 Level 1)

![C4 Level 1 — System Context Diagram](docs/diagrams/c4-system-context.png)

<details>
<summary><strong>View C4 Level 2 — Container Diagram (Onboard C++20 Edge Agent, SQLite WAL DBs, isolated networks &amp; mTLS)</strong></summary>

<br/>

![C4 Level 2 — Container Diagram](docs/diagrams/c4-container.png)

</details>

For Mermaid architecture-as-code sources, **FSM state diagrams**, **EW jamming sequence diagrams**, **Python class architecture**, **SQLite ER schema**, and **v2-to-production gap analysis**, see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Quickstart — Full Stack (ArduPilot Copter SITL + C2 + Prometheus + Grafana)

Runs the real containerized **ArduPilot Copter SITL** (`MAVLink 2 TCP 5760`), **C2 Core + Tactical Map UI** (`:8000`) + **QGC Proxy** (`:5762`), **Prometheus** (`:9090`), and a pre-provisioned **Grafana** observability dashboard (`:3000`).

> **No paid Docker Desktop required on Windows:** Runs cleanly with free, open-source **Docker Engine (`docker.io`) + Docker Compose v2 (`docker-compose-v2`)** inside WSL2 Ubuntu. See [`docs/LOCAL_DEV_AND_DEMO.md`](docs/LOCAL_DEV_AND_DEMO.md) for the one-time WSL2 setup.

```bash
git clone https://github.com/svirchenko/uav-c2-resilience-hub.git
cd uav-c2-resilience-hub
cp .env.example .env

# Start direct 4-container stack (Linux / macOS / WSL2 Ubuntu):
docker compose up --build -d

# OR start v3 Distributed Edge-to-GCS stack (isolated airframe_net + rf_link_net + C++20 edge-agent + mTLS):
bash scripts/gen_dev_certs.sh certs
docker compose -f docker-compose.yml -f docker-compose.edge.yml up --build -d

# Inject real kernel-level 15s RF blackout between edge-agent and c2-core:
bash scripts/netem_ew.sh blackout 15
```

*(Prefer a zero-Docker instant check? Run `pip install -e ".[dev]" && make run-local` to boot in <3s with `MockUavAdapter`.)*

---

## Performance Benchmark: C++20 `edge-agent` vs Python `MavlinkAdapter`

Measured on the exact same machine (`WSL2 Ubuntu 24.04`, `g++ 13.3.0 -O3` Release vs `Python 3.12.3 + pymavlink + aiosqlite`) over an identical **500-frame MAVLink 2 TCP + durable disk SQLite WAL** workload (`python3 scripts/bench_edge_vs_python.py --frames 500`):

| Metric | Python 3.12 (`MavlinkAdapter`) | C++20 (`edge-agent` Release) | Improvement |
| :--- | ---: | ---: | ---: |
| **Peak RSS Memory** | 56.05 MiB | **5.14 MiB** | **10.9× lower** |
| **CPU Time (500 frames)** | 3,016.4 ms | **116.0 ms** | **26.0× less CPU** |
| **CPU Utilization** | 133.8% | **71.6%** | **1.9× lower** |
| **p50 Persist Latency** | 0.793 ms | **0.174 ms** | **4.6× faster** |
| **p99 Persist Latency** | 3.378 ms | **1.746 ms** | **1.9× faster** |
| **Sustained Throughput** | 221.8 fps | **3,077.8 fps** | **13.9× higher** |

---

## Interactive Verification (60-Second Local Demo)

Once the stack is running (`sitl`, `c2-core`, `prometheus`, `grafana`, plus `edge-agent` in v3 Edge Companion mode):

1. **Operator Map UI:** Open [`http://localhost:8000`](http://localhost:8000)
   - Verify the quadcopter icon is centered at home with badge **`CONNECTED`** (`adapter: grpc_edge` in Edge Companion mode, or `ardupilot_mavlink` in direct mode).
   - Click **`Arm & Takeoff (30m)`** (icon turns green as it climbs to 30m in `GUIDED` mode).
   - Click 3 points on the map to drop waypoints, then click **`Start Mission`** (validates geofence envelope, completes ArduPilot `MISSION_REQUEST` handshake, switches to `AUTO`).
   - **Trigger a 15s Blackout:**
     - In **v3 Edge Companion mode**, inject a real kernel-level blackout on `rf_link_net`: `bash scripts/netem_ew.sh blackout 15` (onboard `edge-agent` stops forwarding GCS heartbeats to SITL after 2.5s, writes telemetry durably into its local disk **SQLite WAL**, ArduPilot triggers authentic onboard `FAILSAFE_RTL` at 10s, and upon recovery at 15s all buffered frames drain idempotently via `AckTelemetryUpTo`).
     - In **direct / mock mode**, click **`15s EW Blackout`** in the UI to drive the same **`CONNECTED → LINK_LOST`** (3.5s, orange dashed dead-reckoning + growing CEP circle) → **`FAILSAFE_RTL`** (10s, home-vector projection) → **`RECOVERED → CONNECTED`** cycle.
2. **Grafana Live Observability Dashboard:** Open [`http://localhost:3000`](http://localhost:3000) *(no login required — auto-loads the 10-panel **UAV C2 Telemetry & Link-Resilience** dashboard including **Edge SQLite Buffer Depth** and **Edge Agent RSS & Reconnects**)*
3. **Edge Companion Agent Metrics & Health (v3 Edge Mode):** [`http://localhost:9101/metrics`](http://localhost:9101/metrics) and [`http://localhost:9101/healthz`](http://localhost:9101/healthz)
4. **Prometheus UI & Raw Ground Metrics:** [`http://localhost:9090`](http://localhost:9090) and [`http://localhost:8000/metrics`](http://localhost:8000/metrics)
5. **Interactive Swagger Docs:** [`http://localhost:8000/docs`](http://localhost:8000/docs)
6. **QGroundControl v4.4 Stable (Optional Desktop GCS in direct `mavlink` mode):** Connect via **Comm Links → Add → TCP `127.0.0.1:5762`** (bridged via `c2-core`'s MAVLink 2 proxy) to fly and monitor the same live SITL copter & waypoints in parallel with the C2 UI.
7. **Automated E2E Demo Script** (optional, run in a second terminal):
   ```bash
   python3 scripts/run_demo_scenario.py --base-url http://localhost:8000
   ```

---

## Running Tests & Quality Checks

```bash
# Python C2 Core & GrpcEdgeAdapter (mTLS + Replay + FSM + MAVLink + QGC Proxy)
pytest -v --cov=uav_c2
ruff check src tests scripts
mypy src

# Modern C++20 Edge Companion Agent (GoogleTest under ASan + UBSan)
cd edge-agent
cmake --preset sanitizers
cmake --build --preset sanitizers -j
ctest --preset sanitizers --output-on-failure
```

---

## Documentation & ADRs

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — v3 Distributed Edge-to-GCS C4 diagrams, FSM, real RF blackout sequence, C++20/Python class diagrams & dual SQLite WAL ER schemas
- [`docs/ADR-001-link-resilience-fsm.md`](docs/ADR-001-link-resilience-fsm.md) — Deterministic FSM with hysteresis & dead-reckoning
- [`docs/ADR-002-telemetry-buffering.md`](docs/ADR-002-telemetry-buffering.md) — Bounded edge ring buffer & session-scoped idempotent replay
- [`docs/ADR-003-protocol-boundaries.md`](docs/ADR-003-protocol-boundaries.md) — Hexagonal adapter boundary between MAVLink 2 and C2 Core
- [`docs/ADR-004-cpp20-edge-companion-agent.md`](docs/ADR-004-cpp20-edge-companion-agent.md) — Process-separated C++20 edge-agent, outbound gRPC/mTLS vs UDP/QUIC tradeoffs, SQLite WAL & `tc netem`
- [`docs/OBSERVABILITY_AND_METRICS.md`](docs/OBSERVABILITY_AND_METRICS.md) — Full Prometheus & Grafana metrics specification (`uav_*` & `edge_*`), panel-by-panel reading guide, PromQL queries & alert thresholds
- [`docs/LOCAL_DEV_AND_DEMO.md`](docs/LOCAL_DEV_AND_DEMO.md) — Free WSL2 Docker Engine setup, QGroundControl guide, and troubleshooting
- [`AGENTS.md`](AGENTS.md) — Vendor-agnostic AI coding harness rules (Python 3.12 + Modern C++20) and verification loops

---

## Roadmap

- ~~**Process-Separated Edge Companion Agent (`edge-agent`):**~~ **Shipped in v3** — Standalone C++20 SQLite WAL store-and-forward daemon bridging SITL and C2 Core over outbound gRPC/Protobuf + mTLS across isolated Docker networks with `tc netem` / `iptables` drills, signed HMAC-SHA256 OTA config, and Prometheus `:9101` metrics.
- **Multi-UAV Fleet Coordination:** Concurrent SITL / `edge-agent` instances keyed by `uav_id`/`sysid` with per-UAV tracks and inter-vehicle geofence deconfliction alerts.
- **CV Edge Worker (`RTSP + YOLO11n + ByteTrack`):** Containerized object-detection/tracking pipeline streaming bounding boxes and FPS/latency telemetry into the C2 HUD.

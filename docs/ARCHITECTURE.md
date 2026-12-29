# System Architecture — `uav-c2-resilience-hub`

## 1. Design Principles

1. **Pure, Clock-Injected Domain Layer (`src/uav_c2/domain/`):** Zero I/O, zero wall-clock reads inside the link state machine or ring buffer. Every threshold and timeout is tested deterministically in milliseconds.
2. **Hexagonal Ports & Adapters (`src/uav_c2/gateway/`):** `C2Coordinator` communicates solely via `UavLinkProtocol`, making `MockUavAdapter` and real ArduPilot `MavlinkAdapter` drop-in interchangeable.
3. **Graceful Degradation Under EW:** Rather than silently freezing the UI or crashing on link loss, C2 explicitly models `DEGRADED`, `LINK_LOST`, `FAILSAFE_RTL`, and `RECOVERED`, projects dead-reckoning coordinates, blocks unsafe command transmission during blackout, and reconciles buffered telemetry idempotently on reconnect.

---

## 2. C4 Architecture Diagrams

### 2.1 C4 Level 1 — System Context

Highlights the overall system boundary, human users (**UAV Operator**, **SRE / Engineer**), and external integrations (**ArduPilot Copter SITL / Autopilot**, **QGroundControl v4.4 Stable**, **Prometheus & Grafana**, **OpenStreetMap Tile CDN**).

![C4 Level 1 — System Context Diagram](diagrams/c4-system-context.png)

<details>
<summary>View Mermaid Source — C4 System Context (Architecture-as-Code: <code>docs/diagrams/c4-system-context.mmd</code>)</summary>

```mermaid
flowchart TB
    classDef person fill:#08427B,stroke:#052E56,color:#FFFFFF,rx:10,ry:10
    classDef system fill:#1168BD,stroke:#0B4884,color:#FFFFFF,rx:8,ry:8
    classDef external fill:#6B7280,stroke:#4B5563,color:#FFFFFF,rx:8,ry:8

    operator["<b>UAV Operator</b><br/><i>[Person]</i><br/>Plans waypoint missions, commands takeoff/RTL,<br/>triggers EW faults & monitors link health"]:::person
    sre["<b>SRE / Engineer</b><br/><i>[Person]</i><br/>Monitors telemetry latency, packet loss,<br/>edge buffer depth & link incidents"]:::person

    c2_hub["<b>UAV C2 Telemetry & Link-Resilience Hub</b><br/><i>[Software System]</i><br/>FastAPI C2 backend, deterministic Link-Resilience FSM,<br/>EW fault injector, edge replay & Leaflet map UI"]:::system

    ardupilot["<b>ArduPilot Copter SITL / Autopilot</b><br/><i>[External System]</i><br/>Executes GUIDED, AUTO & onboard<br/>FS_GCS_ENABLE=1 autonomous RTL"]:::external
    qgc["<b>QGroundControl v4.4 Stable</b><br/><i>[External Desktop GCS — Optional]</i><br/>3D HUD, autopilot params & synced waypoints"]:::external
    observability["<b>Prometheus & Grafana</b><br/><i>[External System]</i><br/>1s time-series scraping & live<br/>UAV C2 link-resilience dashboards"]:::external
    osm["<b>OpenStreetMap Tile CDN</b><br/><i>[External System]</i><br/>Serves tactical map background tiles"]:::external

    operator -->|"Commands missions, EW faults & map<br/>[HTTP :8000 / WS 10Hz]"| c2_hub
    operator -->|"Optional 3D HUD & ground-truth GCS<br/>[Desktop App]"| qgc
    qgc <-->|"Parallel MAVLink2 via QgcMavlinkProxy<br/>[MAVLink TCP :5762]"| c2_hub
    sre -->|"Views live dashboards & PromQL<br/>[HTTP :3000 / :9090]"| observability
    c2_hub <-->|"Flight commands, heartbeats & telemetry<br/>[MAVLink TCP :5760]"| ardupilot
    observability -->|"Scrapes /metrics every 1s<br/>[HTTP GET :8000]"| c2_hub
    c2_hub -->|"Loads map tiles in browser UI<br/>[HTTPS :443]"| osm
```

</details>

### 2.2 C4 Level 2 — Container Diagram

Shows every runtime container, database, protocol, and port inside the `docker-compose.yml` stack (**Leaflet Tactical Map UI**, **C2 Core Service**, **SQLite WAL DB**, **ArduPilot Copter SITL**, **Prometheus**, and **Grafana**).

![C4 Level 2 — Container Diagram](diagrams/c4-container.png)

<details>
<summary>View Mermaid Source — C4 Container Diagram (Architecture-as-Code: <code>docs/diagrams/c4-container.mmd</code>)</summary>

```mermaid
flowchart TB
    classDef person fill:#08427B,stroke:#052E56,color:#FFFFFF,rx:10,ry:10
    classDef container fill:#438DD5,stroke:#2E6295,color:#FFFFFF,rx:8,ry:8
    classDef db fill:#438DD5,stroke:#2E6295,color:#FFFFFF
    classDef external fill:#6B7280,stroke:#4B5563,color:#FFFFFF,rx:8,ry:8

    operator["<b>UAV Operator</b><br/><i>[Person]</i><br/>Controls missions & EW faults"]:::person
    sre["<b>SRE / Engineer</b><br/><i>[Person]</i><br/>Monitors dashboards & metrics"]:::person

    subgraph stack["UAV C2 Full Stack — docker-compose.yml (Docker Bridge Network)"]
        direction TB
        ui["<b>Leaflet Tactical Map UI</b><br/><i>[Container: Browser SPA — HTML / JS / Leaflet]</i><br/>Rotating quadcopter icon, waypoints,<br/>dead-reckoning line, HUD & EW controls"]:::container

        c2_core["<b>C2 Core Service</b><br/><i>[Container: Python 3.12 / FastAPI / AsyncIO]</i><br/>REST API (:8000), 10Hz WS Hub, LinkStateMachine,<br/>EwFaultInjector, TelemetryRingBuffer, MavlinkAdapter"]:::container

        sqlite[("<b>C2 State Database</b><br/><i>[SQLite WAL Volume: /app/data/uav_c2.db]</i><br/>missions, telemetry_log (uav_id, seq_id),<br/>link_incidents")]:::db

        sitl["<b>ArduPilot Copter SITL</b><br/><i>[Container: radarku/ardupilot-sitl]</i><br/>ArduCopter flight simulator with onboard<br/>FS_GCS_ENABLE=1 RTL failsafe"]:::container

        prometheus["<b>Prometheus</b><br/><i>[Container: prom/prometheus]</i><br/>1s scrape of c2-core:8000/metrics<br/>(24h TSDB retention)"]:::container

        grafana["<b>Grafana</b><br/><i>[Container: grafana/grafana]</i><br/>Pre-provisioned 8-panel UAV C2<br/>Link-Resilience dashboard"]:::container
    end

    osm["<b>OpenStreetMap Tile CDN</b><br/><i>[External System]</i><br/>Map background tiles"]:::external
    qgc["<b>QGroundControl v4.4 Stable</b><br/><i>[External Desktop GCS — Optional]</i><br/>3D HUD, autopilot params & synced waypoints"]:::external

    operator -->|"Operates map & controls<br/>[HTTP :8000]"| ui
    ui -->|"Fetches map tiles<br/>[HTTPS :443]"| osm
    ui -->|"Mission & EW Commands (/api/v1/*)<br/>[HTTP REST :8000]"| c2_core
    c2_core -->|"10Hz Live Telemetry & Link Events<br/>[WebSocket ws://:8000/ws/telemetry]"| ui
    c2_core -->|"Persists missions, telemetry & incidents<br/>[SQLite WAL File I/O]"| sqlite
    c2_core <-->|"Mission handshake, commands & 10Hz telemetry<br/>[MAVLink TCP :5760]"| sitl
    qgc <-->|"Parallel GCS via QgcMavlinkProxy<br/>[MAVLink2 TCP :5762 -> sitl:5762]"| c2_core
    prometheus -->|"Scrapes uav_* metrics (1s)<br/>[HTTP GET :8000/metrics]"| c2_core
    grafana -->|"Queries time-series<br/>[PromQL HTTP :9090]"| prometheus
    sre -->|"Views live dashboards<br/>[HTTP :3000]"| grafana
    sre -->|"Ad-hoc PromQL queries<br/>[HTTP :9090]"| prometheus

    style stack fill:#F8FAFC,stroke:#64748B,stroke-dasharray: 6 4,color:#0F172A
```

</details>

---

## 3. Link-Resilience Finite State Machine

```mermaid
stateDiagram-v2
    [*] --> DISCONNECTED
    DISCONNECTED --> CONNECTED : Heartbeat received (loss < 15%)
    CONNECTED --> DEGRADED : Heartbeat age >= 1.5s OR loss >= 15% OR RTT > 400ms
    DEGRADED --> CONNECTED : 3 consecutive healthy ticks (loss < 5%, age <= 1.0s)
    DEGRADED --> LINK_LOST : Heartbeat age >= 3.5s
    CONNECTED --> LINK_LOST : Heartbeat age >= 3.5s (sudden blackout)
    LINK_LOST --> FAILSAFE_RTL : Blackout >= 10.0s (autonomous RTL assumed)
    LINK_LOST --> RECOVERED : Heartbeat restored before RTL threshold
    FAILSAFE_RTL --> RECOVERED : Heartbeat restored during/after RTL
    RECOVERED --> CONNECTED : Buffered telemetry reconciled & ACKed
    RECOVERED --> LINK_LOST : Heartbeat lost again (>= 3.5s)
```

---

## 4. EW Blackout & Telemetry Reconciliation Sequence

```mermaid
sequenceDiagram
    actor Op as Operator UI
    participant Core as C2Coordinator
    participant FSM as LinkStateMachine
    participant EW as EwFaultInjector
    participant UAV as UAV Adapter (SITL/Mock)

    Op->>Core: POST /api/v1/uav/mission
    Core->>UAV: upload_and_start_mission(waypoints)
    loop 10 Hz Nominal
        UAV-->>EW: TelemetryFrame(seq=N)
        EW-->>Core: Delivered
        Core->>UAV: notify_gcs_heartbeat()
        Core->>FSM: record_frame(now, rtt_ms, loss_pct)
        Core-->>Op: WS telemetry (CONNECTED)
    end

    Op->>Core: POST /api/v1/ew/blackout (15s)
    Note over EW,Core: Frames dropped & pushed to edge TelemetryRingBuffer
    Core->>FSM: evaluate_timeout(now) [age >= 3.5s]
    FSM-->>Core: LINK_LOST (persist incident + dead-reckoning)
    Core-->>Op: WS link_transition (LINK_LOST)
    Note over UAV: Onboard FS_GCS_TIMEOUT (10s) triggers RTL
    Core->>FSM: evaluate_timeout(now) [age >= 10.0s]
    FSM-->>Core: FAILSAFE_RTL
    Core-->>Op: WS link_transition (FAILSAFE_RTL)

    Note over EW: Blackout expires at 15s
    UAV-->>Core: Heartbeat (mode=RTL)
    Core->>FSM: record_frame() -> RECOVERED
    Core->>Core: drain_after(last_acked_seq) + INSERT OR IGNORE
    Core->>FSM: mark_reconciled() -> CONNECTED
    Core-->>Op: WS telemetry (replayed frames synced)
```

---

## 5. Python Class Architecture

```mermaid
classDiagram
    class LinkStateMachine {
        +LinkState state
        +record_frame(now, rtt_ms, loss_pct) StateTransition|None
        +evaluate_timeout(now) StateTransition|None
        +mark_reconciled(now, replayed_count) StateTransition|None
        +predict_dead_reckoning(last_frame, now) DeadReckoningPoint
    }
    class TelemetryRingBuffer {
        +push(frame) void
        +drain_after(last_acked_seq) list~TelemetryFrame~
    }
    class EwFaultInjector {
        +set_profile(profile) FaultProfile
        +trigger_blackout(duration_s) FaultProfile
        +should_drop(now) bool
        +compute_delay_s(now) float
    }
    class UavLinkProtocol {
        <<interface>>
        +connect()
        +takeoff(alt_m)
        +upload_and_start_mission(waypoints)
        +return_to_launch()
        +stream_telemetry()
    }
    class C2Coordinator {
        +start()
        +stop()
        +takeoff(alt_m)
        +start_mission(waypoints)
        +return_to_launch()
        +get_snapshot()
    }
    UavLinkProtocol <|.. MockUavAdapter
    UavLinkProtocol <|.. MavlinkAdapter
    C2Coordinator --> UavLinkProtocol
    C2Coordinator --> LinkStateMachine
    C2Coordinator --> TelemetryRingBuffer
    C2Coordinator --> EwFaultInjector
    C2Coordinator --> MissionRepository
    C2Coordinator --> WebSocketHub
    C2Coordinator --> C2Metrics
```

---

## 6. Persistence Schema (`SQLite WAL`)

```mermaid
erDiagram
    MISSIONS {
        string id PK
        string uav_id
        string status
        string waypoints_json
        datetime created_at
        datetime updated_at
    }
    TELEMETRY_LOG {
        string uav_id PK
        int seq_id PK
        datetime timestamp_utc
        float lat
        float lon
        float alt_rel_m
        float groundspeed_ms
        float heading_deg
        float battery_pct
        string flight_mode
        int armed
        int replayed
    }
    LINK_INCIDENTS {
        string id PK
        string uav_id
        string from_state
        string to_state
        string reason
        float heartbeat_age_s
        float packet_loss_pct
        datetime occurred_at
    }
```

---

## 7. Observability Stack (`Prometheus + Grafana`) & QGroundControl Integration

### 7.1 Prometheus + Grafana
`docker-compose.yml` runs a local observability layer alongside `sitl` and `c2-core`:

- **Prometheus (`:9090`)** scrapes `c2-core:8000/metrics` at `1s` resolution (configured in `observability/prometheus.yml`) so short 10–15s EW blackouts and replay bursts are captured cleanly.
- **Grafana (`:3000`)** auto-provisions the Prometheus datasource and loads `observability/grafana/dashboards/uav-c2-resilience.json` as the default home dashboard (anonymous Admin enabled for frictionless local demos), exposing 8 live panels covering `uav_link_state`, `uav_heartbeat_age_seconds`, `uav_edge_buffer_depth`, `uav_packets_received_total`, `uav_packets_dropped_total`, `uav_replayed_frames_total`, `uav_telemetry_latency_ms`, and `uav_link_incidents_total`.

### 7.2 Parallel QGroundControl Desktop GCS (`QgcMavlinkProxy`, TCP `:5762`)
`c2-core` runs an embedded async MAVLink 2 proxy (`src/uav_c2/gateway/qgc_proxy.py`) bridging **QGroundControl v4.4 Stable** (`TCP 127.0.0.1:5762`) to ArduPilot SITL's secondary serial port (`SERIAL2`, `sitl:5762`) while `c2-core` itself remains connected on `SERIAL0` (`sitl:5760`):

- **Why a proxy instead of raw port forwarding?**
  1. **Prevents SITL FTP thread crash:** `radarku/ardupilot-sitl` (ArduCopter 4.0.3) hits a `stack overflow in thread FTP` when QGC sends MAVLink 2 `FILE_TRANSFER_PROTOCOL` (msg ID `110`). The proxy clears `MAV_PROTOCOL_CAPABILITY_FTP` in `AUTOPILOT_VERSION` (msg ID `148`) and drops msg ID `110`, forcing QGC to download all 1,176 parameters cleanly via `PARAM_REQUEST_LIST`.
  2. **Prevents GCS `sysid=255` echo conflict:** Filters out echoed GCS heartbeats (`sysid != 1`) originated by `c2-core` so QGC only sees UAV `System 1`.
  3. **Guarantees 10Hz telemetry streams:** Automatically sends `REQUEST_DATA_STREAM(MAV_DATA_STREAM_ALL, 10 Hz)` after the first UAV heartbeat and ignores zero-rate stream resets, paired with `SERIAL2_PROTOCOL 2` and `SR2_*` defaults in `sitl/params/copter-resilience.parm`.
- **Operational benefit:** Operators can fly and observe the exact same live UAV and synced mission waypoints in QGroundControl (with 3D attitude horizon and ground-truth autopilot state) while triggering 15s EW blackouts in the C2 Web UI.

---

## 8. Scope Boundaries & Production-Readiness Gaps (Out of Scope for v1)

This repository is a **reference architecture and local simulation hub**, not a drop-in combat/field-ready C2 deployment. The following real-world production concerns are intentionally out of scope for v1:

| Area | Current v1 Implementation | What Is Needed for Real-World / Field Production |
| :--- | :--- | :--- |
| **Edge Store-and-Forward Location** | `TelemetryRingBuffer` runs in-memory inside `c2-core` behind the simulated `EwFaultInjector`. | Must run **physically on the UAV's onboard companion computer** (backed by persistent storage such as SQLite/WAL or flash ring buffer) and sync over a reliable transport (e.g. gRPC/QUIC) after RF recovery; otherwise real air-link blackouts drop packets before the GCS ever sees them. |
| **Real RF & Link Quality Telemetry** | `LinkStateMachine` tracks heartbeat age and simulated loss/RTT; `last_rtt_ms` reads `0.0` in SITL MAVLink mode. | Wire real MAVLink `TIMESYNC`/`PING` RTT probes and `RADIO_STATUS` (`rssi`, `remrssi`, `noise`, `rxerrors`) from physical datalink modems. |
| **Transport Security & Multi-Link Failover** | Single unauthenticated TCP/UDP MAVLink connection; unauthenticated REST/WebSocket/Grafana endpoints. | Enable **MAVLink v2 message signing**, encrypted tunnels (mTLS / WireGuard), redundant multi-link failover (RF + LTE/5G + Satcom bonding), and OIDC/RBAC auth on C2 APIs and dashboards. |
| **Command ACK & Parameter Verification** | `MavlinkAdapter` sends `ARM`, `TAKEOFF`, `RTL`, and `FS_GCS_ENABLE=1` without verifying `COMMAND_ACK` or reading back `FS_GCS_TIMEOUT`. | Await and validate `COMMAND_ACK` (`MAV_RESULT_ACCEPTED`) with bounded retries, and read back `PARAM_VALUE` for `FS_GCS_ENABLE` / `FS_GCS_TIMEOUT` so the GCS FSM threshold (`10s`) is guaranteed to match the flight controller. |
| **High-Availability Storage & Fleet Scale** | Single-node `SQLite WAL` and single-UAV coordinator loop. | Migrate to HA **PostgreSQL / TimescaleDB** + durable message broker (NATS/Kafka) for multi-operator C2 and multi-UAV fleet deconfliction. |

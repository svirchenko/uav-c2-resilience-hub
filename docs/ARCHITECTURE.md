# System Architecture — `uav-c2-resilience-hub`

## 1. Architectural Style & Design Principles

`uav-c2-resilience-hub` implements a **2-Node Distributed Edge-to-GCS (Edge-Hub) Architecture** with strict **Hexagonal (Ports & Adapters)** boundaries inside both nodes:

- **Onboard Edge Node (`edge-agent/`, Modern C++20):** Simulates an onboard **Companion Computer** (e.g., Raspberry Pi / NVIDIA Jetson) physically mounted on the UAV, wired directly to ArduPilot (`airframe_net`). Persists unacknowledged telemetry on disk in a local **crash-safe SQLite WAL database** (`pending_frames`) — **not in volatile RAM** — so flight logs survive both real RF blackouts and companion-computer power cycles.
- **Ground Control Station Node (`src/uav_c2/`, Python 3.12 / FastAPI):** Modular hexagonal monolith running REST/WebSocket C2 APIs, the deterministic Link-Resilience FSM, Safety Envelope validation, ground-side SQLite WAL persistence, and the Leaflet tactical map UI.
- **Core Design Principles:**
  1. **Pure, Clock-Injected Domain Layers (`src/uav_c2/domain/` & `edge-agent/src/domain/`):** Zero I/O, zero wall-clock reads inside FSM, backoff, store-eviction policy, or HMAC-SHA256 OTA config verification. Every threshold and timeout is tested deterministically in milliseconds (`pytest` + GoogleTest under `ASan + UBSan`).
  2. **Hexagonal Ports & Adapters (`src/uav_c2/gateway/`):** `C2Coordinator` communicates solely via `UavLinkProtocol`, making `MockUavAdapter`, direct `MavlinkAdapter`, and process-separated `GrpcEdgeAdapter` (`UAV_ADAPTER=grpc_edge`) drop-in interchangeable.
  3. **Outbound NAT-Safe Transport & Durable Store-and-Forward:** `edge-agent` dials **outbound** to `c2-core:50051` over **gRPC/Protobuf + mTLS** (matching real Starlink/LTE/CGNAT field links), gates autopilot GCS heartbeats on real uplink health (`GcsHeartbeat` watchdog) so ArduPilot triggers authentic onboard `FAILSAFE_RTL`, and deletes buffered SQLite WAL rows **only** after ground-side `AckTelemetryUpTo`.

---

## 2. C4 Architecture Diagrams

### 2.1 C4 Level 1 — System Context

Highlights the overall system boundary, human users (**UAV Operator**, **SRE / Engineer**), and external integrations (**ArduPilot Copter SITL / Autopilot**, **QGroundControl v4.4 Stable**, **Prometheus & Grafana**, **OpenStreetMap Tile CDN**).

![C4 Level 1 — System Context Diagram](diagrams/c4-system-context.png)

<details>
<summary>View Mermaid Source — C4 System Context (Architecture-as-Code: <code>docs/diagrams/c4-system-context.mmd</code>)</summary>

```mermaid
flowchart LR
    classDef person fill:#08427B,stroke:#052E56,color:#FFFFFF,rx:10,ry:10
    classDef system fill:#1168BD,stroke:#0B4884,color:#FFFFFF,rx:8,ry:8
    classDef external fill:#6B7280,stroke:#4B5563,color:#FFFFFF,rx:8,ry:8

    subgraph users["Users"]
        direction TB
        operator["<b>UAV Operator</b><br/><i>[Person]</i><br/>Plans missions, triggers EW<br/>faults & monitors link health"]:::person
        sre["<b>SRE / Engineer</b><br/><i>[Person]</i><br/>Monitors latency, loss,<br/>edge SQLite depth & RSS"]:::person
    end

    c2_hub["<b>UAV C2 Telemetry &<br/>Link-Resilience Hub (v3)</b><br/><i>[Distributed Edge-to-GCS System]</i><br/>Onboard C++20 Edge Companion Agent<br/>(SQLite WAL + mTLS gRPC) + FastAPI C2,<br/>Link FSM, Safety Envelope & Map UI"]:::system

    subgraph externals["External Systems & Desktop GCS"]
        direction TB
        ardupilot["<b>ArduPilot Copter SITL</b><br/><i>[External System]</i><br/>GUIDED / AUTO / onboard<br/>FS_GCS_ENABLE=1 RTL"]:::external
        qgc["<b>QGroundControl v4.4</b><br/><i>[Desktop GCS — Direct Mode]</i><br/>3D HUD, autopilot params<br/>& synced waypoints"]:::external
        observability["<b>Prometheus & Grafana</b><br/><i>[Observability Stack]</i><br/>1s scraping (:8000 & :9101)<br/>& 10-panel dashboard"]:::external
        osm["<b>OpenStreetMap CDN</b><br/><i>[External System]</i><br/>Tactical map background tiles"]:::external
    end

    operator -->|"Missions, EW & live HUD<br/>[HTTP :8000 / WS 10Hz]"| c2_hub
    operator -.->|"Optional 3D HUD<br/>[Desktop App]"| qgc
    sre -->|"Dashboards & PromQL<br/>[HTTP :3000 / :9090]"| observability
    c2_hub <-->|"Commands & 10Hz telemetry<br/>[MAVLink 2 TCP :5760]"| ardupilot
    c2_hub <-.->|"Parallel GCS proxy (direct mode)<br/>[MAVLink 2 TCP :5762]"| qgc
    observability -->|"Scrapes uav_* & edge_* (1s)<br/>[HTTP GET :8000 & :9101]"| c2_hub
    c2_hub -->|"Map tiles in browser<br/>[HTTPS :443]"| osm

    style users fill:transparent,stroke:none
    style externals fill:transparent,stroke:none
```

</details>

### 2.2 C4 Level 2 — Container Diagram (Distributed Edge-to-GCS, v3)

Shows every runtime container, **both SQLite WAL databases** (onboard companion disk store + ground C2 state DB), isolated networks (`airframe_net` vs `rf_link_net`), protocols, and ports.

![C4 Level 2 — Container Diagram](diagrams/c4-container.png)

<details>
<summary>View Mermaid Source — C4 Container Diagram (Architecture-as-Code: <code>docs/diagrams/c4-container.mmd</code>)</summary>

```mermaid
flowchart LR
    classDef person fill:#08427B,stroke:#052E56,color:#FFFFFF,rx:10,ry:10
    classDef container fill:#438DD5,stroke:#2E6295,color:#FFFFFF,rx:8,ry:8
    classDef edge fill:#0F766E,stroke:#115E59,color:#FFFFFF,rx:8,ry:8
    classDef db fill:#438DD5,stroke:#2E6295,color:#FFFFFF
    classDef edgedb fill:#0F766E,stroke:#115E59,color:#FFFFFF
    classDef external fill:#6B7280,stroke:#4B5563,color:#FFFFFF,rx:8,ry:8

    subgraph airframe["Onboard Airframe Segment (airframe_net — Isolated)"]
        direction TB
        sitl["<b>ArduPilot Copter SITL</b><br/><i>[radarku/ardupilot-sitl]</i><br/>FS_GCS_ENABLE=1 RTL"]:::edge

        edge_agent["<b>Edge Companion Agent</b><br/><i>[C++20 / Companion Computer<br/>Raspberry Pi / Jetson]</i><br/>MAVLink 2 TCP, gRPC/mTLS,<br/>2.5s Watchdog, Signed OTA,<br/>HTTP :9101 /metrics"]:::edge

        edge_sqlite[("<b>Onboard SQLite WAL DB</b><br/><i>[/var/lib/edge-agent/pending.db]</i><br/>Crash-safe disk outbox:<br/>pending_frames(session_id, seq_id)")]:::edgedb

        sitl <-->|"MAVLink 2 TCP :5760<br/>(airframe_net)"| edge_agent
        edge_agent -->|"Durable WAL write &<br/>AckTelemetryUpTo delete"| edge_sqlite
    end

    subgraph ground["Ground Control Station Segment (rf_link_net)"]
        direction TB
        c2_core["<b>C2 Core Service</b><br/><i>[Python 3.12 / FastAPI]</i><br/>REST :8000, WS 10Hz, FSM,<br/>SafetyEnvelope, GrpcEdgeAdapter<br/>(:50051 mTLS) + mavlink/mock"]:::container

        sqlite[("<b>Ground C2 SQLite WAL DB</b><br/><i>[/app/data/uav_c2.db]</i><br/>missions, telemetry_log<br/>(uav_id, session_id, seq_id)")]:::db

        ui["<b>Leaflet Tactical Map UI</b><br/><i>[Browser SPA — HTML/JS]</i><br/>Quadcopter HUD, waypoints,<br/>CEP dead-reckoning & EW"]:::container

        prometheus["<b>Prometheus</b><br/><i>[prom/prometheus :9090]</i><br/>1s scrape :8000 & :9101"]:::container

        grafana["<b>Grafana</b><br/><i>[grafana/grafana :3000]</i><br/>10-panel C2 + Edge dashboard"]:::container

        c2_core -->|"INSERT OR IGNORE<br/>SQLite WAL"| sqlite
        ui <-->|"REST :8000 &<br/>WS /ws/telemetry"| c2_core
        prometheus -->|"GET :8000/metrics"| c2_core
        grafana -->|"PromQL :9090"| prometheus
    end

    subgraph actors["Users & External Systems"]
        direction TB
        operator["<b>UAV Operator</b><br/><i>[Person]</i><br/>Missions & EW drills"]:::person
        sre["<b>SRE / Engineer</b><br/><i>[Person]</i><br/>Dashboards & metrics"]:::person
        osm["<b>OpenStreetMap CDN</b><br/><i>[External]</i><br/>Map tiles"]:::external
        qgc["<b>QGroundControl v4.4</b><br/><i>[Desktop GCS — direct mode]</i><br/>MAVLink 2 TCP :5762"]:::external
    end

    edge_agent <-->|"Outbound gRPC/Protobuf + mTLS :50051<br/>(rf_link_net + tc netem / iptables)"| c2_core
    prometheus -->|"GET :9101/metrics<br/>(edge_*)"| edge_agent

    operator -->|"HTTP :8000"| ui
    sre -->|"HTTP :3000 / :9090"| grafana
    ui -->|"HTTPS :443"| osm
    qgc <-.->|"TCP :5762 (direct mode)"| c2_core

    style airframe fill:#ECFDF5,stroke:#0F766E,stroke-dasharray: 4 3,color:#064E3B
    style ground fill:#EFF6FF,stroke:#2563EB,stroke-dasharray: 4 3,color:#1E3A8A
    style actors fill:#F8FAFC,stroke:#64748B,stroke-dasharray: 6 4,color:#0F172A
```

</details>

> **Transport Choice — Why Outbound gRPC/mTLS (TCP) Instead of Raw UDP?**
> - **Airframe segment (`SITL ↔ edge-agent`, `airframe_net`):** Simulates a short onboard wired bus (UART/Ethernet with zero RF loss); MAVLink 2 TCP mirrors a reliable serial byte stream and swaps cleanly to `/dev/ttyAMA0` (UART) or local UDP on physical hardware.
> - **RF / backhaul segment (`edge-agent ↔ c2-core`, `rf_link_net`):** Live telemetry (10 Hz, ~1 KB/s) benefits from fire-and-forget semantics under sustained partial loss, whereas flight commands (`ARM`/`TAKEOFF`/`MISSION`/`RTL`), OTA configs, and `AckTelemetryUpTo` require strict ordering and delivery. Using a single outbound **gRPC/Protobuf + mTLS** stream avoids maintaining two independent channels, custom DTLS/WireGuard encryption, NAT keepalive, and cross-channel ACK reconciliation. Slow TCP disconnect detection is mitigated by a **2.5s application-level `GcsHeartbeat` watchdog** + aggressive HTTP/2 keepalive.
> - **Production evolution:** For high-loss tactical RF links, evolve to **QUIC (`RFC 9000` + `RFC 9221` unreliable datagrams)** — combining HoL-free UDP datagrams for live telemetry/video with reliable multiplexed streams for commands/replay, built-in TLS 1.3, and seamless LTE↔Starlink connection migration (or dual-plane UDP + TCP inside WireGuard). See [`docs/ADR-004-cpp20-edge-companion-agent.md`](ADR-004-cpp20-edge-companion-agent.md).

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
    RECOVERED --> DEGRADED : Synced, but post-recovery RTT/loss still impaired
    RECOVERED --> LINK_LOST : Heartbeat lost again (>= 3.5s)
```

---

## 4. Real RF Blackout & Onboard SQLite WAL Reconciliation Sequence (v3)

```mermaid
sequenceDiagram
    actor Op as Operator UI
    participant Core as c2-core (Python FastAPI)
    participant GroundDB as Ground SQLite WAL
    participant Edge as edge-agent (C++20 Companion)
    participant EdgeDB as Onboard SQLite WAL
    participant SITL as ArduPilot SITL

    Op->>Core: POST /api/v1/uav/mission
    Core->>Edge: C2Command::UploadMission (gRPC + mTLS)
    Edge->>SITL: MAVLink MISSION_COUNT / MISSION_ITEM_INT -> AUTO
    Edge-->>Core: CommandAck(accepted=true)

    loop 10 Hz Nominal (rf_link_net healthy)
        SITL-->>Edge: MAVLink GLOBAL_POSITION_INT (seq=N)
        Edge->>EdgeDB: enqueue(session_id, seq=N, proto_blob)
        Edge->>Core: TelemetryBatch(seq=N, replayed=false)
        Core->>GroundDB: INSERT OR IGNORE telemetry_log
        Core-->>Edge: AckTelemetryUpTo(session_id, seq=N) + GcsHeartbeat
        Edge->>EdgeDB: DELETE WHERE seq_id <= N
        Edge->>SITL: MAVLink GCS HEARTBEAT (resets FS_GCS timer)
        Core-->>Op: WS telemetry (CONNECTED)
    end

    Note over Core,Edge: Kernel-level RF Blackout on rf_link_net (tc netem / iptables DROP 15s)
    Edge->>Edge: GcsHeartbeat watchdog expires (2.5s) -> uplink_healthy = false
    Note over Edge,SITL: edge-agent STOPS forwarding GCS heartbeat to SITL
    loop During 15s Blackout (airframe_net intact)
        SITL-->>Edge: MAVLink 10Hz telemetry (including RTL turn at t=10s)
        Edge->>EdgeDB: Durable disk write pending_frames (survives power-cycle!)
    end
    Note over SITL: Real onboard FS_GCS_ENABLE=1 triggers RTL at t=10s
    Core->>Core: FSM: LINK_LOST (3.5s) -> FAILSAFE_RTL (10s) + dead-reckoning + CEP

    Note over Core,Edge: RF Link Restored at t=15s
    Edge->>Core: Outbound gRPC/mTLS reconnect (ExponentialBackoff)
    loop Ordered Per-Session Replay Drain
        Edge->>EdgeDB: peek_batch(limit=50)
        Edge->>Core: TelemetryBatch(replayed=true)
        Core->>GroundDB: INSERT OR IGNORE (0 duplicates, 0 loss)
        Core-->>Edge: AckTelemetryUpTo(session_id, max_seq)
        Edge->>EdgeDB: DELETE WHERE session_id=? AND seq_id <= max_seq
    end
    Core-->>Op: WS telemetry (RECOVERED -> CONNECTED, replayed frames synced)
```

---

## 5. Polyglot Component & Class Architecture

### 5.1 Ground C2 Hexagonal Adapters (`src/uav_c2/`)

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
        +drain_all() list~TelemetryFrame~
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
        +close()
        +notify_gcs_heartbeat()
        +arm()
        +takeoff(alt_m)
        +upload_and_start_mission(waypoints)
        +return_to_launch()
        +stream_telemetry()
    }
    class GrpcEdgeAdapter {
        +apply_signed_config(...)
        +bound_port int
        +last_agent_health dict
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
    UavLinkProtocol <|.. GrpcEdgeAdapter
    C2Coordinator --> UavLinkProtocol
    C2Coordinator --> LinkStateMachine
    C2Coordinator --> TelemetryRingBuffer
    C2Coordinator --> EwFaultInjector
    C2Coordinator --> MissionRepository
    C2Coordinator --> WebSocketHub
    C2Coordinator --> C2Metrics
```

### 5.2 Onboard Companion Agent (`edge-agent/`, Modern C++20)

```mermaid
classDiagram
    class ExponentialBackoff {
        <<pure domain>>
        +schedule_retry(now_ms) int64
        +is_ready(now_ms) bool
        +reset() void
    }
    class StorePolicy {
        <<pure domain>>
        +plan_for_insert(...) EvictionPlan
        +plan_for_shrink(...) EvictionPlan
        +update_limits(cfg) void
    }
    class SignedConfigVerifier {
        <<pure domain>>
        +canonical_bytes(cfg) array~28~
        +sign(cfg, key) Sha256Digest
        +verify_and_apply(env, now_ms, apply_fn, rollback_fn) ConfigApplyOutcome
    }
    class SqliteWalStore {
        +enqueue(session_id, seq_id, payload, created_at_ms) bool
        +peek_batch(limit) vector~PendingFrame~
        +ack_up_to(session_id, seq_id) size_t
        +update_policy(cfg) void
        +depth() uint64
        +evicted_total() uint64
    }
    class MavlinkTcpClient {
        +connect(wait_for_heartbeat) bool
        +send_gcs_heartbeat(uplink_healthy) bool
        +arm() CommandResult
        +takeoff(alt_m) CommandResult
        +upload_mission(wps, auto_start) CommandResult
        +return_to_launch() CommandResult
    }
    class GrpcUplinkClient {
        +start() void
        +stop() void
        +enqueue_telemetry(sample) bool
        +is_healthy() bool
    }
    class MetricsServer {
        +start() bool
        +stop() void
    }
    SqliteWalStore --> StorePolicy
    GrpcUplinkClient --> SqliteWalStore
    GrpcUplinkClient --> ExponentialBackoff
    GrpcUplinkClient ..> MavlinkTcpClient : commands & heartbeat gating
    GrpcUplinkClient ..> SignedConfigVerifier : OTA config updates
```

---

## 6. Dual-Node Persistence Schema (`SQLite WAL` on Edge + Ground)

### 6.1 Onboard Companion Database (`edge-agent`: `/var/lib/edge-agent/pending.db`)
Durable disk-backed store-and-forward outbox (`PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;`). Survives companion-computer reboots and enforces bounded `max_frames` / `max_bytes` via `StorePolicy`.

```mermaid
erDiagram
    PENDING_FRAMES {
        string session_id PK
        int seq_id PK
        blob payload "Serialized TelemetryFrameProto"
        int created_at_ms
    }
```

### 6.2 Ground C2 State Database (`c2-core`: `/app/data/uav_c2.db`)
Idempotent flight-log reconciliation via composite primary key `(uav_id, session_id, seq_id)` with `INSERT OR IGNORE`.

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
        string session_id PK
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
        float rssi_dbm
        float noise_dbm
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
- **Prometheus (`:9090`)** scrapes `c2-core:8000/metrics` and (in `edge` profile) `edge-agent:9101/metrics` at `1s` resolution so short 10–15s blackouts and SQLite replay bursts are captured cleanly.
- **Edge Companion Metrics (`:9101/metrics` & `:9101/healthz`):** `edge_store_depth`, `edge_evicted_total`, `edge_replayed_total`, `edge_mavlink_rx_total`, `edge_grpc_reconnects_total`, `edge_rss_bytes`, `edge_uplink_connected`, `edge_active_config_version`.
- **Ground C2 Metrics (`:8000/metrics`):** `uav_link_state`, `uav_heartbeat_age_seconds`, `uav_edge_buffer_depth`, `uav_packets_received_total`, `uav_packets_dropped_total`, `uav_replayed_frames_total`, `uav_telemetry_latency_ms`, `uav_link_incidents_total`, `uav_radio_rssi_dbm`, `uav_radio_noise_dbm`.

### 7.2 Parallel QGroundControl Desktop GCS (`QgcMavlinkProxy`, TCP `:5762`)
In direct `UAV_ADAPTER=mavlink` mode, `c2-core` runs an embedded async MAVLink 2 proxy (`src/uav_c2/gateway/qgc_proxy.py`) bridging **QGroundControl v4.4 Stable** (`TCP 127.0.0.1:5762`) to `sitl:5762`, filtering `FILE_TRANSFER_PROTOCOL` (msg ID `110`) to prevent ArduCopter 4.0.3 FTP thread crashes and filtering `sysid=255` heartbeat echoes. In the isolated `edge` Docker profile, `sitl` lives exclusively on `airframe_net` (unreachable from `c2-core`), so `QgcMavlinkProxy` is intentionally disabled.

---

## 8. Scope Boundaries & Production-Readiness Roadmap (v3 Status)

| Area | Current v3 Implementation | Remaining Path for Combat / Fleet Production |
| :--- | :--- | :--- |
| **Onboard Edge Store-and-Forward & Process Boundary** | **Closed in v3:** Process-separated C++20 `edge-agent` on `airframe_net` with crash-safe disk **SQLite WAL** (`pending_frames`), outbound **gRPC/Protobuf + mTLS** over `rf_link_net`, `GcsHeartbeat` watchdog, and signed HMAC-SHA256 OTA config with atomic rollback. | Deploy compiled ARM64 `edge-agent` binary onto physical Raspberry Pi / Jetson companion hardware over UART/Ethernet. |
| **Contested RF Transport & Multi-Link Failover** | Outbound gRPC (HTTP/2 over TCP) + mTLS with aggressive keepalive + 2.5s watchdog; kernel-level `tc netem` / `iptables` fault drills. | Evolve to **QUIC (RFC 9000 + RFC 9221 unreliable datagrams)** for HoL-free live telemetry + reliable command streams and seamless multi-link bonding/failover (RF + LTE/5G + Starlink); add OIDC/SSO on UI & Grafana. |
| **Offline Map Tiles & 3D Terrain** | Public OpenStreetMap tile CDN in 2D Leaflet. | Self-hosted offline MBTiles / satellite server + 3D terrain (CesiumJS / MapLibre GL) and NATO APP-6 / MIL-STD-2525 symbology. |
| **High-Availability Storage & Fleet Scale** | Single-node Ground `SQLite WAL` and single-UAV coordinator loop. | Migrate Ground C2 to HA **PostgreSQL / TimescaleDB** + durable broker (NATS/Kafka) and a `FleetManager` keyed by `sysid` for multi-operator, multi-UAV fleets. |

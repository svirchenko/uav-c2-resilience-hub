# System Architecture — `uav-c2-resilience-hub`

## 1. Design Principles

1. **Pure, Clock-Injected Domain Layer (`src/uav_c2/domain/`):** Zero I/O, zero wall-clock reads inside the link state machine or ring buffer. Every threshold and timeout is tested deterministically in milliseconds.
2. **Hexagonal Ports & Adapters (`src/uav_c2/gateway/`):** `C2Coordinator` communicates solely via `UavLinkProtocol`, making `MockUavAdapter` and real ArduPilot `MavlinkAdapter` drop-in interchangeable.
3. **Graceful Degradation Under EW:** Rather than silently freezing the UI or crashing on link loss, C2 explicitly models `DEGRADED`, `LINK_LOST`, `FAILSAFE_RTL`, and `RECOVERED`, projects dead-reckoning coordinates, blocks unsafe command transmission during blackout, and reconciles buffered telemetry idempotently on reconnect.

---

## 2. Link-Resilience Finite State Machine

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

## 3. EW Blackout & Telemetry Reconciliation Sequence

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

## 4. Python Class Architecture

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

## 5. Persistence Schema (`SQLite WAL`)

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

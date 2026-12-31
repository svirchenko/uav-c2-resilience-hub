# Observability & Grafana Metrics Specification

This specification documents every **Prometheus metric**, **Grafana dashboard panel**, **threshold**, and **operational reading guide** for `uav-c2-resilience-hub` across both nodes of the v3 Distributed Edge-to-GCS architecture:

- **Ground C2 Core (`c2-core:8000/metrics`)** — `uav_*` metrics (Python FastAPI / `C2Metrics`).
- **Onboard Edge Companion Agent (`edge-agent:9101/metrics`)** — `edge_*` metrics (Modern C++20 / `MetricsServer`).
- **Prometheus (`:9090`)** scrapes both targets every **`1s`** (`observability/prometheus.yml`) so short 10–15s RF blackouts and SQLite WAL replay bursts are captured with sub-second fidelity.
- **Grafana (`:3000`)** auto-provisions the 10-panel dashboard [`observability/grafana/dashboards/uav-c2-resilience.json`](../observability/grafana/dashboards/uav-c2-resilience.json) (`refresh: 2s`, anonymous Admin enabled).

---

## 1. Metric Types Primer (How to Read Raw `/metrics`)

| Prometheus Type | Behavior | How to Read It |
| :--- | :--- | :--- |
| **`gauge`** | Instantaneous value that can go **up or down** (like a speedometer). | Read the current value directly (e.g., `edge_store_depth 145` means 145 frames are currently waiting in SQLite WAL). |
| **`counter`** | Monotonically increasing total since process start (resets to `0` only on container restart). | Use raw value for cumulative totals since boot, or `rate(metric[15s])` in PromQL/Grafana for events per second. |
| **`histogram`** | Buckets observations (`_bucket`, `_sum`, `_count`). | Compute percentiles via `histogram_quantile(0.99, sum(rate(..._bucket[30s])) by (le))`. |

---

## 2. Ground C2 Core Metrics (`http://localhost:8000/metrics`)

Source: [`src/uav_c2/core/metrics.py`](../src/uav_c2/core/metrics.py).

| Metric Name | Type | Labels | Meaning & Normal Range |
| :--- | :--- | :--- | :--- |
| `uav_link_state` | `gauge` | `uav_id` | Encoded `LinkStateMachine` state: **`0`**=`DISCONNECTED`, **`1`**=`CONNECTED` (nominal), **`2`**=`DEGRADED`, **`3`**=`LINK_LOST`, **`4`**=`FAILSAFE_RTL`, **`5`**=`RECOVERED`. |
| `uav_heartbeat_age_seconds` | `gauge` | `uav_id` | Seconds since the last live telemetry/heartbeat frame arrived at `c2-core`. Nominal: **`0.0–0.2s`**. Thresholds: `≥1.5s` (`DEGRADED`), `≥3.5s` (`LINK_LOST`), `≥10.0s` (`FAILSAFE_RTL`). |
| `uav_edge_buffer_depth` | `gauge` | `uav_id` | Depth of the **in-process v2 RAM `TelemetryRingBuffer`** inside `c2-core` (active in `mock`/`mavlink` + software `EwFaultInjector` mode; remains `0` in v3 `grpc_edge` mode because buffering happens on `edge-agent`'s disk SQLite WAL — see `edge_store_depth`). |
| `uav_packets_received_total` | `counter` | `uav_id` | Total telemetry frames delivered to `C2Coordinator` (live + external replayed). Nominal rate: **`~10 frames/s`**. |
| `uav_packets_dropped_total` | `counter` | `uav_id` | Total frames dropped by the software `EwFaultInjector` (v2/mock/mavlink mode). Under kernel `tc netem` / `iptables` blackouts in v3, drops occur before `c2-core` sees packets, so this stays `0` while `uav_heartbeat_age_seconds` climbs and `edge_store_depth` grows on the edge. |
| `uav_replayed_frames_total` | `counter` | `uav_id` | Total buffered frames reconciled idempotently into ground SQLite WAL after recovery (counts both v2 in-process replays and v3 `edge-agent` `replayed=true` frames). Should match `edge_replayed_total` after recovery in v3. |
| `uav_telemetry_latency_ms` | `histogram` | `uav_id` | Observed telemetry RTT / simulated EW delay in milliseconds. Buckets: `5, 25, 50, 100, 250, 400, 750, 1500, 3000` ms. Nominal SITL/Edge RTT: **`5–40 ms`**; `>400 ms` triggers `DEGRADED`. |
| `uav_link_incidents_total` | `counter` | `uav_id`, `to_state` | Count of FSM state transitions grouped by target state (`CONNECTED`, `DEGRADED`, `LINK_LOST`, `FAILSAFE_RTL`, `RECOVERED`). Useful for tracking link-flapping and blackout frequency. |
| `uav_radio_rssi_dbm` | `gauge` | `uav_id` | Radio signal strength (dBm) derived from MAVLink `RADIO_STATUS` (`-127` to `0` dBm). Populated when autopilot/radio modem emits `RADIO_STATUS`. |
| `uav_radio_noise_dbm` | `gauge` | `uav_id` | Radio noise floor (dBm) derived from MAVLink `RADIO_STATUS`. Higher SNR (`rssi - noise`) indicates cleaner RF link. |

---

## 3. Onboard C++20 Edge Companion Metrics (`http://localhost:9101/metrics`)

Source: [`edge-agent/src/observability/metrics_server.cpp`](../edge-agent/src/observability/metrics_server.cpp). Available in **v3 Edge Companion mode** (`docker-compose.edge.yml`).

| Metric Name | Type | Meaning | Nominal (Link Healthy) | During 15s RF Blackout |
| :--- | :--- | :--- | :--- | :--- |
| `edge_store_depth` | `gauge` | Number of unacknowledged telemetry frames currently stored on disk in **onboard SQLite WAL** (`pending_frames`). | **`0`** (or `1` in-flight) | **Climbs ~+10/s** (up to ~150 over 15s); drops back to **`0`** upon `AckTelemetryUpTo` drain after reconnect. |
| `edge_replayed_total` | `counter` | Cumulative buffered frames replayed with `replayed=true` and deleted from SQLite **only after** `c2-core` sent `AckTelemetryUpTo`. | Flat / steady | **Jumps upward** on reconnect by the exact number of frames buffered during the outage. |
| `edge_evicted_total` | `counter` | Cumulative oldest frames evicted by `StorePolicy` when exceeding `max_buffer_frames` (`2000`) or `max_buffer_bytes` (`4 MiB`). | **`0`** | Stays **`0`** unless blackout exceeds ~3.3 minutes at 10 Hz (prevents onboard disk/RAM exhaustion). |
| `edge_mavlink_rx_total` | `counter` | Total raw MAVLink 2 packets parsed from ArduPilot SITL on `airframe_net` (all message types: `HEARTBEAT`, `ATTITUDE`, `GLOBAL_POSITION_INT`, `IMU`, `EKF`, etc. — typically **~250–300 packets/s**). | Steady ~250–300/s growth | **Keeps growing continuously** — proves the onboard `airframe_net` wire is healthy while `rf_link_net` is blacked out. |
| `edge_grpc_reconnects_total` | `counter` | Total outbound gRPC/mTLS reconnection attempts (`ExponentialBackoff`). | `0–1` after boot | **Increments** as `edge-agent` retries dialing `c2-core:50051` during the outage. |
| `edge_uplink_connected` | `gauge` | Binary health of outbound gRPC uplink (`1` = healthy, `0` = disconnected / `GcsHeartbeat` watchdog expired at `2.5s`). | **`1`** | Drops to **`0`** within `2.5s` (stopping GCS heartbeat forwarding to SITL → triggers real onboard `FAILSAFE_RTL` at `10s`), returns to **`1`** on recovery. |
| `edge_rss_bytes` | `gauge` | Resident Set Size (RAM) of the C++20 `edge-agent` process in bytes (`/proc/self/statm`). | **`~24–26 MiB`** (`~25,000,000` B) | **Remains flat** even during long blackouts because buffered frames live on disk in SQLite WAL, not RAM. |
| `edge_active_config_version` | `gauge` | Version of the active HMAC-SHA256 verified OTA runtime configuration (`SignedConfigVerifier`). | `1` (initial) | Increments atomically on verified `ApplySignedConfig`; unchanged on tampered or rolled-back updates. |

---

## 4. Grafana Dashboard Panel-by-Panel Reference (`http://localhost:3000`)

Dashboard UID: `uav-c2-resilience` (**UAV C2 Telemetry & Link-Resilience**, 10 panels, 4 rows).

### Row 1 — Top-Level Live Status (`y = 0`)
| ID | Panel Title | Type | PromQL Query | How to Read |
| :--- | :--- | :--- | :--- | :--- |
| **1** | **Link State** | Stat | `uav_link_state` | Color-coded FSM badge: Green=`CONNECTED`, Yellow=`DEGRADED`, Orange=`LINK_LOST`, Red=`FAILSAFE_RTL`, Blue=`RECOVERED`, Dark-Red=`DISCONNECTED`. |
| **2** | **Heartbeat Age (s)** | Stat + Sparkline | `uav_heartbeat_age_seconds` | Time since last telemetry frame. Turns yellow at `1.5s`, orange at `3.5s`, red at `10.0s`. |
| **3** | **Edge Buffer Depth** | Stat + Sparkline | `uav_edge_buffer_depth` | Ground-simulated v2 RAM ring buffer depth (for v3 disk SQLite WAL depth, see **Panel 9**). |
| **4** | **Replayed Frames (Total)** | Stat + Sparkline | `uav_replayed_frames_total` | Total frames recovered after blackouts (works in both v2 and v3). |

### Row 2 — Throughput & Latency (`y = 4`)
| ID | Panel Title | Type | PromQL Queries | How to Read |
| :--- | :--- | :--- | :--- | :--- |
| **5** | **Telemetry Rate: Received vs Dropped vs Replayed (frames/s)** | Time Series | `rate(uav_packets_received_total[15s])`, `rate(uav_packets_dropped_total[15s])`, `rate(uav_replayed_frames_total[15s])` | Nominal flight shows steady `~10 ops` Received. During blackout, Received drops to `0`; on reconnect, a sharp **Replayed spike** appears as SQLite WAL drains. |
| **6** | **Telemetry Latency Percentiles (ms)** | Time Series | `histogram_quantile(0.50 / 0.95 / 0.99, sum(rate(uav_telemetry_latency_ms_bucket[30s])) by (le))` | Shows `p50`, `p95`, and `p99` RTT/delay. Watch for `p95`/`p99` crossing `400 ms` (the `DEGRADED` threshold). |

### Row 3 — Link History & Ground Incidents (`y = 12`)
| ID | Panel Title | Type | PromQL Queries | How to Read |
| :--- | :--- | :--- | :--- | :--- |
| **7** | **Link State & Heartbeat Age History** | Time Series | `uav_link_state`, `uav_heartbeat_age_seconds` | Visualizes the classic "sawtooth" blackout curve: Heartbeat Age ramps linearly `0 → 15s` while Link State steps `1 → 2 → 3 → 4 → 5 → 1`. |
| **8** | **Edge Store-and-Forward Buffer & Link Incidents** | Time Series | `uav_edge_buffer_depth`, `uav_link_incidents_total` | Correlates v2 buffer growth with FSM transition counters (`to_state`). |

### Row 4 — v3 Onboard C++20 Edge Companion Observability (`y = 20`)
| ID | Panel Title | Type | PromQL Queries | How to Read |
| :--- | :--- | :--- | :--- | :--- |
| **9** | **Edge SQLite Buffer Depth** | Time Series | `edge_store_depth`, `edge_replayed_total`, `edge_evicted_total` | **Key v3 proof panel:** during `netem_ew.sh blackout 15`, `SQLite WAL Pending Frames` climbs steadily to `~150` while offline, then drops straight back to `0` as `Replayed Total` steps up by `~150` with `Evicted Total = 0`. |
| **10** | **Edge Agent RSS & Reconnects** | Time Series | `edge_rss_bytes / 1048576`, `edge_grpc_reconnects_total`, `edge_uplink_connected` | Proves memory stability (`RSS` flat at `~25 MiB` during disk buffering), shows `Uplink Connected` dropping `1 → 0 → 1`, and tracks gRPC reconnect attempts. |

---

## 5. Scenario Reading Guide (What Healthy vs Blackout Looks Like)

### Scenario A — Nominal 10 Hz Flight (`CONNECTED`)
- **Panel 1:** Green `CONNECTED` (`uav_link_state = 1`).
- **Panel 2:** `0.00–0.15s`.
- **Panel 5:** Received steady at `~10 frames/s`, Dropped `0`, Replayed `0`.
- **Panel 9:** `edge_store_depth = 0`, `edge_evicted_total = 0`.
- **Panel 10:** `edge_uplink_connected = 1`, `RSS` flat `~25 MiB`.

### Scenario B — 15-Second Kernel RF Blackout (`bash scripts/netem_ew.sh blackout 15`)
1. **`t = 0.0s`:** Kernel drops all packets on `rf_link_net`. Panel 5 Received rate begins falling toward `0`.
2. **`t = 1.5s`:** Panel 1 transitions `CONNECTED → DEGRADED` (Yellow); Panel 2 crosses `1.5s`.
3. **`t = 2.5s`:** `edge-agent`'s `GcsHeartbeat` watchdog fires → Panel 10 `edge_uplink_connected` drops `1 → 0`, `edge-agent` stops forwarding GCS heartbeats to SITL, and Panel 9 `edge_store_depth` begins climbing linearly at `+10 frames/s` in SQLite WAL.
4. **`t = 3.5s`:** Panel 1 transitions `DEGRADED → LINK_LOST` (Orange).
5. **`t = 10.0s`:** Panel 1 transitions `LINK_LOST → FAILSAFE_RTL` (Red) in sync with ArduPilot's authentic onboard `FS_GCS_ENABLE=1` RTL turn.
6. **`t = 15.0s`:** Blackout clears → Panel 10 `edge_uplink_connected` returns to `1`, `edge_grpc_reconnects_total` increments → Panel 9 `edge_store_depth` drops `~150 → 0` while `edge_replayed_total` and Panel 4 `uav_replayed_frames_total` jump by `~150` → Panel 1 transitions `FAILSAFE_RTL → RECOVERED → CONNECTED` (Green). **Zero lost frames, zero duplicates, flat RSS.**

---

## 6. Useful Ad-Hoc PromQL Queries (`http://localhost:9090`)

```promql
# 1. Raw MAVLink 2 parser throughput on onboard C++20 edge-agent (packets/sec)
rate(edge_mavlink_rx_total[15s])

# 2. Verify zero replay divergence between edge-agent and c2-core (should equal 0 after drain)
edge_replayed_total - sum(uav_replayed_frames_total)

# 3. Edge agent memory footprint in MiB
edge_rss_bytes / 1048576

# 4. Percentage of telemetry frames replayed over the last 5 minutes
100 * increase(uav_replayed_frames_total[5m]) / clamp_min(increase(uav_packets_received_total[5m]), 1)

# 5. Count of FAILSAFE_RTL incidents in the last hour
increase(uav_link_incidents_total{to_state="FAILSAFE_RTL"}[1h])
```

---

## 7. Suggested Production Alert Thresholds

| Alert | Condition | Severity | Meaning |
| :--- | :--- | :--- | :--- |
| `UavFailsafeRtlActive` | `uav_link_state == 4` for `5s` | **Critical** | Prolonged blackout (`≥10s`); UAV is executing autonomous RTL. |
| `EdgeStoreHighWatermark` | `edge_store_depth > 1500` | **Warning** | Onboard SQLite WAL is `>75%` full (`max_buffer_frames = 2000`); oldest frames will soon evict. |
| `EdgeFramesEvicted` | `increase(edge_evicted_total[5m]) > 0` | **Warning** | Outage exceeded onboard buffer capacity; oldest telemetry was evicted to protect disk/RAM. |
| `EdgeMemoryLeakSuspected` | `edge_rss_bytes > 104857600` (`100 MiB`) for `2m` | **Warning** | Unexpected RSS growth in C++20 companion daemon (nominal `~25 MiB`). |
| `UavHighTelemetryLatency` | `histogram_quantile(0.95, sum(rate(uav_telemetry_latency_ms_bucket[1m])) by (le)) > 400` | **Warning** | Sustained link degradation (`p95 > 400ms`). |

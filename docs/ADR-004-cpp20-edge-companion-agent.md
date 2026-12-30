# ADR-004: Process-Separated Modern C++20 Edge Companion Agent (`edge-agent`)

- **Status:** Accepted
- **Date:** 2026-12-30

## Context
In v2 of `uav-c2-resilience-hub`, the `TelemetryRingBuffer` runs in RAM inside the ground-side Python `c2-core` process behind software-simulated `EwFaultInjector`. While effective for deterministic FSM verification, this leaves a **simulation-vs-field gap**:
1. On a real UAV, telemetry buffering must survive **RF link blackouts and companion-computer power cycles** physically on the aircraft (e.g., Raspberry Pi / NVIDIA Jetson) rather than on the Ground Control Station.
2. Fault injection in v2 happens in Python user space rather than across an isolated kernel network boundary.
3. Fielded companion computers operate behind NAT/CGNAT (Starlink, LTE/5G, tactical IP mesh), making inbound connections from GCS to UAV impractical.

## Decision

### 1. Distributed Edge-to-GCS Split & Modern C++20 Companion Daemon
Introduce a standalone compiled **C++20** daemon (`edge-agent/`) bridging ArduPilot SITL (`airframe_net`) and `c2-core` (`rf_link_net`):
- **Architectural style:** 2-node distributed **Edge-to-GCS (Edge-Hub)** system — both `edge-agent` (C++20) and `c2-core` (Python FastAPI) retain clean internal Hexagonal / Pure-Domain boundaries rather than splitting ground C2 into artificial business microservices.
- **C++20 Guardrails:** Strict `-Wall -Wextra -Werror -Wpedantic`, RAII-only resource management (no owning raw pointers, no raw `new`/`delete`), CMake presets (`sanitizers` with `ASan + UBSan`, `release`), `clang-format`, `clang-tidy`, and pure clock-injected domain logic (`edge-agent/src/domain/`).

### 2. Outbound gRPC/Protobuf + mTLS vs Raw UDP vs QUIC
`edge-agent` connects **outbound** to `c2-core:50051` via a bi-directional gRPC/Protobuf stream (`uav_edge.v1.EdgeLinkService/LinkSession`) authenticated with **mTLS** (insecure plaintext permitted only behind an explicit dev flag).

**Transport tradeoff analysis:**
- **Why gRPC (HTTP/2 over TCP) + mTLS for v3 (instead of raw UDP):**
  - Works reliably through outbound NAT/firewalls (Starlink/LTE) with zero custom hole-punching.
  - Provides standard mTLS mutual authentication, schema evolution (Protobuf), and reliable ordered delivery for critical C2 commands (`Arm`, `Takeoff`, `UploadMission`, `ReturnToLaunch`, `ApplySignedConfig`) and durable persistence acknowledgements (`AckTelemetryUpTo`).
  - Replacing gRPC with raw UDP would require re-implementing DTLS/WireGuard encryption, fragmentation, command retries, ACK ordering, and batch replay backpressure from scratch.
- **Known TCP/HTTP2 limitation under partial RF loss (Head-of-Line blocking & slow TCP disconnect):**
  - Under partial packet loss (e.g., `tc netem loss 20%`), TCP retransmissions introduce Head-of-Line (HoL) blocking on the stream.
  - Under a 100% blackout, default Linux TCP timeouts take tens of seconds — far slower than our `LINK_LOST` (3.5s) and `FAILSAFE_RTL` (10s) budgets.
- **Mitigations implemented in v3:**
  - **Application-level `GcsHeartbeat` watchdog** inside `edge-agent` (default `2500ms`): if no `GcsHeartbeat` arrives from `c2-core` within the timeout, `edge-agent` immediately marks uplink dead, **stops forwarding GCS heartbeats to ArduPilot SITL** (triggering real onboard `FS_GCS_ENABLE=1` RTL at 10s), buffers frames to SQLite WAL, and tears down/reconnects the gRPC stream with bounded exponential backoff.
  - **Aggressive gRPC HTTP/2 keepalive** parameters (`GRPC_ARG_KEEPALIVE_TIME_MS`, `GRPC_ARG_KEEPALIVE_TIMEOUT_MS`) and bounded write deadlines.
- **Production field evolution path:**
  - For direct tactical RF links (ELRS/Silvus/Microhard), keep MAVLink over UDP on the airframe/RF segment.
  - For contested IP backhaul at production scale, evolve the edge-to-GCS link to **QUIC (RFC 9000 + RFC 9221 unreliable datagrams)** — combining UDP non-blocking live telemetry with reliable multiplexed streams for commands/replay, built-in TLS 1.3, and seamless LTE↔Starlink connection migration.

### 3. Crash-Safe SQLite WAL Store-and-Forward
Replace in-memory-only edge buffering with a durable **SQLite WAL** store (`PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;`) on `edge-agent`:
- Table `pending_frames(session_id TEXT, seq_id INTEGER, payload BLOB, created_at_ms INTEGER, PRIMARY KEY (session_id, seq_id))`.
- Bounded by both `max_buffer_frames` and `max_buffer_bytes` (`drop-oldest` eviction policy tracked via `edge_evicted_total`).
- On reconnect, drain batches ordered by `created_at_ms ASC, seq_id ASC` grouped by `session_id` with `replayed=true`. Rows are deleted **only** upon receiving `AckTelemetryUpTo(session_id, seq_id)` from `c2-core` after ground-side SQLite persistence (`INSERT OR IGNORE`).

### 4. Hexagonal Boundary & Replay Handling in `c2-core`
- `GrpcEdgeAdapter` (`src/uav_c2/gateway/grpc_edge_adapter.py`) implements the existing `UavLinkProtocol` (`UAV_ADAPTER=grpc_edge`); `mock` and `mavlink` modes remain 100% intact.
- Minimal backward-compatible replay awareness in `C2Coordinator`: incoming frames already tagged `replayed=True` (from an external store-and-forward edge adapter) increment `replayed_frames` metrics and persist idempotently without overwriting a newer live `last_telemetry` position or spamming `notify_gcs_heartbeat()`.
- In the `edge` Docker profile, `sitl` is isolated on `airframe_net` and unreachable from `c2-core` (`rf_link_net`); accordingly, `QgcMavlinkProxy` remains scoped to direct `UAV_ADAPTER=mavlink` mode.

### 5. Signed OTA Config with Atomic Rollback & Edge Observability
- `SignedConfigVerifier` verifies HMAC-SHA256 signatures over canonical `SignedConfigPayload` fields (`version`, `telemetry_hz`, `max_buffer_frames`, `max_buffer_bytes`, `heartbeat_timeout_ms`), validates bounds and monotonic versioning, and performs atomic rollback to the last known-good config on verification or apply failure.
- Lightweight embedded HTTP endpoint on `:9101` exposes `/healthz` and Prometheus `/metrics` (`edge_store_depth`, `edge_evicted_total`, `edge_replayed_total`, `edge_mavlink_rx_total`, `edge_grpc_reconnects_total`, `edge_rss_bytes`).

### 6. Kernel-Level Network Fault Injection (`tc netem` + WSL2 Fallback)
- `scripts/netem_ew.sh` applies Linux `tc qdisc ... netem` loss/delay/blackout on `rf_link_net` inside the container namespace (`NET_ADMIN`).
- Because standard WSL2 5.10 kernels are compiled without `CONFIG_NET_SCH_NETEM` (while `CONFIG_NETFILTER=y` is enabled), the script detects `sch_netem` availability and automatically falls back to `iptables -j DROP` for full blackout drills on WSL2, while executing full `tc netem` loss/jitter/blackout on native Linux hosts and CI runners.

## Consequences
- **Positive:** True process and network failure isolation; zero telemetry loss across `edge-agent` crashes and real RF blackouts; authentic ArduPilot `FAILSAFE_RTL`; deterministic C++20 domain tested under `ASan + UBSan`; direct RAM/CPU/latency benchmark against Python `MavlinkAdapter`.
- **Tradeoff:** Adds a second build toolchain (C++20/CMake/gRPC) and multi-stage Docker build (~80–120 MB slim runtime image); TCP HoL blocking under partial loss remains a documented trade-off vs QUIC.

# Local Development, Demo & Troubleshooting Guide

## 1. Windows Setup — Free Docker Engine in WSL2 Ubuntu

No paid Docker Desktop license is needed. You can run either the direct 4-container stack (**ArduPilot SITL + C2 Core + Prometheus + Grafana**) or the v3 5-container **Distributed Edge-to-GCS stack** (adding the **C++20 Edge Companion Agent** with local SQLite WAL, mTLS gRPC, and isolated `airframe_net` / `rf_link_net` networks) using the free open-source Docker Engine directly inside WSL2 Ubuntu.

### One-Time WSL2 Ubuntu Setup
```powershell
# 1. Install Docker Engine and Docker Compose v2 inside WSL2 Ubuntu
wsl -d Ubuntu -u root -- bash -c "apt-get update && apt-get install -y docker.io docker-compose-v2"

# 2. Switch WSL2 iptables to legacy mode (required for Docker bridge networking on older WSL2 kernels)
wsl -d Ubuntu -u root -- update-alternatives --set iptables /usr/sbin/iptables-legacy
wsl -d Ubuntu -u root -- update-alternatives --set ip6tables /usr/sbin/ip6tables-legacy
```

### Start the Full Stack
1. Start the Docker daemon in a dedicated PowerShell/WSL tab (needed once after each Windows reboot if `systemd` is not active):
   ```powershell
   wsl -d Ubuntu -u root -- dockerd
   ```
2. In another PowerShell terminal, prepare `.env` in your cloned repository folder and launch the stack:
   ```powershell
   cd <path-to-uav-c2-resilience-hub>
   copy .env.example .env

   # Direct v2 mode (4 containers: sitl, c2-core, prometheus, grafana):
   wsl -d Ubuntu -u root -- docker compose --project-directory /mnt/c/<path-to-uav-c2-resilience-hub> up --build -d

   # OR v3 Distributed Edge-to-GCS mode (5 containers + mTLS + onboard C++20 SQLite WAL):
   wsl -d Ubuntu -- bash -c "cd /mnt/c/<path-to-uav-c2-resilience-hub> && bash scripts/gen_dev_certs.sh certs"
   wsl -d Ubuntu -u root -- docker compose --project-directory /mnt/c/<path-to-uav-c2-resilience-hub> -f docker-compose.yml -f docker-compose.edge.yml up --build -d
   ```

### Kernel-Level EW Blackout Drills (v3 Edge Mode)
When running `docker-compose.edge.yml`, `sitl` is isolated on `airframe_net` and talks only to `edge-agent`; `edge-agent` talks to `c2-core` over `rf_link_net` (gRPC/mTLS `:50051`). Inject real kernel-level faults on `rf_link_net` without disturbing `airframe_net`:
```bash
# 15-second 100% RF blackout (uses tc netem on Linux; auto-falls back to iptables DROP on WSL2 5.10)
bash scripts/netem_ew.sh blackout 15

# Partial link degradation (native Linux / CI kernels with sch_netem): 20% loss, 150ms +/-25ms delay
bash scripts/netem_ew.sh degrade 20 150 25

# Inspect or clear active kernel EW rules
bash scripts/netem_ew.sh status
bash scripts/netem_ew.sh clear
```

### Service Endpoints
| Service | URL | Notes |
| :--- | :--- | :--- |
| **Operator Tactical Map UI** | `http://localhost:8000` | Rotating quadcopter icon, HUD, waypoints, EW blackout controls |
| **Edge Companion Metrics & Health (v3)** | `http://localhost:9101/metrics` / `/healthz` | C++20 `edge-agent` SQLite WAL depth, replays, evictions, RSS & reconnects |
| **Edge gRPC/mTLS Ingest Port (v3)** | `TCP localhost:50051` | Outbound mTLS bi-di stream from `edge-agent` to `c2-core` (`GrpcEdgeAdapter`) |
| **Grafana Dashboard** | `http://localhost:3000` | Pre-provisioned 10-panel **UAV C2 Telemetry & Link-Resilience** dashboard (includes Edge SQLite Buffer Depth & Edge RSS/Reconnects; anonymous Admin enabled) |
| **Prometheus UI** | `http://localhost:9090` | Scrapes `c2-core:8000/metrics` and `edge-agent:9101/metrics` every `1s` |
| **OpenAPI / Swagger Docs** | `http://localhost:8000/docs` | Interactive REST API explorer |
| **Raw Ground Prometheus Metrics** | `http://localhost:8000/metrics` | Exposition format (`uav_*` metrics) |
| **QGroundControl v4.4 Stable (Desktop GCS)** | `TCP 127.0.0.1:5762` | Parallel MAVLink 2 link routed via `c2-core`'s `QgcMavlinkProxy` (`SERIAL2`, direct `mavlink` mode only) |

### Connecting QGroundControl (Recommended: v4.4.5 Stable)
> **Note:** Use **QGroundControl v4.4.x Stable** (not Daily v5 nightly) with `radarku/ardupilot-sitl` (ArduCopter 4.0.3). `c2-core` runs a built-in `QgcMavlinkProxy` on port `5762` that strips `MAV_PROTOCOL_CAPABILITY_FTP` / `FILE_TRANSFER_PROTOCOL` (preventing SITL's FTP thread crash), filters echoed GCS heartbeats (`sysid=255`), and enables 10Hz `MAV_DATA_STREAM_ALL` automatically.

1. Open **QGroundControl v4.4.5 Stable** → **Q** (top-left) → **Application Settings** → **Comm Links** → **Add**.
2. Set **Name**: `ArduPilot SITL`, **Type**: `TCP`, **Server Address**: `127.0.0.1`, **Port**: `5762`, check **Automatically Connect on Start**, click **OK** → **Connect**.
3. QGC and the C2 Web UI (`http://localhost:8000`) now control and observe the exact same live ArduPilot Copter and waypoints simultaneously!

### Day-to-Day Management Commands
```bash
# Check container status
docker compose ps

# Tail logs
docker compose logs -f c2-core

# Reset ArduPilot SITL (fresh 100% battery & home state)
docker compose restart sitl

# Stop all services
docker compose down
```
*(From Windows PowerShell without Docker Desktop, prefix any command with `wsl -d Ubuntu -u root -- docker compose --project-directory /mnt/c/<repo-path> ...`.)*

---

## 2. Running the Automated End-to-End Demo

While the stack is running on `http://localhost:8000`:

```bash
python scripts/run_demo_scenario.py --base-url http://localhost:8000
```

The script automatically:
1. Checks `/api/v1/health` and waits for `CONNECTED` link state.
2. Arms and commands takeoff to `30m AGL`.
3. Uploads a 3-waypoint rectangular mission and starts `AUTO` flight.
4. Triggers a **12-second EW blackout** (`POST /api/v1/ew/blackout`).
5. Verifies `LINK_LOST` (with dead-reckoning projection) → `FAILSAFE_RTL` transitions.
6. Waits for link restoration (`RECOVERED -> CONNECTED`), verifies buffered telemetry replay (`total_replayed_frames > 0`), and prints the final incident audit log.

---

## 3. Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `dockerd` fails with `iptables (nf_tables): CHAIN_ADD failed` | WSL2 kernel missing `nftables` modules | Run `update-alternatives --set iptables /usr/sbin/iptables-legacy` and `ip6tables-legacy` inside WSL2 |
| Port `8000`, `3000`, or `9090` already in use | Another local service occupies the port | Override `C2_PORT`, `GRAFANA_PORT`, or `PROMETHEUS_PORT` in `.env` |
| `sitl` takes ~15s before `CONNECTED` | ArduPilot EKF/GPS initialization on boot | Expected; `MavlinkAdapter` retries heartbeat automatically up to 60s |
| UAV won't re-arm after long idle session / `Potential Thrust Loss` in QGC | Simulated SITL battery drained (e.g. `7–10%`) | Reset SITL with `docker compose restart sitl` for a fresh 100% battery |
| QGC error: `Vehicle 1 did not respond to request for parameters` / SITL `stack overflow in thread FTP` | Older ArduCopter 4.0.3 SITL crashes on MAVLink 2 FTP (`FILE_TRANSFER_PROTOCOL`) | Handled automatically by `QgcMavlinkProxy` (`c2-core:5762`), which clears `MAV_PROTOCOL_CAPABILITY_FTP` and filters msg ID `110` |
| QGC Daily (v5) shows `Flying Auto` + `0.0 ft / 0°` and no drone on map | Nightly QGC Daily v5 has telemetry/rendering incompatibilities with ArduCopter 4.0.3 | Use **QGroundControl v4.4.5 Stable** (verified with full 3D HUD, 1,176 params, synced waypoints, and live drone marker) |
| QGC popup: `Rally Point transfer failed` | ArduCopter 4.0.3 does not support MAVLink 2 `MAV_MISSION_TYPE_RALLY` | Harmless — click **OK**; mission waypoints and flight controls work normally |
| QGC shows `System 255` instead of UAV `System 1` in MAVLink Inspector | Echoed GCS heartbeats (`sysid=255`) from `c2-core` collide with QGC's own `sysid=255` | Handled automatically by `QgcMavlinkProxy` (`if src_sys != 1: continue`) |
| Apple Silicon (`arm64`) slow/failing on `sitl` | ArduPilot SITL image is `linux/amd64` | Enable Rosetta emulation in container runtime |
| `scripts/netem_ew.sh degrade` fails with missing `sch_netem` on WSL2 | Stock WSL2 5.10 kernel omits `CONFIG_NET_SCH_NETEM` | Use `bash scripts/netem_ew.sh blackout 15` (auto-falls back to kernel `iptables DROP` on WSL2) or run `degrade` on a native Linux host |
| `edge-agent` fails to start with mTLS credential error | Dev certs not generated before launching `docker-compose.edge.yml` | Run `bash scripts/gen_dev_certs.sh certs` once before `docker compose -f docker-compose.yml -f docker-compose.edge.yml up` |
| Map tiles don't load offline | OpenStreetMap CDN requires internet | REST API (`/docs`), Grafana (`:3000`), HUD metrics, EW controls, and marker tracks still work locally |

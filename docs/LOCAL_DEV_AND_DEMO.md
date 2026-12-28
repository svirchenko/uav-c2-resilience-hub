# Local Development, Demo & Troubleshooting Guide

## 1. Windows (`C:\WORK\AI\miltech`) Quickstart

```powershell
# Clone repository into your local workspace
git clone https://github.com/svirchenko/uav-c2-resilience-hub.git C:\WORK\AI\miltech
cd C:\WORK\AI\miltech
copy .env.example .env

# Option 1: Pure Python 3.12 (fastest, no Docker required)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
$env:UAV_ADAPTER="mock"
uvicorn uav_c2.core.app:app --reload --port 8000

# Option 2: Docker Desktop (Mock mode)
docker compose -f docker-compose.mock.yml up --build

# Option 3: Docker Desktop (Full ArduPilot SITL + MAVLink UDP)
docker compose up --build
```

## 2. Running the Automated End-to-End Demo

In a second terminal while the server is running on `http://localhost:8000`:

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

## 3. Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| Port `8000` already in use | Another local service occupies port 8000 | Set `C2_PORT=8080` in `.env` or run `--port 8080` |
| Apple Silicon (`arm64`) slow/failing on `sitl` | ArduPilot SITL image is `linux/amd64` | Use `docker compose -f docker-compose.mock.yml up` or enable Rosetta in Docker Desktop |
| `sitl` takes ~15s before `CONNECTED` | ArduPilot EKF/GPS initialization on boot | Expected; `MavlinkAdapter` retries heartbeat automatically up to 60s |
| Map tiles don't load offline | OpenStreetMap CDN requires internet | REST API (`/docs`), HUD metrics, EW controls, and marker tracks still work locally |

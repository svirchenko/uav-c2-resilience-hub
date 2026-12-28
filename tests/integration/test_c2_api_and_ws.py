"""Integration tests covering FastAPI REST API, WebSocket stream, Prometheus metrics, and UI."""

import asyncio

from fastapi.testclient import TestClient

from uav_c2.config import Settings
from uav_c2.core.app import create_app


def _test_settings() -> Settings:
    return Settings(
        uav_adapter="mock",
        db_path=":memory:",
        telemetry_hz=20,
        link_degraded_age_s=0.4,
        link_lost_age_s=0.8,
        link_failsafe_rtl_age_s=1.5,
    )


def test_health_state_commands_and_metrics() -> None:
    app = create_app(settings=_test_settings(), watchdog_interval_s=0.1)
    with TestClient(app) as client:
        # Wait briefly for initial telemetry ticks
        for _ in range(20):
            st = client.get("/api/v1/uav/state").json()
            if st["link_state"] == "CONNECTED" and st["last_telemetry"] is not None:
                break
            asyncio.run(asyncio.sleep(0.05))

        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["adapter"] == "mock_sitl"

        takeoff = client.post("/api/v1/uav/takeoff", json={"alt_m": 25.0})
        assert takeoff.status_code == 200
        assert takeoff.json()["accepted"] is True

        mission = client.post(
            "/api/v1/uav/mission",
            json={
                "waypoints": [
                    {"lat": 50.4510, "lon": 30.5240, "alt_m": 25.0, "speed_ms": 12.0},
                    {"lat": 50.4515, "lon": 30.5230, "alt_m": 30.0, "speed_ms": 12.0},
                ]
            },
        )
        assert mission.status_code == 200
        assert mission.json()["accepted"] is True

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "uav_link_state" in metrics.text
        assert "uav_packets_received_total" in metrics.text

        index = client.get("/")
        assert index.status_code == 200
        assert "UAV C2 Telemetry" in index.text


def test_websocket_streams_live_telemetry() -> None:
    app = create_app(settings=_test_settings(), watchdog_interval_s=0.1)
    with TestClient(app) as client, client.websocket_connect("/ws/telemetry") as ws:
        msg = ws.receive_json()
        assert msg["type"] in ("snapshot", "telemetry", "link_transition")
        assert "snapshot" in msg
        assert msg["snapshot"]["uav_id"] == "uav-alpha-01"

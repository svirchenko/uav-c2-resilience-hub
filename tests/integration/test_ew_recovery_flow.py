"""End-to-end integration test verifying EW blackout -> LINK_LOST -> FAILSAFE_RTL -> replay."""

import time

from fastapi.testclient import TestClient

from uav_c2.config import Settings
from uav_c2.core.app import create_app


def test_ew_blackout_triggers_failsafe_and_reconciles_buffered_telemetry() -> None:
    settings = Settings(
        uav_adapter="mock",
        db_path=":memory:",
        telemetry_hz=20,
        link_degraded_age_s=0.3,
        link_lost_age_s=0.6,
        link_failsafe_rtl_age_s=1.1,
        geofence_max_radius_m=3000.0,
    )
    app = create_app(settings=settings, watchdog_interval_s=0.08)

    with TestClient(app) as client:
        # Wait for CONNECTED
        for _ in range(30):
            if client.get("/api/v1/uav/state").json()["link_state"] == "CONNECTED":
                break
            time.sleep(0.05)

        assert client.get("/api/v1/readyz").status_code == 200
        assert client.post("/api/v1/uav/takeoff", json={"alt_m": 20.0}).json()["accepted"] is True

        # Geofence safety envelope must reject out-of-range waypoint
        bad_mission = client.post(
            "/api/v1/uav/mission",
            json={"waypoints": [{"lat": 50.65, "lon": 30.52, "alt_m": 30.0}]},
        ).json()
        assert bad_mission["accepted"] is False
        assert "geofence" in bad_mission["detail"].lower()

        time.sleep(0.35)

        # Trigger 1.7s EW blackout (exceeds 0.6s LINK_LOST and 1.1s FAILSAFE_RTL)
        client.post("/api/v1/ew/blackout", json={"duration_s": 1.7})

        # Commands during blackout must be rejected safely
        blocked = client.post("/api/v1/uav/rtl").json()
        assert blocked["accepted"] is False

        saw_failsafe_rtl = False
        for _ in range(45):
            snap = client.get("/api/v1/uav/state").json()
            if snap["link_state"] == "FAILSAFE_RTL":
                saw_failsafe_rtl = True
                assert snap["dead_reckoning"] is not None
                assert snap["dead_reckoning"]["cep_radius_m"] > 0.0
            if (
                saw_failsafe_rtl
                and snap["link_state"] == "CONNECTED"
                and snap["total_replayed_frames"] > 0
            ):
                break
            time.sleep(0.08)

        final_snap = client.get("/api/v1/uav/state").json()
        assert saw_failsafe_rtl is True
        assert final_snap["link_state"] == "CONNECTED"
        assert final_snap["total_replayed_frames"] > 0
        assert final_snap["edge_buffer_depth"] == 0

        incidents_resp = client.get("/api/v1/incidents?limit=20").json()
        states = {inc["to_state"] for inc in incidents_resp["incidents"]}
        assert "LINK_LOST" in states
        assert "FAILSAFE_RTL" in states
        assert "RECOVERED" in states
        assert incidents_resp["total_telemetry_persisted"] > final_snap["total_replayed_frames"]

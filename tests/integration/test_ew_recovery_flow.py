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
        link_lost_age_s=0.7,
        link_failsafe_rtl_age_s=1.4,
    )
    app = create_app(settings=settings, watchdog_interval_s=0.1)

    with TestClient(app) as client:
        # Wait for CONNECTED
        for _ in range(30):
            if client.get("/api/v1/uav/state").json()["link_state"] == "CONNECTED":
                break
            time.sleep(0.05)

        assert client.post("/api/v1/uav/takeoff", json={"alt_m": 20.0}).json()["accepted"] is True
        time.sleep(0.4)

        # Trigger 1.8s EW blackout (exceeds 0.7s LINK_LOST and 1.4s FAILSAFE_RTL)
        client.post("/api/v1/ew/blackout", json={"duration_s": 1.8})

        # Commands during blackout must be rejected safely
        blocked = client.post("/api/v1/uav/rtl").json()
        assert blocked["accepted"] is False

        saw_lost_or_rtl = False
        for _ in range(40):
            snap = client.get("/api/v1/uav/state").json()
            if snap["link_state"] in ("LINK_LOST", "FAILSAFE_RTL"):
                saw_lost_or_rtl = True
                assert snap["dead_reckoning"] is not None
            if (
                saw_lost_or_rtl
                and snap["link_state"] == "CONNECTED"
                and snap["total_replayed_frames"] > 0
            ):
                break
            time.sleep(0.1)

        final_snap = client.get("/api/v1/uav/state").json()
        assert saw_lost_or_rtl is True
        assert final_snap["link_state"] == "CONNECTED"
        assert final_snap["total_replayed_frames"] > 0
        assert final_snap["edge_buffer_depth"] == 0

        incidents_resp = client.get("/api/v1/incidents?limit=20").json()
        states = {inc["to_state"] for inc in incidents_resp["incidents"]}
        assert "LINK_LOST" in states
        assert "RECOVERED" in states
        assert incidents_resp["total_telemetry_persisted"] > final_snap["total_replayed_frames"]

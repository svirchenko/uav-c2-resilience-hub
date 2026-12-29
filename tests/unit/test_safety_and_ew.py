"""Unit tests for SafetyEnvelope, Gilbert-Elliott EW burst model, CEP DR, and RBAC auth."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from uav_c2.config import Settings
from uav_c2.core.app import create_app
from uav_c2.domain.link_fsm import LinkStateMachine, LinkThresholds
from uav_c2.domain.models import FaultProfile, LinkState, MissionWaypoint, TelemetryFrame
from uav_c2.domain.safety import SafetyEnvelope
from uav_c2.gateway.fault_injector import EwFaultInjector


def test_safety_envelope_validates_geofence_altitude_and_speed() -> None:
    env = SafetyEnvelope(
        home_lat=50.4501,
        home_lon=30.5234,
        max_radius_m=2000.0,
        min_alt_m=5.0,
        max_alt_m=120.0,
        max_speed_ms=20.0,
    )
    assert env.validate_takeoff(30.0) is None
    assert env.validate_takeoff(200.0) is not None

    valid_wp = MissionWaypoint(lat=50.4550, lon=30.5280, alt_m=50.0, speed_ms=12.0)
    assert env.validate_mission([valid_wp]) is None

    # ~11 km north -> breaches 2km geofence
    far_wp = MissionWaypoint(lat=50.5501, lon=30.5234, alt_m=50.0, speed_ms=12.0)
    err = env.validate_mission([far_wp])
    assert err is not None and "geofence" in err

    high_wp = MissionWaypoint(lat=50.4550, lon=30.5280, alt_m=200.0, speed_ms=12.0)
    assert env.validate_mission([high_wp]) is not None

    fast_wp = MissionWaypoint(lat=50.4550, lon=30.5280, alt_m=50.0, speed_ms=28.0)
    assert env.validate_mission([fast_wp]) is not None


def test_gilbert_elliott_burst_loss_is_deterministic_with_seed() -> None:
    profile = FaultProfile(
        packet_loss_pct=2.0,
        burst_enter_prob=0.25,
        burst_exit_prob=0.20,
        burst_loss_pct=95.0,
    )
    ew1 = EwFaultInjector(seed=1337)
    ew2 = EwFaultInjector(seed=1337)
    ew1.set_profile(profile)
    ew2.set_profile(profile)

    t0 = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    seq1 = [ew1.should_drop(t0) for _ in range(100)]
    seq2 = [ew2.should_drop(t0) for _ in range(100)]
    assert seq1 == seq2
    assert 10 < sum(seq1) < 95


def test_dead_reckoning_cep_and_failsafe_rtl_home_vector() -> None:
    t0 = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    # UAV is north of home, heading north at 10 m/s
    frame = TelemetryFrame(
        seq_id=10,
        timestamp_utc=t0,
        uav_id="uav-alpha-01",
        lat=50.4601,
        lon=30.5234,
        alt_rel_m=30.0,
        groundspeed_ms=10.0,
        heading_deg=0.0,
        battery_pct=90.0,
        flight_mode="AUTO",
        armed=True,
    )
    # 5s elapsed -> COURSE_HOLD moving north, CEP > base
    dr_lost = LinkStateMachine.predict_dead_reckoning(
        frame,
        t0 + timedelta(seconds=5),
        home_lat=50.4501,
        home_lon=30.5234,
        failsafe_rtl_active=False,
    )
    assert dr_lost.mode_assumption == "COURSE_HOLD"
    assert dr_lost.lat > frame.lat
    assert dr_lost.cep_radius_m > 5.0

    # 20s elapsed with FAILSAFE_RTL active -> turns southward toward home (bearing ~180°)
    dr_rtl = LinkStateMachine.predict_dead_reckoning(
        frame,
        t0 + timedelta(seconds=20),
        home_lat=50.4501,
        home_lon=30.5234,
        failsafe_rtl_active=True,
        failsafe_trigger_age_s=10.0,
    )
    assert dr_rtl.mode_assumption == "FAILSAFE_RTL_HOME_VECTOR"
    assert 170.0 <= dr_rtl.heading_deg <= 190.0
    assert dr_rtl.cep_radius_m > dr_lost.cep_radius_m


def test_fsm_mark_reconciled_returns_degraded_if_link_still_impaired() -> None:
    t0 = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    fsm = LinkStateMachine("uav-1", LinkThresholds(lost_age_s=3.0))
    fsm.record_frame(t0)
    fsm.evaluate_timeout(t0 + timedelta(seconds=4.0))
    assert fsm.state == LinkState.LINK_LOST
    fsm.record_frame(t0 + timedelta(seconds=5.0), rtt_ms=650.0, loss_pct=25.0)
    assert fsm.state == LinkState.RECOVERED
    tr = fsm.mark_reconciled(t0 + timedelta(seconds=5.1), replayed_count=5)
    assert tr is not None
    assert tr.to_state == LinkState.DEGRADED


def test_rbac_api_keys_enforce_roles() -> None:
    settings = Settings(
        uav_adapter="mock",
        db_path=":memory:",
        c2_api_keys="op-secret:operator,ro-secret:observer,ew-secret:ew_sim",
    )
    app = create_app(settings=settings, watchdog_interval_s=0.2)
    with TestClient(app) as client:
        # Health stays public for k8s/docker probes
        assert client.get("/api/v1/health").status_code == 200
        # Missing key -> 401
        assert client.get("/api/v1/uav/state").status_code == 401
        # Invalid key -> 401
        assert client.get("/api/v1/uav/state", headers={"X-API-Key": "wrong"}).status_code == 401
        # Observer can read state, but cannot command takeoff or inject EW faults
        ro_resp = client.get("/api/v1/uav/state", headers={"X-API-Key": "ro-secret"})
        assert ro_resp.status_code == 200
        assert (
            client.post(
                "/api/v1/uav/takeoff",
                json={"alt_m": 25.0},
                headers={"X-API-Key": "ro-secret"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/ew/blackout",
                json={"duration_s": 5.0},
                headers={"X-API-Key": "ro-secret"},
            ).status_code
            == 403
        )
        # EW simulator role can trigger blackout, but cannot command takeoff
        assert (
            client.post(
                "/api/v1/ew/blackout",
                json={"duration_s": 2.0},
                headers={"X-API-Key": "ew-secret"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/uav/takeoff",
                json={"alt_m": 25.0},
                headers={"X-API-Key": "ew-secret"},
            ).status_code
            == 403
        )

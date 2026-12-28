"""Exhaustive deterministic unit tests for LinkStateMachine."""

from datetime import UTC, datetime, timedelta

from uav_c2.domain.link_fsm import LinkStateMachine, LinkThresholds
from uav_c2.domain.models import LinkState, TelemetryFrame


def _frame(ts: datetime, speed: float = 10.0, heading: float = 0.0) -> TelemetryFrame:
    return TelemetryFrame(
        seq_id=1,
        timestamp_utc=ts,
        uav_id="uav-test",
        lat=50.4501,
        lon=30.5234,
        alt_rel_m=30.0,
        groundspeed_ms=speed,
        heading_deg=heading,
        battery_pct=95.0,
        flight_mode="AUTO",
        armed=True,
    )


def test_initial_connection_and_healthy_steady_state() -> None:
    t0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
    fsm = LinkStateMachine("uav-test")
    assert fsm.state == LinkState.DISCONNECTED

    tr = fsm.record_frame(t0, rtt_ms=20.0, loss_pct=0.0)
    assert tr is not None
    assert tr.from_state == LinkState.DISCONNECTED
    assert tr.to_state == LinkState.CONNECTED
    assert fsm.state == LinkState.CONNECTED

    # Healthy subsequent frames produce no transitions
    assert fsm.record_frame(t0 + timedelta(milliseconds=100), rtt_ms=15.0, loss_pct=0.0) is None
    assert fsm.state == LinkState.CONNECTED


def test_degraded_on_loss_and_hysteresis_recovery() -> None:
    t0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
    fsm = LinkStateMachine("uav-test", LinkThresholds(recovery_streak_required=3))
    fsm.record_frame(t0, rtt_ms=10.0, loss_pct=0.0)

    # Loss >= 15% degrades link
    tr = fsm.record_frame(t0 + timedelta(milliseconds=200), rtt_ms=50.0, loss_pct=20.0)
    assert tr is not None and tr.to_state == LinkState.DEGRADED

    # 2 healthy frames are not enough (hysteresis = 3)
    assert fsm.record_frame(t0 + timedelta(milliseconds=400), rtt_ms=20.0, loss_pct=2.0) is None
    assert fsm.record_frame(t0 + timedelta(milliseconds=600), rtt_ms=20.0, loss_pct=2.0) is None
    assert fsm.state == LinkState.DEGRADED

    # 3rd consecutive healthy frame restores CONNECTED
    tr_ok = fsm.record_frame(t0 + timedelta(milliseconds=800), rtt_ms=20.0, loss_pct=1.0)
    assert tr_ok is not None and tr_ok.to_state == LinkState.CONNECTED


def test_timeout_progression_to_link_lost_failsafe_rtl_and_recovery() -> None:
    t0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
    fsm = LinkStateMachine("uav-test")
    fsm.record_frame(t0)

    # 1.6s silence -> DEGRADED
    tr_deg = fsm.evaluate_timeout(t0 + timedelta(seconds=1.6))
    assert tr_deg is not None and tr_deg.to_state == LinkState.DEGRADED

    # 3.6s silence -> LINK_LOST
    tr_lost = fsm.evaluate_timeout(t0 + timedelta(seconds=3.6))
    assert tr_lost is not None and tr_lost.to_state == LinkState.LINK_LOST

    # 10.1s silence -> FAILSAFE_RTL
    tr_rtl = fsm.evaluate_timeout(t0 + timedelta(seconds=10.1))
    assert tr_rtl is not None and tr_rtl.to_state == LinkState.FAILSAFE_RTL

    # Frame arrives at 12.0s -> RECOVERED -> mark_reconciled -> CONNECTED
    tr_rec = fsm.record_frame(t0 + timedelta(seconds=12.0), rtt_ms=30.0, loss_pct=0.0)
    assert tr_rec is not None and tr_rec.to_state == LinkState.RECOVERED

    tr_done = fsm.mark_reconciled(t0 + timedelta(seconds=12.1), replayed_count=42)
    assert tr_done is not None and tr_done.to_state == LinkState.CONNECTED
    assert "42" in tr_done.reason


def test_dead_reckoning_projects_northward_motion() -> None:
    t0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
    frame = _frame(t0, speed=15.0, heading=0.0)  # Due North at 15 m/s
    dr = LinkStateMachine.predict_dead_reckoning(frame, t0 + timedelta(seconds=10.0))

    assert dr.lat > frame.lat
    assert abs(dr.lon - frame.lon) < 1e-5
    assert dr.elapsed_s == 10.0

"""Unit tests for deterministic EwFaultInjector behavior."""

from datetime import UTC, datetime, timedelta

from uav_c2.domain.models import FaultProfile
from uav_c2.gateway.fault_injector import EwFaultInjector


def test_timed_blackout_drops_all_and_auto_expires() -> None:
    t0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
    ew = EwFaultInjector(seed=42)
    ew.trigger_blackout(duration_s=10.0, now=t0)

    assert ew.should_drop(t0 + timedelta(seconds=5.0)) is True
    assert ew.should_drop(t0 + timedelta(seconds=10.0)) is False
    assert ew.current_profile(t0 + timedelta(seconds=10.1)).blackout is False


def test_seeded_packet_loss_and_latency_jitter() -> None:
    ew = EwFaultInjector(seed=12345)
    ew.set_profile(FaultProfile(packet_loss_pct=50.0, latency_ms=200, jitter_ms=50))

    drops = [ew.should_drop() for _ in range(200)]
    drop_rate = sum(drops) / len(drops)
    assert 0.35 <= drop_rate <= 0.65

    delays = [ew.compute_delay_s() for _ in range(50)]
    assert all(0.15 <= d <= 0.25 for d in delays)

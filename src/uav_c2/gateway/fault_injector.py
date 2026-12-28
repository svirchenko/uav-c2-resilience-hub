"""Programmable Electronic Warfare (EW) link impairment simulator."""

import random
from datetime import UTC, datetime, timedelta

from uav_c2.domain.models import FaultProfile


class EwFaultInjector:
    """Simulates RF packet loss, latency, jitter, and timed EW blackouts.

    Accepts an optional RNG ``seed`` so unit and integration tests can reproduce
    packet-loss sequences deterministically.
    """

    def __init__(self, seed: int | None = None) -> None:
        self._profile: FaultProfile = FaultProfile()
        self._rng = random.Random(seed)

    def current_profile(self, now: datetime | None = None) -> FaultProfile:
        """Return active profile, auto-clearing expired timed blackouts/faults."""
        check_time = now or datetime.now(UTC)
        if self._profile.expires_at is not None and check_time >= self._profile.expires_at:
            self._profile = FaultProfile()
        return self._profile

    def set_profile(self, profile: FaultProfile) -> FaultProfile:
        self._profile = profile
        return self._profile

    def trigger_blackout(
        self,
        duration_s: float,
        now: datetime | None = None,
    ) -> FaultProfile:
        start = now or datetime.now(UTC)
        self._profile = FaultProfile(
            packet_loss_pct=100.0,
            latency_ms=0,
            jitter_ms=0,
            blackout=True,
            expires_at=start + timedelta(seconds=duration_s),
        )
        return self._profile

    def clear(self) -> FaultProfile:
        self._profile = FaultProfile()
        return self._profile

    def should_drop(self, now: datetime | None = None) -> bool:
        """Return True if the current telemetry/command packet should be dropped."""
        prof = self.current_profile(now)
        if prof.blackout or prof.packet_loss_pct >= 100.0:
            return True
        if prof.packet_loss_pct <= 0.0:
            return False
        return (self._rng.random() * 100.0) < prof.packet_loss_pct

    def compute_delay_s(self, now: datetime | None = None) -> float:
        """Return simulated one-way latency + uniform jitter in seconds."""
        prof = self.current_profile(now)
        if prof.latency_ms <= 0 and prof.jitter_ms <= 0:
            return 0.0
        jitter = self._rng.uniform(-prof.jitter_ms, prof.jitter_ms) if prof.jitter_ms > 0 else 0.0
        delay_ms = max(0.0, prof.latency_ms + jitter)
        return delay_ms / 1000.0

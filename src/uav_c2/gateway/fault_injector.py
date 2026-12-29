"""Programmable Electronic Warfare (EW) link impairment simulator.

Supports both independent Bernoulli packet loss and a 2-state Gilbert-Elliott
Markov burst-loss channel (GOOD <-> BAD) to model correlated RF jamming bursts.
"""

import random
from datetime import UTC, datetime, timedelta

from uav_c2.domain.models import FaultProfile


class EwFaultInjector:
    """Simulates RF packet loss, Markov burst jamming, latency/jitter, and blackouts.

    Accepts an optional RNG ``seed`` so unit and integration tests can reproduce
    packet-loss sequences deterministically.
    """

    def __init__(self, seed: int | None = None) -> None:
        self._profile: FaultProfile = FaultProfile()
        self._rng = random.Random(seed)
        self._in_burst_state: bool = False

    @property
    def in_burst_state(self) -> bool:
        """True when the Gilbert-Elliott Markov channel is currently in BAD/jammed state."""
        return self._in_burst_state

    def current_profile(self, now: datetime | None = None) -> FaultProfile:
        """Return active profile, auto-clearing expired timed blackouts/faults."""
        check_time = now or datetime.now(UTC)
        if self._profile.expires_at is not None and check_time >= self._profile.expires_at:
            self._profile = FaultProfile()
            self._in_burst_state = False
        return self._profile

    def set_profile(self, profile: FaultProfile) -> FaultProfile:
        self._profile = profile
        if profile.burst_enter_prob <= 0.0:
            self._in_burst_state = False
        return self._profile

    def trigger_blackout(
        self,
        duration_s: float,
        now: datetime | None = None,
    ) -> FaultProfile:
        start = now or datetime.now(UTC)
        self._in_burst_state = False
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
        self._in_burst_state = False
        return self._profile

    def is_blackout(self, now: datetime | None = None) -> bool:
        prof = self.current_profile(now)
        return prof.blackout or prof.packet_loss_pct >= 100.0

    def should_drop(self, now: datetime | None = None) -> bool:
        """Return True if the current telemetry/command packet should be dropped."""
        prof = self.current_profile(now)
        if prof.blackout or prof.packet_loss_pct >= 100.0:
            return True

        # 2-state Gilbert-Elliott Markov channel when burst_enter_prob > 0
        if prof.burst_enter_prob > 0.0:
            if self._in_burst_state:
                if self._rng.random() < prof.burst_exit_prob:
                    self._in_burst_state = False
            elif self._rng.random() < prof.burst_enter_prob:
                self._in_burst_state = True
            effective_loss = prof.burst_loss_pct if self._in_burst_state else prof.packet_loss_pct
            if effective_loss <= 0.0:
                return False
            return (self._rng.random() * 100.0) < effective_loss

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

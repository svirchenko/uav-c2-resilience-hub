"""Deterministic Link-Resilience Finite State Machine with hysteresis & dead-reckoning."""

import math
from dataclasses import dataclass
from datetime import datetime

from uav_c2.domain.models import (
    DeadReckoningPoint,
    LinkState,
    StateTransition,
    TelemetryFrame,
)

EARTH_RADIUS_M = 6_371_000.0


@dataclass(frozen=True)
class LinkThresholds:
    """Configurable thresholds controlling LinkStateMachine transitions."""

    degraded_age_s: float = 1.5
    lost_age_s: float = 3.5
    failsafe_rtl_age_s: float = 10.0
    degraded_loss_pct: float = 15.0
    healthy_loss_pct: float = 5.0
    degraded_rtt_ms: float = 400.0
    healthy_age_s: float = 1.0
    recovery_streak_required: int = 3


class LinkStateMachine:
    """Pure, clock-injected FSM tracking UAV radio link health under EW impairment.

    All time-dependent methods accept an explicit ``now: datetime`` parameter so
    state transitions are 100% deterministic in unit tests and replay analysis.
    """

    def __init__(
        self,
        uav_id: str,
        thresholds: LinkThresholds | None = None,
    ) -> None:
        self._uav_id = uav_id
        self._thresholds = thresholds or LinkThresholds()
        self._state: LinkState = LinkState.DISCONNECTED
        self._last_seen_at: datetime | None = None
        self._lost_since: datetime | None = None
        self._healthy_streak: int = 0
        self._last_loss_pct: float = 0.0

    @property
    def state(self) -> LinkState:
        return self._state

    @property
    def last_seen_at(self) -> datetime | None:
        return self._last_seen_at

    def heartbeat_age_s(self, now: datetime) -> float | None:
        if self._last_seen_at is None:
            return None
        return max(0.0, (now - self._last_seen_at).total_seconds())

    def record_frame(
        self,
        now: datetime,
        rtt_ms: float = 0.0,
        loss_pct: float = 0.0,
    ) -> StateTransition | None:
        """Process a newly arrived telemetry frame/heartbeat and return any transition."""
        age_before = self.heartbeat_age_s(now) or 0.0
        self._last_seen_at = now
        self._last_loss_pct = loss_pct

        is_degraded_signal = (
            loss_pct >= self._thresholds.degraded_loss_pct
            or rtt_ms > self._thresholds.degraded_rtt_ms
        )
        is_healthy_signal = (
            loss_pct < self._thresholds.healthy_loss_pct
            and rtt_ms <= self._thresholds.degraded_rtt_ms
        )

        if self._state == LinkState.DISCONNECTED:
            self._healthy_streak = 1 if is_healthy_signal else 0
            target = LinkState.DEGRADED if is_degraded_signal else LinkState.CONNECTED
            reason = (
                f"Initial heartbeat with degraded link (loss={loss_pct:.1f}%, rtt={rtt_ms:.0f}ms)"
                if target == LinkState.DEGRADED
                else "Initial UAV heartbeat received"
            )
            return self._transition(target, reason, now, age_before, loss_pct)

        if self._state in (LinkState.LINK_LOST, LinkState.FAILSAFE_RTL):
            self._lost_since = None
            self._healthy_streak = 1 if is_healthy_signal else 0
            return self._transition(
                LinkState.RECOVERED,
                f"Heartbeat restored after {age_before:.1f}s blackout; reconciling telemetry",
                now,
                age_before,
                loss_pct,
            )

        if self._state == LinkState.CONNECTED:
            if is_degraded_signal:
                self._healthy_streak = 0
                return self._transition(
                    LinkState.DEGRADED,
                    f"Link quality degraded (loss={loss_pct:.1f}%, rtt={rtt_ms:.0f}ms)",
                    now,
                    age_before,
                    loss_pct,
                )
            return None

        if self._state == LinkState.DEGRADED:
            if is_healthy_signal and age_before <= self._thresholds.healthy_age_s:
                self._healthy_streak += 1
                if self._healthy_streak >= self._thresholds.recovery_streak_required:
                    self._healthy_streak = 0
                    streak_req = self._thresholds.recovery_streak_required
                    return self._transition(
                        LinkState.CONNECTED,
                        f"Link stabilized ({streak_req} consecutive healthy ticks)",
                        now,
                        age_before,
                        loss_pct,
                    )
            else:
                self._healthy_streak = 0
            return None

        # RECOVERED stays until mark_reconciled() is called (or timeout drops it)
        return None

    def mark_reconciled(self, now: datetime, replayed_count: int = 0) -> StateTransition | None:
        """Complete transition from RECOVERED -> CONNECTED once buffered telemetry is persisted."""
        if self._state != LinkState.RECOVERED:
            return None
        age = self.heartbeat_age_s(now) or 0.0
        return self._transition(
            LinkState.CONNECTED,
            f"Telemetry reconciliation complete ({replayed_count} buffered frames synced)",
            now,
            age,
            self._last_loss_pct,
        )

    def evaluate_timeout(self, now: datetime) -> StateTransition | None:
        """Evaluate heartbeat staleness on periodic watchdog ticks."""
        age = self.heartbeat_age_s(now)
        if age is None or self._state == LinkState.DISCONNECTED:
            return None

        if self._state in (LinkState.CONNECTED, LinkState.DEGRADED, LinkState.RECOVERED):
            if age >= self._thresholds.lost_age_s:
                self._lost_since = self._last_seen_at or now
                self._healthy_streak = 0
                lost_lim = self._thresholds.lost_age_s
                return self._transition(
                    LinkState.LINK_LOST,
                    f"Heartbeat timeout exceeded ({age:.1f}s >= {lost_lim:.1f}s)",
                    now,
                    age,
                    100.0,
                )
            if self._state == LinkState.CONNECTED and age >= self._thresholds.degraded_age_s:
                self._healthy_streak = 0
                return self._transition(
                    LinkState.DEGRADED,
                    f"Heartbeat delayed ({age:.1f}s >= {self._thresholds.degraded_age_s:.1f}s)",
                    now,
                    age,
                    self._last_loss_pct,
                )
            return None

        if self._state == LinkState.LINK_LOST and age >= self._thresholds.failsafe_rtl_age_s:
            return self._transition(
                LinkState.FAILSAFE_RTL,
                f"Blackout duration reached {age:.1f}s; UAV autonomous RTL failsafe assumed active",
                now,
                age,
                100.0,
            )

        return None

    @staticmethod
    def predict_dead_reckoning(
        last_frame: TelemetryFrame,
        now: datetime,
        max_projection_s: float = 30.0,
    ) -> DeadReckoningPoint:
        """Project estimated UAV position using last known groundspeed and heading."""
        elapsed_s = min(
            max(0.0, (now - last_frame.timestamp_utc).total_seconds()),
            max_projection_s,
        )
        distance_m = last_frame.groundspeed_ms * elapsed_s
        if distance_m <= 0.0:
            return DeadReckoningPoint(
                lat=last_frame.lat,
                lon=last_frame.lon,
                elapsed_s=round(elapsed_s, 2),
                heading_deg=last_frame.heading_deg,
                groundspeed_ms=last_frame.groundspeed_ms,
            )

        bearing_rad = math.radians(last_frame.heading_deg)
        lat1 = math.radians(last_frame.lat)
        lon1 = math.radians(last_frame.lon)
        angular_dist = distance_m / EARTH_RADIUS_M

        lat2 = math.asin(
            math.sin(lat1) * math.cos(angular_dist)
            + math.cos(lat1) * math.sin(angular_dist) * math.cos(bearing_rad)
        )
        lon2 = lon1 + math.atan2(
            math.sin(bearing_rad) * math.sin(angular_dist) * math.cos(lat1),
            math.cos(angular_dist) - math.sin(lat1) * math.sin(lat2),
        )
        return DeadReckoningPoint(
            lat=round(math.degrees(lat2), 6),
            lon=round(math.degrees(lon2), 6),
            elapsed_s=round(elapsed_s, 2),
            heading_deg=last_frame.heading_deg,
            groundspeed_ms=last_frame.groundspeed_ms,
        )

    def _transition(
        self,
        to_state: LinkState,
        reason: str,
        now: datetime,
        heartbeat_age_s: float,
        packet_loss_pct: float,
    ) -> StateTransition:
        prev = self._state
        self._state = to_state
        return StateTransition(
            uav_id=self._uav_id,
            from_state=prev,
            to_state=to_state,
            reason=reason,
            occurred_at=now,
            heartbeat_age_s=round(heartbeat_age_s, 2),
            packet_loss_pct=round(packet_loss_pct, 1),
        )

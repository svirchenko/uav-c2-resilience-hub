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
from uav_c2.domain.safety import haversine_distance_m, initial_bearing_deg

EARTH_RADIUS_M = 6_371_000.0
CEP_GROWTH_M_PER_S = 1.5
CEP_BASE_M = 5.0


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
        self._healthy_streak: int = 0
        self._last_loss_pct: float = 0.0
        self._last_rtt_ms: float = 0.0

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
        self._last_rtt_ms = rtt_ms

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

        return None

    def mark_reconciled(
        self,
        now: datetime,
        replayed_count: int = 0,
        post_recovery_rtt_ms: float | None = None,
        post_recovery_loss_pct: float | None = None,
    ) -> StateTransition | None:
        """Complete transition out of RECOVERED once buffered telemetry is persisted.

        If post-recovery RTT or loss is still above degraded thresholds, transitions
        into DEGRADED rather than prematurely reporting CONNECTED.
        """
        if self._state != LinkState.RECOVERED:
            return None
        age = self.heartbeat_age_s(now) or 0.0
        rtt = self._last_rtt_ms if post_recovery_rtt_ms is None else post_recovery_rtt_ms
        loss = self._last_loss_pct if post_recovery_loss_pct is None else post_recovery_loss_pct
        still_degraded = (
            loss >= self._thresholds.degraded_loss_pct
            or rtt > self._thresholds.degraded_rtt_ms
        )
        if still_degraded:
            self._healthy_streak = 0
            return self._transition(
                LinkState.DEGRADED,
                (
                    f"Telemetry synced ({replayed_count} frames) but link remains degraded "
                    f"(loss={loss:.1f}%, rtt={rtt:.0f}ms)"
                ),
                now,
                age,
                loss,
            )
        return self._transition(
            LinkState.CONNECTED,
            f"Telemetry reconciliation complete ({replayed_count} buffered frames synced)",
            now,
            age,
            loss,
        )

    def evaluate_timeout(self, now: datetime) -> StateTransition | None:
        """Evaluate heartbeat staleness on periodic watchdog ticks."""
        age = self.heartbeat_age_s(now)
        if age is None or self._state == LinkState.DISCONNECTED:
            return None

        if self._state in (LinkState.CONNECTED, LinkState.DEGRADED, LinkState.RECOVERED):
            if age >= self._thresholds.lost_age_s:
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
        home_lat: float | None = None,
        home_lon: float | None = None,
        failsafe_rtl_active: bool = False,
        failsafe_trigger_age_s: float = 10.0,
    ) -> DeadReckoningPoint:
        """Project estimated UAV position and growing CEP uncertainty ring.

        During LINK_LOST, projects along last known heading & groundspeed (COURSE_HOLD).
        When ``failsafe_rtl_active`` is True and home coordinates are provided, bends the
        projected vector toward home for the time elapsed past ``failsafe_trigger_age_s``.
        """
        elapsed_s = min(
            max(0.0, (now - last_frame.timestamp_utc).total_seconds()),
            max_projection_s,
        )
        cep_radius_m = round(CEP_BASE_M + elapsed_s * CEP_GROWTH_M_PER_S, 1)

        if (
            failsafe_rtl_active
            and home_lat is not None
            and home_lon is not None
            and elapsed_s > failsafe_trigger_age_s
        ):
            # Step 1: Course-hold until failsafe trigger
            p_turn = _project_point(
                last_frame.lat,
                last_frame.lon,
                last_frame.heading_deg,
                last_frame.groundspeed_ms * failsafe_trigger_age_s,
            )
            # Step 2: Project along home vector at nominal RTL speed (min 5 m/s if airborne)
            rtl_speed = max(last_frame.groundspeed_ms, 5.0 if last_frame.alt_rel_m > 2.0 else 0.0)
            rtl_elapsed = elapsed_s - failsafe_trigger_age_s
            dist_to_home = haversine_distance_m(p_turn[0], p_turn[1], home_lat, home_lon)
            rtl_dist = min(dist_to_home, rtl_speed * rtl_elapsed)
            bearing_home = initial_bearing_deg(p_turn[0], p_turn[1], home_lat, home_lon)
            lat2, lon2 = _project_point(p_turn[0], p_turn[1], bearing_home, rtl_dist)
            return DeadReckoningPoint(
                lat=round(lat2, 6),
                lon=round(lon2, 6),
                elapsed_s=round(elapsed_s, 2),
                heading_deg=round(bearing_home, 1),
                groundspeed_ms=round(rtl_speed, 2),
                cep_radius_m=cep_radius_m,
                mode_assumption="FAILSAFE_RTL_HOME_VECTOR",
            )

        distance_m = last_frame.groundspeed_ms * elapsed_s
        if distance_m <= 0.0:
            return DeadReckoningPoint(
                lat=last_frame.lat,
                lon=last_frame.lon,
                elapsed_s=round(elapsed_s, 2),
                heading_deg=last_frame.heading_deg,
                groundspeed_ms=last_frame.groundspeed_ms,
                cep_radius_m=cep_radius_m,
                mode_assumption="COURSE_HOLD",
            )

        lat2, lon2 = _project_point(
            last_frame.lat,
            last_frame.lon,
            last_frame.heading_deg,
            distance_m,
        )
        return DeadReckoningPoint(
            lat=round(lat2, 6),
            lon=round(lon2, 6),
            elapsed_s=round(elapsed_s, 2),
            heading_deg=last_frame.heading_deg,
            groundspeed_ms=last_frame.groundspeed_ms,
            cep_radius_m=cep_radius_m,
            mode_assumption="COURSE_HOLD",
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


def _project_point(
    lat_deg: float,
    lon_deg: float,
    bearing_deg: float,
    distance_m: float,
) -> tuple[float, float]:
    """Spherical Earth forward geodesic projection with longitude normalization."""
    if distance_m <= 0.0:
        return lat_deg, lon_deg
    bearing_rad = math.radians(bearing_deg)
    lat1 = math.radians(lat_deg)
    lon1 = math.radians(lon_deg)
    angular_dist = distance_m / EARTH_RADIUS_M

    lat2 = math.asin(
        math.sin(lat1) * math.cos(angular_dist)
        + math.cos(lat1) * math.sin(angular_dist) * math.cos(bearing_rad)
    )
    lon2 = lon1 + math.atan2(
        math.sin(bearing_rad) * math.sin(angular_dist) * math.cos(lat1),
        math.cos(angular_dist) - math.sin(lat1) * math.sin(lat2),
    )
    lon2_deg = ((math.degrees(lon2) + 540.0) % 360.0) - 180.0
    return math.degrees(lat2), lon2_deg

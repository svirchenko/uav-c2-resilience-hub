"""Pure-Python 10Hz UAV kinematics simulator mirroring ArduPilot SITL behavior."""

import asyncio
import math
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from uav_c2.domain.models import MissionWaypoint, TelemetryFrame

EARTH_RADIUS_M = 6_371_000.0


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _move_towards(
    lat: float,
    lon: float,
    target_lat: float,
    target_lon: float,
    step_m: float,
) -> tuple[float, float, float, bool]:
    dist = _haversine_m(lat, lon, target_lat, target_lon)
    bearing = _bearing_deg(lat, lon, target_lat, target_lon)
    if dist <= step_m or dist < 1.0:
        return target_lat, target_lon, bearing, True

    ang = step_m / EARTH_RADIUS_M
    br = math.radians(bearing)
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    lat2 = math.asin(math.sin(lat1) * math.cos(ang) + math.cos(lat1) * math.sin(ang) * math.cos(br))
    lon2 = lon1 + math.atan2(
        math.sin(br) * math.sin(ang) * math.cos(lat1),
        math.cos(ang) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), math.degrees(lon2), bearing, False


class MockUavAdapter:
    """Zero-dependency 10Hz UAV simulator supporting takeoff, missions, and 10s GCS-loss RTL.

    Allows anyone cloning the repository to run and evaluate the full C2 platform,
    EW fault injection, autonomous RTL failsafe, and telemetry reconciliation locally
    in seconds without pulling a large ArduPilot SITL image.
    """

    def __init__(
        self,
        uav_id: str = "uav-alpha-01",
        home_lat: float = 50.4501,
        home_lon: float = 30.5234,
        tick_hz: int = 10,
        gcs_failsafe_timeout_s: float = 10.0,
    ) -> None:
        self._uav_id = uav_id
        self._home_lat = home_lat
        self._home_lon = home_lon
        self._tick_hz = tick_hz
        self._gcs_failsafe_timeout_s = gcs_failsafe_timeout_s

        self._lat = home_lat
        self._lon = home_lon
        self._alt_m = 0.0
        self._target_alt_m = 0.0
        self._speed_ms = 0.0
        self._heading_deg = 0.0
        self._battery_pct = 100.0
        self._armed = False
        self._flight_mode = "STABILIZE"
        self._waypoints: list[MissionWaypoint] = []
        self._wp_index = 0
        self._session_id = uuid.uuid4().hex[:12]
        self._seq_id = 0
        self._running = False
        self._last_gcs_heartbeat: datetime = datetime.now(UTC)

    @property
    def adapter_name(self) -> str:
        return "mock_sitl"

    async def connect(self) -> None:
        self._running = True
        self._last_gcs_heartbeat = datetime.now(UTC)

    async def close(self) -> None:
        self._running = False

    async def notify_gcs_heartbeat(self) -> None:
        self._last_gcs_heartbeat = datetime.now(UTC)

    async def arm(self) -> None:
        self._armed = True
        if self._flight_mode == "STABILIZE":
            self._flight_mode = "GUIDED"

    async def takeoff(self, alt_m: float = 30.0) -> None:
        self._armed = True
        self._target_alt_m = max(5.0, alt_m)
        self._flight_mode = "GUIDED"

    async def upload_and_start_mission(
        self,
        waypoints: list[MissionWaypoint],
        auto_start: bool = True,
    ) -> None:
        self._waypoints = list(waypoints)
        self._wp_index = 0
        if auto_start:
            self._armed = True
            if self._alt_m < 5.0:
                self._target_alt_m = waypoints[0].alt_m
            self._flight_mode = "AUTO"

    async def return_to_launch(self) -> None:
        if self._armed or self._alt_m > 0.5:
            self._flight_mode = "RTL"
            self._target_alt_m = max(self._alt_m, 35.0)

    def _step_physics(self, dt: float, now: datetime) -> TelemetryFrame:
        # Mirror ArduPilot FS_GCS_ENABLE=1: trigger onboard autonomous RTL if GCS silent >= timeout
        gcs_silence = (now - self._last_gcs_heartbeat).total_seconds()
        if (
            self._armed
            and self._alt_m > 1.0
            and self._flight_mode not in ("RTL", "LAND")
            and gcs_silence >= self._gcs_failsafe_timeout_s
        ):
            self._flight_mode = "RTL"
            self._target_alt_m = max(self._alt_m, 35.0)

        climb_rate = 6.0  # m/s
        if self._flight_mode == "GUIDED":
            if abs(self._alt_m - self._target_alt_m) > 0.2:
                delta = math.copysign(
                    min(climb_rate * dt, abs(self._target_alt_m - self._alt_m)),
                    self._target_alt_m - self._alt_m,
                )
                self._alt_m = max(0.0, self._alt_m + delta)
            self._speed_ms = 0.0

        elif self._flight_mode == "AUTO" and self._waypoints:
            wp = self._waypoints[self._wp_index]
            self._target_alt_m = wp.alt_m
            if abs(self._alt_m - wp.alt_m) > 0.3:
                delta = math.copysign(
                    min(climb_rate * dt, abs(wp.alt_m - self._alt_m)), wp.alt_m - self._alt_m
                )
                self._alt_m = max(0.0, self._alt_m + delta)

            if self._alt_m >= min(wp.alt_m, 5.0):
                self._speed_ms = wp.speed_ms
                new_lat, new_lon, brg, reached = _move_towards(
                    self._lat, self._lon, wp.lat, wp.lon, wp.speed_ms * dt
                )
                self._lat, self._lon, self._heading_deg = new_lat, new_lon, brg
                if reached:
                    if self._wp_index + 1 < len(self._waypoints):
                        self._wp_index += 1
                    else:
                        self._flight_mode = "LOITER"
                        self._speed_ms = 0.0

        elif self._flight_mode == "RTL":
            dist_home = _haversine_m(self._lat, self._lon, self._home_lat, self._home_lon)
            if dist_home > 2.0:
                if self._alt_m < self._target_alt_m - 0.5:
                    self._alt_m += climb_rate * dt
                self._speed_ms = 12.0
                new_lat, new_lon, brg, _ = _move_towards(
                    self._lat, self._lon, self._home_lat, self._home_lon, self._speed_ms * dt
                )
                self._lat, self._lon, self._heading_deg = new_lat, new_lon, brg
            else:
                self._speed_ms = 0.0
                self._flight_mode = "LAND"

        elif self._flight_mode == "LAND":
            self._speed_ms = 0.0
            if self._alt_m > 0.2:
                self._alt_m = max(0.0, self._alt_m - 4.0 * dt)
            else:
                self._alt_m = 0.0
                self._armed = False
                self._flight_mode = "STABILIZE"

        elif self._flight_mode == "LOITER":
            self._speed_ms = 0.0

        if self._armed:
            self._battery_pct = max(5.0, self._battery_pct - 0.03 * dt)

        self._seq_id += 1
        return TelemetryFrame(
            seq_id=self._seq_id,
            session_id=self._session_id,
            timestamp_utc=now,
            uav_id=self._uav_id,
            lat=round(self._lat, 6),
            lon=round(self._lon, 6),
            alt_rel_m=round(self._alt_m, 2),
            groundspeed_ms=round(self._speed_ms, 2),
            heading_deg=round(self._heading_deg % 360.0, 1),
            battery_pct=round(self._battery_pct, 1),
            flight_mode=self._flight_mode,
            armed=self._armed,
            replayed=False,
            rssi_dbm=-62.0,
            noise_dbm=-98.0,
        )

    async def stream_telemetry(self) -> AsyncIterator[TelemetryFrame]:
        dt = 1.0 / self._tick_hz
        while self._running:
            yield self._step_physics(dt, datetime.now(UTC))
            await asyncio.sleep(dt)

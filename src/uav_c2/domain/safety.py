"""Pure tactical safety envelope validation (geofence radius, altitude, speed)."""

import math
from dataclasses import dataclass

from uav_c2.domain.models import MissionWaypoint

EARTH_RADIUS_M = 6_371_000.0


def haversine_distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters between two WGS-84 coordinates."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def initial_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial compass bearing in degrees [0, 360) from point 1 to point 2."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


@dataclass(frozen=True)
class SafetyEnvelope:
    """Pre-transmission geofence and flight-envelope safety constraints."""

    home_lat: float = 50.4501
    home_lon: float = 30.5234
    max_radius_m: float = 5000.0
    min_alt_m: float = 5.0
    max_alt_m: float = 150.0
    max_speed_ms: float = 25.0

    def validate_takeoff(self, alt_m: float) -> str | None:
        """Return violation message if takeoff altitude breaches envelope, else None."""
        if alt_m < self.min_alt_m or alt_m > self.max_alt_m:
            return (
                f"Takeoff altitude {alt_m:.1f}m outside safety envelope "
                f"[{self.min_alt_m:.0f}m, {self.max_alt_m:.0f}m]"
            )
        return None

    def validate_mission(self, waypoints: list[MissionWaypoint]) -> str | None:
        """Return first safety-envelope violation for mission waypoints, else None."""
        for idx, wp in enumerate(waypoints, start=1):
            dist = haversine_distance_m(self.home_lat, self.home_lon, wp.lat, wp.lon)
            if dist > self.max_radius_m:
                return (
                    f"Waypoint {idx} exceeds geofence radius "
                    f"({dist:.0f}m > {self.max_radius_m:.0f}m from home)"
                )
            if wp.alt_m < self.min_alt_m or wp.alt_m > self.max_alt_m:
                return (
                    f"Waypoint {idx} altitude {wp.alt_m:.1f}m outside safety envelope "
                    f"[{self.min_alt_m:.0f}m, {self.max_alt_m:.0f}m]"
                )
            if wp.speed_ms > self.max_speed_ms:
                return (
                    f"Waypoint {idx} speed {wp.speed_ms:.1f}m/s exceeds max "
                    f"{self.max_speed_ms:.1f}m/s"
                )
        return None

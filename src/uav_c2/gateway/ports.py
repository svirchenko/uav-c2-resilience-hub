"""Hexagonal port defining the contract between C2 Core and UAV link adapters."""

from collections.abc import AsyncIterator
from typing import Protocol

from uav_c2.domain.models import MissionWaypoint, TelemetryFrame


class UavLinkProtocol(Protocol):
    """Abstract UAV communication interface implemented by Mock and MAVLink adapters."""

    @property
    def adapter_name(self) -> str: ...

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def notify_gcs_heartbeat(self) -> None:
        """Inform the UAV that Ground Control heartbeat reached it (resetting onboard failsafe)."""
        ...

    async def arm(self) -> None: ...

    async def takeoff(self, alt_m: float = 30.0) -> None: ...

    async def upload_and_start_mission(
        self,
        waypoints: list[MissionWaypoint],
        auto_start: bool = True,
    ) -> None: ...

    async def return_to_launch(self) -> None: ...

    def stream_telemetry(self) -> AsyncIterator[TelemetryFrame]: ...

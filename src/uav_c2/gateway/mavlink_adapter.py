"""ArduPilot SITL / MAVLink UDP adapter using pymavlink."""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from uav_c2.domain.models import MissionWaypoint, TelemetryFrame

logger = logging.getLogger(__name__)


class MavlinkAdapter:
    """Async wrapper over pymavlink UDP connection for ArduPilot Copter SITL."""

    def __init__(
        self,
        connection_url: str = "udp:0.0.0.0:14550",
        uav_id: str = "uav-alpha-01",
    ) -> None:
        self._connection_url = connection_url
        self._uav_id = uav_id
        self._conn: Any = None
        self._running = False
        self._seq_id = 0

        # Latest merged telemetry fields from MAVLink message stream
        self._lat = 0.0
        self._lon = 0.0
        self._alt_m = 0.0
        self._speed_ms = 0.0
        self._heading_deg = 0.0
        self._battery_pct = 100.0
        self._flight_mode = "UNKNOWN"
        self._armed = False

    @property
    def adapter_name(self) -> str:
        return "ardupilot_mavlink"

    async def connect(self) -> None:
        from pymavlink import mavutil

        self._running = True
        logger.info("Connecting to MAVLink endpoint %s", self._connection_url)

        for attempt in range(1, 31):
            if not self._running:
                return
            try:
                conn = await asyncio.to_thread(mavutil.mavlink_connection, self._connection_url)
                hb = await asyncio.to_thread(conn.wait_heartbeat, True, 2.0)
                if hb is not None:
                    self._conn = conn
                    logger.info(
                        "Connected to MAVLink system=%s component=%s",
                        self._conn.target_system,
                        self._conn.target_component,
                    )
                    # Request 10Hz telemetry streams and enable 10s GCS link-loss RTL failsafe
                    await asyncio.to_thread(
                        self._conn.mav.request_data_stream_send,
                        self._conn.target_system,
                        self._conn.target_component,
                        mavutil.mavlink.MAV_DATA_STREAM_ALL,
                        10,
                        1,
                    )
                    await asyncio.to_thread(
                        self._conn.mav.param_set_send,
                        self._conn.target_system,
                        self._conn.target_component,
                        b"FS_GCS_ENABLE",
                        1.0,
                        mavutil.mavlink.MAV_PARAM_TYPE_INT8,
                    )
                    return
                await asyncio.to_thread(conn.close)
            except Exception as exc:
                logger.info(
                    "Waiting for ArduPilot SITL (%s) attempt %d/30: %s",
                    self._connection_url,
                    attempt,
                    exc,
                )
            await asyncio.sleep(2.0)
        raise TimeoutError(f"No MAVLink heartbeat received on {self._connection_url}")

    async def close(self) -> None:
        self._running = False
        if self._conn is not None:
            await asyncio.to_thread(self._conn.close)
            self._conn = None

    async def notify_gcs_heartbeat(self) -> None:
        if self._conn is None:
            return
        from pymavlink import mavutil

        await asyncio.to_thread(
            self._conn.mav.heartbeat_send,
            mavutil.mavlink.MAV_TYPE_GCS,
            mavutil.mavlink.MAV_AUTOPILOT_INVALID,
            0,
            0,
            0,
        )

    async def arm(self) -> None:
        if self._conn is None:
            return
        from pymavlink import mavutil

        await self._set_mode("GUIDED")
        await asyncio.to_thread(
            self._conn.mav.command_long_send,
            self._conn.target_system,
            self._conn.target_component,
            mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM,
            0,
            1,
            0,
            0,
            0,
            0,
            0,
            0,
        )

    async def takeoff(self, alt_m: float = 30.0) -> None:
        if self._conn is None:
            return
        from pymavlink import mavutil

        await self.arm()
        await asyncio.sleep(0.5)
        await asyncio.to_thread(
            self._conn.mav.command_long_send,
            self._conn.target_system,
            self._conn.target_component,
            mavutil.mavlink.MAV_CMD_NAV_TAKEOFF,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            alt_m,
        )

    async def upload_and_start_mission(self, waypoints: list[MissionWaypoint]) -> None:
        if self._conn is None or not waypoints:
            return
        from pymavlink import mavutil

        count = len(waypoints)
        await asyncio.to_thread(
            self._conn.mav.mission_count_send,
            self._conn.target_system,
            self._conn.target_component,
            count,
        )
        for idx, wp in enumerate(waypoints):
            await asyncio.to_thread(
                self._conn.mav.mission_item_int_send,
                self._conn.target_system,
                self._conn.target_component,
                idx,
                mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
                mavutil.mavlink.MAV_CMD_NAV_WAYPOINT,
                1 if idx == 0 else 0,
                1,
                0,
                0,
                0,
                0,
                int(wp.lat * 1e7),
                int(wp.lon * 1e7),
                wp.alt_m,
            )
        await self._set_mode("AUTO")

    async def return_to_launch(self) -> None:
        await self._set_mode("RTL")

    async def _set_mode(self, mode_name: str) -> None:
        if self._conn is None:
            return
        mode_map = self._conn.mode_mapping()
        if mode_name in mode_map:
            await asyncio.to_thread(self._conn.set_mode, mode_map[mode_name])

    async def stream_telemetry(self) -> AsyncIterator[TelemetryFrame]:
        from pymavlink import mavutil

        while self._running and self._conn is not None:
            msg = await asyncio.to_thread(
                self._conn.recv_match,
                type=["GLOBAL_POSITION_INT", "VFR_HUD", "SYS_STATUS", "HEARTBEAT"],
                blocking=True,
                timeout=0.25,
            )
            if msg is None:
                continue

            mtype = msg.get_type()
            if mtype == "HEARTBEAT":
                self._armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
                self._flight_mode = str(mavutil.mode_string_v10(msg))
            elif mtype == "SYS_STATUS" and msg.battery_remaining >= 0:
                self._battery_pct = float(msg.battery_remaining)
            elif mtype == "VFR_HUD":
                self._speed_ms = max(0.0, float(msg.groundspeed))
                self._heading_deg = float(msg.heading) % 360.0
            elif mtype == "GLOBAL_POSITION_INT":
                self._lat = msg.lat / 1e7
                self._lon = msg.lon / 1e7
                self._alt_m = max(-50.0, msg.relative_alt / 1000.0)
                self._seq_id += 1
                yield TelemetryFrame(
                    seq_id=self._seq_id,
                    timestamp_utc=datetime.now(UTC),
                    uav_id=self._uav_id,
                    lat=round(self._lat, 6),
                    lon=round(self._lon, 6),
                    alt_rel_m=round(self._alt_m, 2),
                    groundspeed_ms=round(self._speed_ms, 2),
                    heading_deg=round(self._heading_deg, 1),
                    battery_pct=round(self._battery_pct, 1),
                    flight_mode=self._flight_mode,
                    armed=self._armed,
                    replayed=False,
                )

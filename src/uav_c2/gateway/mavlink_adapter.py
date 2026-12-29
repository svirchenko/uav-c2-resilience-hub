"""ArduPilot SITL / MAVLink 2 adapter using pymavlink with ACK & RF telemetry support."""

import asyncio
import contextlib
import hashlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from uav_c2.domain.models import MissionWaypoint, TelemetryFrame

logger = logging.getLogger(__name__)

MAV_RESULT_ACCEPTED = 0
MAV_RESULT_IN_PROGRESS = 5
MAV_MISSION_ACCEPTED = 0
MAV_TYPE_GCS = 6


class MavlinkAdapter:
    """Async wrapper over pymavlink TCP/UDP connection for ArduPilot Copter SITL."""

    def __init__(
        self,
        connection_url: str = "tcp:sitl:5760",
        uav_id: str = "uav-alpha-01",
        signing_key: str | None = None,
        connect_retries: int = 30,
        ack_timeout_s: float = 3.0,
    ) -> None:
        self._connection_url = connection_url
        self._uav_id = uav_id
        self._signing_key = signing_key
        self._connect_retries = connect_retries
        self._ack_timeout_s = ack_timeout_s
        self._conn: Any = None
        self._write_lock = asyncio.Lock()
        self._running = False
        self._session_id = uuid.uuid4().hex[:12]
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
        self._armed_event = asyncio.Event()
        self._rssi_dbm: float | None = None
        self._noise_dbm: float | None = None
        self._measured_rtt_ms: float | None = None
        self._last_timesync_probe_s: float = 0.0

        # Handshake queues populated exclusively by stream_telemetry() (zero recv contention)
        self._mission_req_queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
        self._mission_ack_event = asyncio.Event()
        self._mission_ack_type: int | None = None
        self._cmd_ack_waiters: dict[int, asyncio.Future[int]] = {}

    @property
    def adapter_name(self) -> str:
        return "ardupilot_mavlink"

    @property
    def session_id(self) -> str:
        return self._session_id

    async def connect(self) -> None:
        from pymavlink import mavutil

        self._running = True
        self._session_id = uuid.uuid4().hex[:12]
        self._seq_id = 0
        logger.info(
            "Connecting to MAVLink endpoint %s (session=%s)",
            self._connection_url,
            self._session_id,
        )

        for attempt in range(1, self._connect_retries + 1):
            if not self._running:
                return
            try:
                conn = await asyncio.to_thread(
                    mavutil.mavlink_connection,
                    self._connection_url,
                    source_system=254,
                    source_component=190,
                )
                hb = await asyncio.to_thread(conn.wait_heartbeat, True, 2.0)
                if hb is not None:
                    self._conn = conn
                    if self._signing_key:
                        secret = hashlib.sha256(self._signing_key.encode("utf-8")).digest()
                        await asyncio.to_thread(
                            self._conn.setup_signing, secret, sign_outgoing=True
                        )
                        logger.info("MAVLink v2 message signing enabled")
                    logger.info(
                        "Connected to MAVLink system=%s component=%s",
                        self._conn.target_system,
                        self._conn.target_component,
                    )
                    async with self._write_lock:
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
                    "Waiting for ArduPilot SITL (%s) attempt %d/%d: %s",
                    self._connection_url,
                    attempt,
                    self._connect_retries,
                    exc,
                )
            await asyncio.sleep(2.0)
        raise TimeoutError(f"No MAVLink heartbeat received on {self._connection_url}")

    async def close(self) -> None:
        self._running = False
        for fut in self._cmd_ack_waiters.values():
            if not fut.done():
                fut.cancel()
        self._cmd_ack_waiters.clear()
        if self._conn is not None:
            async with self._write_lock:
                await asyncio.to_thread(self._conn.close)
                self._conn = None

    async def notify_gcs_heartbeat(self) -> None:
        if self._conn is None:
            return
        from pymavlink import mavutil

        async with self._write_lock:
            if self._conn is None:
                return
            await asyncio.to_thread(
                self._conn.mav.heartbeat_send,
                mavutil.mavlink.MAV_TYPE_GCS,
                mavutil.mavlink.MAV_AUTOPILOT_INVALID,
                0,
                0,
                0,
            )
            now_s = time.monotonic()
            if now_s - self._last_timesync_probe_s >= 1.0:
                self._last_timesync_probe_s = now_s
                ts1_ns = time.monotonic_ns()
                await asyncio.to_thread(self._conn.mav.timesync_send, 0, ts1_ns)

    async def _send_command_and_await_ack(
        self,
        command_id: int,
        p1: float = 0.0,
        p2: float = 0.0,
        p3: float = 0.0,
        p4: float = 0.0,
        p5: float = 0.0,
        p6: float = 0.0,
        p7: float = 0.0,
        require_ack: bool = False,
    ) -> int | None:
        if self._conn is None:
            return None
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[int] = loop.create_future()
        self._cmd_ack_waiters[command_id] = fut
        try:
            async with self._write_lock:
                if self._conn is None:
                    return None
                await asyncio.to_thread(
                    self._conn.mav.command_long_send,
                    self._conn.target_system,
                    self._conn.target_component,
                    command_id,
                    0,
                    p1,
                    p2,
                    p3,
                    p4,
                    p5,
                    p6,
                    p7,
                )
            result = await asyncio.wait_for(fut, timeout=self._ack_timeout_s)
            if result not in (MAV_RESULT_ACCEPTED, MAV_RESULT_IN_PROGRESS):
                raise RuntimeError(f"MAVLink command {command_id} rejected (result={result})")
            return result
        except TimeoutError:
            if require_ack:
                msg = f"Timed out waiting for COMMAND_ACK for cmd={command_id}"
                raise RuntimeError(msg) from None
            logger.debug(
                "No COMMAND_ACK received within %.1fs for cmd=%d",
                self._ack_timeout_s,
                command_id,
            )
            return None
        finally:
            self._cmd_ack_waiters.pop(command_id, None)

    async def arm(self) -> None:
        if self._conn is None:
            return
        from pymavlink import mavutil

        await self._set_mode("GUIDED")
        await self._send_command_and_await_ack(
            mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM,
            p1=1.0,
        )

    async def takeoff(self, alt_m: float = 30.0) -> None:
        if self._conn is None:
            return
        from pymavlink import mavutil

        await self.arm()
        # Wait briefly for armed state confirmation (bounded to 1.5s)
        if not self._armed:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._armed_event.wait(), timeout=1.5)
        await self._send_command_and_await_ack(
            mavutil.mavlink.MAV_CMD_NAV_TAKEOFF,
            p7=alt_m,
        )

    async def upload_and_start_mission(
        self,
        waypoints: list[MissionWaypoint],
        auto_start: bool = True,
    ) -> None:
        if self._conn is None or not waypoints:
            return
        from pymavlink import mavutil

        while not self._mission_req_queue.empty():
            self._mission_req_queue.get_nowait()
        self._mission_ack_event.clear()
        self._mission_ack_type = None

        # ArduPilot Copter expects seq=0 to be Home; executable waypoints start at seq=1
        home_lat = self._lat if self._lat != 0.0 else waypoints[0].lat
        home_lon = self._lon if self._lon != 0.0 else waypoints[0].lon
        items: list[tuple[float, float, float]] = [(home_lat, home_lon, 0.0)] + [
            (wp.lat, wp.lon, wp.alt_m) for wp in waypoints
        ]

        async with self._write_lock:
            await asyncio.to_thread(
                self._conn.mav.mission_count_send,
                self._conn.target_system,
                self._conn.target_component,
                len(items),
            )

        deadline = asyncio.get_running_loop().time() + 10.0
        while not self._mission_ack_event.is_set():
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise RuntimeError("Timed out waiting for ArduPilot MISSION_ACK; aborting AUTO")
            req_task = asyncio.create_task(self._mission_req_queue.get())
            ack_task = asyncio.create_task(self._mission_ack_event.wait())
            done, pending = await asyncio.wait(
                {req_task, ack_task},
                timeout=min(remaining, 1.0),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if ack_task in done:
                break
            if req_task in done:
                req_type, seq = req_task.result()
                if 0 <= seq < len(items):
                    lat, lon, alt = items[seq]
                    async with self._write_lock:
                        if req_type == "MISSION_REQUEST_INT":
                            await asyncio.to_thread(
                                self._conn.mav.mission_item_int_send,
                                self._conn.target_system,
                                self._conn.target_component,
                                seq,
                                mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
                                mavutil.mavlink.MAV_CMD_NAV_WAYPOINT,
                                0,
                                1,
                                0,
                                0,
                                0,
                                0,
                                int(lat * 1e7),
                                int(lon * 1e7),
                                float(alt),
                            )
                        else:
                            await asyncio.to_thread(
                                self._conn.mav.mission_item_send,
                                self._conn.target_system,
                                self._conn.target_component,
                                seq,
                                mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT,
                                mavutil.mavlink.MAV_CMD_NAV_WAYPOINT,
                                0,
                                1,
                                0,
                                0,
                                0,
                                0,
                                float(lat),
                                float(lon),
                                float(alt),
                            )

        if self._mission_ack_type != MAV_MISSION_ACCEPTED:
            raise RuntimeError(
                f"ArduPilot rejected mission upload (MISSION_ACK={self._mission_ack_type}); "
                "aborting AUTO mode switch"
            )

        logger.info("Mission upload accepted (%d waypoints, ack=0)", len(waypoints))
        if auto_start:
            await self._set_mode("AUTO")
            await self._send_command_and_await_ack(
                mavutil.mavlink.MAV_CMD_MISSION_START,
                p1=1.0,
                p2=float(len(waypoints)),
            )

    async def return_to_launch(self) -> None:
        await self._set_mode("RTL")

    async def _set_mode(self, mode_name: str) -> None:
        if self._conn is None:
            return
        mode_map = self._conn.mode_mapping()
        if mode_name in mode_map:
            async with self._write_lock:
                if self._conn is not None:
                    await asyncio.to_thread(self._conn.set_mode, mode_map[mode_name])

    async def stream_telemetry(self) -> AsyncIterator[TelemetryFrame]:
        from pymavlink import mavutil

        while self._running and self._conn is not None:
            msg = await asyncio.to_thread(
                self._conn.recv_match,
                type=[
                    "GLOBAL_POSITION_INT",
                    "VFR_HUD",
                    "SYS_STATUS",
                    "HEARTBEAT",
                    "RADIO_STATUS",
                    "TIMESYNC",
                    "COMMAND_ACK",
                    "MISSION_REQUEST_INT",
                    "MISSION_REQUEST",
                    "MISSION_ACK",
                ],
                blocking=True,
                timeout=0.25,
            )
            if msg is None:
                continue

            mtype = msg.get_type()
            if mtype == "HEARTBEAT":
                # Filter out echoed GCS heartbeats; track only the target UAV autopilot
                if msg.type == MAV_TYPE_GCS or msg.get_srcSystem() != self._conn.target_system:
                    continue
                self._armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
                if self._armed:
                    self._armed_event.set()
                else:
                    self._armed_event.clear()
                self._flight_mode = str(mavutil.mode_string_v10(msg))
            elif mtype == "COMMAND_ACK":
                fut = self._cmd_ack_waiters.get(int(msg.command))
                if fut is not None and not fut.done():
                    fut.set_result(int(msg.result))
            elif mtype in ("MISSION_REQUEST_INT", "MISSION_REQUEST"):
                self._mission_req_queue.put_nowait((mtype, int(msg.seq)))
            elif mtype == "MISSION_ACK":
                self._mission_ack_type = int(msg.type)
                self._mission_ack_event.set()
            elif mtype == "TIMESYNC" and msg.tc1 != 0 and msg.ts1 > 0:
                rtt_ns = time.monotonic_ns() - int(msg.ts1)
                if 0 <= rtt_ns < 10_000_000_000:
                    self._measured_rtt_ms = round(rtt_ns / 1_000_000.0, 2)
            elif mtype == "RADIO_STATUS":
                # Convert SiK/MAVLink 0..254 RSSI/noise into approximate dBm (-127..0)
                if msg.rssi < 255:
                    self._rssi_dbm = round((msg.rssi / 1.9) - 127.0, 1)
                if msg.noise < 255:
                    self._noise_dbm = round((msg.noise / 1.9) - 127.0, 1)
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
                    session_id=self._session_id,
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
                    rssi_dbm=self._rssi_dbm,
                    noise_dbm=self._noise_dbm,
                    measured_rtt_ms=self._measured_rtt_ms,
                )

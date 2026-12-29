"""Lightweight MAVLink TCP proxy for QGroundControl that disables MAVFTP cleanly.

Older ArduPilot SITL builds (e.g. radarku/ardupilot-sitl) suffer a thread stack overflow
when QGroundControl sends MAVLink2 FILE_TRANSFER_PROTOCOL (ID 110) requests.
This proxy:
1. Clears MAV_PROTOCOL_CAPABILITY_FTP (bit 3 / 0x08) in AUTOPILOT_VERSION (ID 148)
   forwarded from SITL -> QGC so QGC immediately uses standard PARAM_REQUEST_LIST.
2. Drops any FILE_TRANSFER_PROTOCOL (ID 110) packet from QGC -> SITL as a safety guard.
3. Filters echoed GCS heartbeats (sysid != 1) and triggers 10Hz telemetry streams.
4. Optionally gates QGC's GCS heartbeats during active EW blackout so QGC does not
   inadvertently reset ArduPilot's onboard FS_GCS failsafe timer during blackout tests.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)

MAVLINK_MSG_ID_HEARTBEAT = 0
MAVLINK_MSG_ID_REQUEST_DATA_STREAM = 66
MAVLINK_MSG_ID_FILE_TRANSFER_PROTOCOL = 110
MAVLINK_MSG_ID_AUTOPILOT_VERSION = 148
MAV_PROTOCOL_CAPABILITY_FTP = 8


class QgcMavlinkProxy:
    """Async TCP proxy bridging QGroundControl (:5762) to ArduPilot SITL (sitl:5762)."""

    def __init__(
        self,
        listen_host: str = "0.0.0.0",
        listen_port: int = 5762,
        upstream_host: str = "sitl",
        upstream_port: int = 5762,
        is_blackout: Callable[[], bool] | None = None,
    ) -> None:
        self._listen_host = listen_host
        self._listen_port = listen_port
        self._upstream_host = upstream_host
        self._upstream_port = upstream_port
        self._is_blackout = is_blackout or (lambda: False)
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client,
            host=self._listen_host,
            port=self._listen_port,
        )
        logger.info(
            "QGC MAVLink proxy listening on %s:%d -> %s:%d (MAVFTP disabled cleanly)",
            self._listen_host,
            self._listen_port,
            self._upstream_host,
            self._upstream_port,
        )

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        peer = client_writer.get_extra_info("peername")
        logger.info("QGC client connected from %s", peer)
        try:
            up_reader, up_writer = await asyncio.open_connection(
                self._upstream_host, self._upstream_port
            )
        except Exception as exc:
            logger.warning("QGC proxy failed to connect to SITL: %s", exc)
            client_writer.close()
            return

        from pymavlink.dialects.v20 import ardupilotmega as mavlink2

        async def up_to_client() -> None:
            parser = mavlink2.MAVLink(None)
            parser.robust_parsing = True
            patched_caps = False
            hb_count = 0
            logged_pos = False
            sent_counts: dict[str, int] = {}
            last_stat = asyncio.get_running_loop().time()
            try:
                while data := await up_reader.read(4096):
                    out = bytearray()
                    messages = parser.parse_buffer(data) or []
                    for msg in messages:
                        msg_id = msg.get_msgId()
                        src_sys = msg.get_srcSystem()
                        # Ignore echoed GCS heartbeats (sysid 255) so QGC only sees UAV sysid 1
                        if src_sys != 1:
                            continue
                        mtype = msg.get_type()
                        sent_counts[mtype] = sent_counts.get(mtype, 0) + 1
                        now = asyncio.get_running_loop().time()
                        if now - last_stat >= 10.0:
                            last_stat = now
                            tracked = (
                                "HEARTBEAT",
                                "GLOBAL_POSITION_INT",
                                "GPS_RAW_INT",
                                "ATTITUDE",
                                "VFR_HUD",
                                "PARAM_VALUE",
                            )
                            top = {
                                k: sent_counts[k]
                                for k in sorted(sent_counts)
                                if k in tracked
                            }
                            logger.info("QGC proxy 10s forwarded to QGC: %s", top)
                            sent_counts.clear()
                        if msg_id == MAVLINK_MSG_ID_HEARTBEAT:
                            hb_count += 1
                            if hb_count in (1, 4, 8):
                                req_enc = mavlink2.MAVLink(None, srcSystem=254, srcComponent=190)
                                req_msg = req_enc.request_data_stream_encode(
                                    1,
                                    0,
                                    mavlink2.MAV_DATA_STREAM_ALL,
                                    10,
                                    1,
                                )
                                up_writer.write(req_msg.pack(req_enc))
                                await up_writer.drain()
                                if hb_count == 1:
                                    logger.info(
                                        "Sent REQUEST_DATA_STREAM(10Hz) to SITL sys=1 for QGC"
                                    )
                        if msg_id == 33 and not logged_pos:
                            logged_pos = True
                            logger.info(
                                "Forwarding GLOBAL_POSITION_INT to QGC (lat=%.5f, lon=%.5f)",
                                msg.lat / 1e7,
                                msg.lon / 1e7,
                            )
                        if (
                            msg_id == MAVLINK_MSG_ID_AUTOPILOT_VERSION
                            and (msg.capabilities & MAV_PROTOCOL_CAPABILITY_FTP)
                        ):
                            enc = mavlink2.MAVLink(
                                None,
                                srcSystem=msg.get_srcSystem(),
                                srcComponent=msg.get_srcComponent(),
                            )
                            enc.seq = msg.get_seq()
                            new_msg = enc.autopilot_version_encode(
                                msg.capabilities & ~MAV_PROTOCOL_CAPABILITY_FTP,
                                msg.flight_sw_version,
                                msg.middleware_sw_version,
                                msg.os_sw_version,
                                msg.board_version,
                                msg.flight_custom_version,
                                msg.middleware_custom_version,
                                msg.os_custom_version,
                                msg.vendor_id,
                                msg.product_id,
                                msg.uid,
                                getattr(msg, "uid2", [0] * 18),
                            )
                            out.extend(new_msg.pack(enc))
                            if not patched_caps:
                                patched_caps = True
                                logger.info(
                                    "Cleared MAV_PROTOCOL_CAPABILITY_FTP in AUTOPILOT_VERSION "
                                    "for QGC (forces classic PARAM_REQUEST_LIST)"
                                )
                            continue
                        buf = msg.get_msgbuf()
                        if buf:
                            out.extend(buf)
                    if out:
                        client_writer.write(bytes(out))
                        await client_writer.drain()
            except Exception:
                pass

        async def client_to_up() -> None:
            parser = mavlink2.MAVLink(None)
            parser.robust_parsing = True
            dropped_ftp = 0
            try:
                while data := await client_reader.read(4096):
                    out = bytearray()
                    messages = parser.parse_buffer(data) or []
                    for msg in messages:
                        msg_id = msg.get_msgId()
                        if msg_id == MAVLINK_MSG_ID_FILE_TRANSFER_PROTOCOL:
                            dropped_ftp += 1
                            if dropped_ftp == 1:
                                logger.info("Filtered MAVLink FILE_TRANSFER_PROTOCOL from QGC")
                            continue
                        if msg_id == MAVLINK_MSG_ID_REQUEST_DATA_STREAM and (
                            getattr(msg, "start_stop", 1) == 0
                            or getattr(msg, "req_message_rate", 1) == 0
                        ):
                            logger.info("Ignored QGC REQUEST_DATA_STREAM stop/zero-rate")
                            continue
                        # Gate QGC GCS heartbeats during EW blackout so ArduPilot FS_GCS triggers
                        if msg_id == MAVLINK_MSG_ID_HEARTBEAT and self._is_blackout():
                            continue
                        buf = msg.get_msgbuf()
                        if buf:
                            out.extend(buf)
                    if out:
                        up_writer.write(bytes(out))
                        await up_writer.drain()
            except Exception:
                pass

        t1 = asyncio.create_task(up_to_client())
        t2 = asyncio.create_task(client_to_up())
        _, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        with contextlib.suppress(Exception):
            up_writer.close()
        with contextlib.suppress(Exception):
            client_writer.close()
        logger.info("QGC client disconnected (%s)", peer)

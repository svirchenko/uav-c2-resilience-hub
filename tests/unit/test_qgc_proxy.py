"""Unit tests for QgcMavlinkProxy MAVFTP filtering and AUTOPILOT_VERSION patching."""

import asyncio
import contextlib

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mavlink2

from uav_c2.gateway.qgc_proxy import (
    MAV_PROTOCOL_CAPABILITY_FTP,
    QgcMavlinkProxy,
)


@pytest.mark.asyncio
async def test_qgc_proxy_filters_ftp_and_clears_ftp_capability() -> None:
    received_by_sitl: list[int] = []
    sitl_ready = asyncio.Event()

    async def fake_sitl(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # 1. Send echoed GCS heartbeat (sysid=255) -> must be dropped by proxy
        gcs_enc = mavlink2.MAVLink(None, srcSystem=255, srcComponent=0)
        writer.write(
            gcs_enc.heartbeat_encode(
                mavlink2.MAV_TYPE_GCS,
                mavlink2.MAV_AUTOPILOT_INVALID,
                0,
                0,
                0,
            ).pack(gcs_enc)
        )
        # 2. Send UAV heartbeat (sysid=1) + GLOBAL_POSITION_INT + AUTOPILOT_VERSION (with FTP bit)
        uav_enc = mavlink2.MAVLink(None, srcSystem=1, srcComponent=1)
        writer.write(
            uav_enc.heartbeat_encode(
                mavlink2.MAV_TYPE_QUADROTOR,
                mavlink2.MAV_AUTOPILOT_ARDUPILOTMEGA,
                0,
                0,
                4,
            ).pack(uav_enc)
        )
        writer.write(
            uav_enc.global_position_int_encode(
                100, 504501000, 305234000, 130000, 30000, 0, 0, 0, 9000
            ).pack(uav_enc)
        )
        writer.write(
            uav_enc.autopilot_version_encode(
                MAV_PROTOCOL_CAPABILITY_FTP | 1,
                0,
                0,
                0,
                0,
                b"\x00" * 8,
                b"\x00" * 8,
                b"\x00" * 8,
                0,
                0,
                0,
                b"\x00" * 18,
            ).pack(uav_enc)
        )
        await writer.drain()

        parser = mavlink2.MAVLink(None)
        parser.robust_parsing = True
        try:
            while data := await asyncio.wait_for(reader.read(4096), timeout=1.0):
                for b in data:
                    msg = parser.parse_char(bytes((b,)))
                    if msg is not None:
                        received_by_sitl.append(msg.get_msgId())
                if len(received_by_sitl) >= 2:
                    sitl_ready.set()
                    break
        except TimeoutError:
            sitl_ready.set()
        finally:
            writer.close()

    sitl_server = await asyncio.start_server(fake_sitl, "127.0.0.1", 0)
    sitl_port = sitl_server.sockets[0].getsockname()[1]

    proxy = QgcMavlinkProxy(
        listen_host="127.0.0.1",
        listen_port=0,
        upstream_host="127.0.0.1",
        upstream_port=sitl_port,
    )
    await proxy.start()
    assert proxy._server is not None
    proxy_port = proxy._server.sockets[0].getsockname()[1]

    try:
        qgc_reader, qgc_writer = await asyncio.open_connection("127.0.0.1", proxy_port)

        # Read messages forwarded from fake SITL -> QGC
        parser = mavlink2.MAVLink(None)
        parser.robust_parsing = True
        from_uav = []
        raw = await asyncio.wait_for(qgc_reader.read(4096), timeout=2.0)
        for b in raw:
            msg = parser.parse_char(bytes((b,)))
            if msg is not None:
                from_uav.append(msg)

        # All forwarded messages must be from sysid=1 (sysid=255 dropped)
        assert all(m.get_srcSystem() == 1 for m in from_uav)
        av_msgs = [m for m in from_uav if m.get_type() == "AUTOPILOT_VERSION"]
        assert len(av_msgs) == 1
        assert (av_msgs[0].capabilities & MAV_PROTOCOL_CAPABILITY_FTP) == 0

        # Send FILE_TRANSFER_PROTOCOL (dropped), zero-rate REQUEST_DATA_STREAM (dropped),
        # and a valid HEARTBEAT (forwarded) from QGC -> SITL
        qgc_enc = mavlink2.MAVLink(None, srcSystem=255, srcComponent=190)
        qgc_writer.write(
            qgc_enc.file_transfer_protocol_encode(0, 1, 1, bytes(251)).pack(qgc_enc)
        )
        qgc_writer.write(
            qgc_enc.request_data_stream_encode(1, 1, 0, 0, 0).pack(qgc_enc)
        )
        qgc_writer.write(
            qgc_enc.heartbeat_encode(
                mavlink2.MAV_TYPE_GCS,
                mavlink2.MAV_AUTOPILOT_INVALID,
                0,
                0,
                0,
            ).pack(qgc_enc)
        )
        await qgc_writer.drain()

        await asyncio.wait_for(sitl_ready.wait(), timeout=2.0)
        assert 110 not in received_by_sitl
        assert 0 in received_by_sitl

        qgc_writer.close()
    finally:
        await proxy.stop()
        sitl_server.close()
        with contextlib.suppress(Exception):
            await sitl_server.wait_closed()

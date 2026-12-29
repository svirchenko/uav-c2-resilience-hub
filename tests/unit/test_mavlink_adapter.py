"""Loopback TCP contract tests for MavlinkAdapter (handshake, ACKs, RF & TIMESYNC)."""

import asyncio
import contextlib

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mavlink2

from uav_c2.domain.models import MissionWaypoint
from uav_c2.gateway.mavlink_adapter import MavlinkAdapter


async def _start_mock_ardupilot(
    mission_ack_result: int = 0,
    arm_ack_result: int = 0,
) -> tuple[asyncio.AbstractServer, int, list[int]]:
    """Start a lightweight mock ArduPilot TCP server speaking MAVLink 2."""
    received_msg_ids: list[int] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        enc = mavlink2.MAVLink(None, srcSystem=1, srcComponent=1)
        gcs_echo = mavlink2.MAVLink(None, srcSystem=255, srcComponent=0)
        parser = mavlink2.MAVLink(None)
        parser.robust_parsing = True
        armed_flag = 0

        async def telemetry_sender() -> None:
            try:
                while True:
                    # Echoed GCS heartbeat (must be ignored by MavlinkAdapter)
                    writer.write(
                        gcs_echo.heartbeat_encode(
                            mavlink2.MAV_TYPE_GCS,
                            mavlink2.MAV_AUTOPILOT_INVALID,
                            0,
                            0,
                            0,
                        ).pack(gcs_echo)
                    )
                    # Real UAV heartbeat
                    writer.write(
                        enc.heartbeat_encode(
                            mavlink2.MAV_TYPE_QUADROTOR,
                            mavlink2.MAV_AUTOPILOT_ARDUPILOTMEGA,
                            mavlink2.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | armed_flag,
                            4,  # GUIDED
                            4,
                        ).pack(enc)
                    )
                    writer.write(
                        enc.radio_status_encode(133, 130, 0, 57, 55, 0, 0).pack(enc)
                    )
                    writer.write(
                        enc.vfr_hud_encode(10.0, 11.5, 90, 50, 30.0, 0.0).pack(enc)
                    )
                    writer.write(
                        enc.sys_status_encode(0, 0, 0, 0, 12000, -1, 88, 0, 0, 0, 0, 0, 0).pack(
                            enc
                        )
                    )
                    writer.write(
                        enc.global_position_int_encode(
                            1000, 504501000, 305234000, 130000, 30000, 0, 0, 0, 9000
                        ).pack(enc)
                    )
                    await writer.drain()
                    await asyncio.sleep(0.05)
            except Exception:
                pass

        sender_task = asyncio.create_task(telemetry_sender())
        expected_mission_count = 0
        try:
            while data := await reader.read(4096):
                for msg in parser.parse_buffer(data) or []:
                    mid = msg.get_msgId()
                    received_msg_ids.append(mid)
                    if mid == mavlink2.MAVLINK_MSG_ID_TIMESYNC and msg.tc1 == 0:
                        writer.write(enc.timesync_encode(12345, msg.ts1).pack(enc))
                        await writer.drain()
                    elif mid == mavlink2.MAVLINK_MSG_ID_COMMAND_LONG:
                        cmd = int(msg.command)
                        if cmd == mavlink2.MAV_CMD_COMPONENT_ARM_DISARM:
                            if arm_ack_result == 0:
                                armed_flag = mavlink2.MAV_MODE_FLAG_SAFETY_ARMED
                            writer.write(
                                enc.command_ack_encode(cmd, arm_ack_result).pack(enc)
                            )
                        else:
                            writer.write(enc.command_ack_encode(cmd, 0).pack(enc))
                        await writer.drain()
                    elif mid == mavlink2.MAVLINK_MSG_ID_MISSION_COUNT:
                        expected_mission_count = int(msg.count)
                        writer.write(enc.mission_request_encode(254, 190, 0).pack(enc))
                        await writer.drain()
                    elif mid in (
                        mavlink2.MAVLINK_MSG_ID_MISSION_ITEM,
                        mavlink2.MAVLINK_MSG_ID_MISSION_ITEM_INT,
                    ):
                        next_seq = int(msg.seq) + 1
                        if next_seq < expected_mission_count:
                            writer.write(
                                enc.mission_request_encode(254, 190, next_seq).pack(enc)
                            )
                        else:
                            writer.write(
                                enc.mission_ack_encode(254, 190, mission_ack_result).pack(enc)
                            )
                        await writer.drain()
        except Exception:
            pass
        finally:
            sender_task.cancel()
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, received_msg_ids


@pytest.mark.asyncio
async def test_mavlink_adapter_telemetry_arm_takeoff_and_mission_handshake() -> None:
    server, port, received = await _start_mock_ardupilot(mission_ack_result=0)
    adapter = MavlinkAdapter(
        connection_url=f"tcp:127.0.0.1:{port}",
        uav_id="uav-sitl-test",
        connect_retries=3,
        ack_timeout_s=2.0,
    )
    frames = []

    async def reader_loop() -> None:
        async for frame in adapter.stream_telemetry():
            frames.append(frame)

    try:
        await adapter.connect()
        assert adapter.adapter_name == "ardupilot_mavlink"
        read_task = asyncio.create_task(reader_loop())

        # Wait for initial telemetry & trigger TIMESYNC probe
        await adapter.notify_gcs_heartbeat()
        for _ in range(40):
            if len(frames) >= 2 and frames[-1].measured_rtt_ms is not None:
                break
            await asyncio.sleep(0.05)

        assert len(frames) >= 2
        latest = frames[-1]
        assert latest.uav_id == "uav-sitl-test"
        assert latest.session_id == adapter.session_id
        assert latest.lat == pytest.approx(50.4501, abs=1e-4)
        assert latest.flight_mode == "GUIDED"
        assert latest.rssi_dbm is not None
        assert latest.noise_dbm is not None
        assert latest.measured_rtt_ms is not None and latest.measured_rtt_ms >= 0.0

        await adapter.takeoff(alt_m=30.0)
        await adapter.upload_and_start_mission(
            [
                MissionWaypoint(lat=50.4510, lon=30.5240, alt_m=30.0),
                MissionWaypoint(lat=50.4520, lon=30.5250, alt_m=30.0),
            ],
            auto_start=True,
        )
        assert mavlink2.MAVLINK_MSG_ID_MISSION_ITEM in received
        await adapter.return_to_launch()

        read_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await read_task
    finally:
        await adapter.close()
        server.close()
        with contextlib.suppress(Exception):
            await server.wait_closed()


@pytest.mark.asyncio
async def test_mavlink_adapter_aborts_on_rejected_mission_ack_and_arm() -> None:
    server, port, _ = await _start_mock_ardupilot(mission_ack_result=2, arm_ack_result=4)
    adapter = MavlinkAdapter(
        connection_url=f"tcp:127.0.0.1:{port}",
        uav_id="uav-reject-test",
        connect_retries=3,
        ack_timeout_s=2.0,
    )

    async def reader_loop() -> None:
        async for _ in adapter.stream_telemetry():
            pass

    try:
        await adapter.connect()
        read_task = asyncio.create_task(reader_loop())
        await asyncio.sleep(0.1)

        with pytest.raises(RuntimeError, match="rejected"):
            await adapter.arm()

        with pytest.raises(RuntimeError, match="MISSION_ACK=2"):
            await adapter.upload_and_start_mission(
                [MissionWaypoint(lat=50.4510, lon=30.5240, alt_m=30.0)]
            )

        read_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await read_task
    finally:
        await adapter.close()
        server.close()
        with contextlib.suppress(Exception):
            await server.wait_closed()

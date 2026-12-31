"""Integration and unit tests for GrpcEdgeAdapter, mTLS, replay reconciliation, and C2 wiring."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path

import grpc
import pytest

from uav_c2.config import Settings
from uav_c2.core.app import _build_adapter
from uav_c2.core.coordinator import C2Coordinator
from uav_c2.core.metrics import C2Metrics
from uav_c2.core.repository import MissionRepository
from uav_c2.core.ws_hub import WebSocketHub
from uav_c2.domain.link_fsm import LinkThresholds
from uav_c2.domain.models import LinkState, MissionWaypoint
from uav_c2.gateway.grpc_edge_adapter import GrpcEdgeAdapter, sign_edge_config
from uav_c2.gateway.proto import edge_link_pb2, edge_link_pb2_grpc

REPO_ROOT = Path(__file__).resolve().parents[1]
CERT_SCRIPT = REPO_ROOT / "scripts" / "gen_dev_certs.sh"


def _make_proto_frame(
    seq_id: int,
    *,
    session_id: str = "edge-sess-1",
    uav_id: str = "uav-alpha-01",
    replayed: bool = False,
    ts_ms: int | None = None,
    lat: float = 50.4501,
    lon: float = 30.5234,
) -> edge_link_pb2.TelemetryFrameProto:
    return edge_link_pb2.TelemetryFrameProto(
        seq_id=seq_id,
        session_id=session_id,
        timestamp_utc_ms=ts_ms if ts_ms is not None else int(time.time() * 1000) + seq_id,
        uav_id=uav_id,
        lat=lat,
        lon=lon,
        alt_rel_m=30.0,
        groundspeed_ms=10.0,
        heading_deg=90.0,
        battery_pct=92.0,
        flight_mode="AUTO",
        armed=True,
        replayed=replayed,
        rssi_dbm=-45.0,
        noise_dbm=-105.0,
        measured_rtt_ms=12.5,
    )


def test_sign_edge_config_deterministic_hmac() -> None:
    sig1 = sign_edge_config(
        version=2,
        telemetry_hz=20,
        max_buffer_frames=4000,
        max_buffer_bytes=8 * 1024 * 1024,
        heartbeat_timeout_ms=2000,
        secret_key=b"uav-edge-dev-hmac-secret-key-v1",
    )
    sig2 = sign_edge_config(
        version=2,
        telemetry_hz=20,
        max_buffer_frames=4000,
        max_buffer_bytes=8 * 1024 * 1024,
        heartbeat_timeout_ms=2000,
        secret_key=b"uav-edge-dev-hmac-secret-key-v1",
    )
    sig_other = sign_edge_config(
        version=3,
        telemetry_hz=20,
        max_buffer_frames=4000,
        max_buffer_bytes=8 * 1024 * 1024,
        heartbeat_timeout_ms=2000,
        secret_key=b"uav-edge-dev-hmac-secret-key-v1",
    )
    assert len(sig1) == 32
    assert sig1 == sig2
    assert sig1 != sig_other


def test_build_adapter_supports_grpc_edge() -> None:
    cfg = Settings(
        uav_adapter="grpc_edge",
        edge_grpc_bind="127.0.0.1:0",
        edge_grpc_insecure=True,
    )
    adapter = _build_adapter(cfg)
    assert adapter.adapter_name == "grpc_edge"


async def test_grpc_edge_adapter_requires_mtls_without_dev_flag() -> None:
    adapter = GrpcEdgeAdapter(bind_address="127.0.0.1:0", allow_insecure_dev=False)
    with pytest.raises(ValueError, match="mTLS paths"):
        await adapter.connect()


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")
async def test_grpc_edge_adapter_mtls_commands_health_and_ota(tmp_path: Path) -> None:
    cert_dir = tmp_path / "certs"
    await asyncio.to_thread(
        subprocess.run, ["bash", str(CERT_SCRIPT), str(cert_dir)], check=True
    )

    adapter = GrpcEdgeAdapter(
        uav_id="uav-alpha-01",
        bind_address="127.0.0.1:0",
        tls_ca_path=str(cert_dir / "ca.crt"),
        tls_cert_path=str(cert_dir / "server.crt"),
        tls_key_path=str(cert_dir / "server.key"),
        allow_insecure_dev=False,
        command_timeout_s=3.0,
    )
    repo = MissionRepository(str(tmp_path / "c2.db"))
    coord = C2Coordinator(
        uav_id="uav-alpha-01",
        adapter=adapter,
        repository=repo,
        ws_hub=WebSocketHub(),
        metrics=C2Metrics(),
        watchdog_interval_s=0.1,
    )
    await coord.start()

    ca_bytes = (cert_dir / "ca.crt").read_bytes()
    client_cert = (cert_dir / "client.crt").read_bytes()
    client_key = (cert_dir / "client.key").read_bytes()
    creds = grpc.ssl_channel_credentials(
        root_certificates=ca_bytes,
        private_key=client_key,
        certificate_chain=client_cert,
    )

    received_acks: list[tuple[str, int]] = []
    outbound: asyncio.Queue[edge_link_pb2.EdgeEvent | None] = asyncio.Queue()

    async def event_gen():
        while True:
            ev = await outbound.get()
            if ev is None:
                break
            yield ev

    try:
        async with grpc.aio.secure_channel(f"localhost:{adapter.bound_port}", creds) as channel:
            stub = edge_link_pb2_grpc.EdgeLinkServiceStub(channel)
            call = stub.LinkSession(event_gen())

            async def agent_rx() -> None:
                async for cmd in call:
                    kind = cmd.WhichOneof("payload")
                    if kind == "ack_telemetry_up_to":
                        ack = cmd.ack_telemetry_up_to
                        received_acks.append((ack.session_id, int(ack.seq_id)))
                    elif kind in ("arm", "takeoff", "upload_mission", "return_to_launch"):
                        await outbound.put(
                            edge_link_pb2.EdgeEvent(
                                command_ack=edge_link_pb2.CommandAck(
                                    command_id=cmd.command_id,
                                    accepted=True,
                                    detail=f"ok:{kind}",
                                    timestamp_utc_ms=int(time.time() * 1000),
                                )
                            )
                        )
                    elif kind == "apply_signed_config":
                        await outbound.put(
                            edge_link_pb2.EdgeEvent(
                                config_apply_result=edge_link_pb2.ConfigApplyResult(
                                    command_id=cmd.command_id,
                                    version=cmd.apply_signed_config.config.version,
                                    applied=True,
                                    rolled_back=False,
                                    detail="applied v2",
                                    timestamp_utc_ms=int(time.time() * 1000),
                                )
                            )
                        )

            rx_task = asyncio.create_task(agent_rx())

            # Emit AgentHealth and a 3-frame TelemetryBatch over mTLS
            await outbound.put(
                edge_link_pb2.EdgeEvent(
                    agent_health=edge_link_pb2.AgentHealth(
                        uav_id="uav-alpha-01",
                        session_id="mtls-sess",
                        store_depth=0,
                        evicted_total=0,
                        replayed_total=0,
                        rss_bytes=8_000_000,
                        active_config_version=1,
                        timestamp_utc_ms=int(time.time() * 1000),
                    )
                )
            )
            await outbound.put(
                edge_link_pb2.EdgeEvent(
                    telemetry_batch=edge_link_pb2.TelemetryBatch(
                        frames=[
                            _make_proto_frame(1, session_id="mtls-sess"),
                            _make_proto_frame(2, session_id="mtls-sess"),
                            _make_proto_frame(3, session_id="mtls-sess"),
                        ]
                    )
                )
            )

            for _ in range(40):
                if await repo.count_telemetry("uav-alpha-01") == 3 and received_acks:
                    break
                await asyncio.sleep(0.05)

            assert await repo.count_telemetry("uav-alpha-01") == 3
            assert ("mtls-sess", 3) in received_acks
            assert adapter.last_agent_health is not None
            assert adapter.last_agent_health["rss_bytes"] == 8_000_000
            assert coord.get_snapshot().link_state == LinkState.CONNECTED

            # Commands routed cleanly via C2Coordinator -> GrpcEdgeAdapter -> agent
            takeoff_res = await coord.takeoff(30.0)
            assert takeoff_res.accepted

            mission_res = await coord.start_mission(
                [MissionWaypoint(lat=50.451, lon=30.524, alt_m=35.0)]
            )
            assert mission_res.accepted

            rtl_res = await coord.return_to_launch()
            assert rtl_res.accepted

            # Signed OTA config update round-trip
            ota_res = await adapter.apply_signed_config(
                version=2,
                telemetry_hz=15,
                max_buffer_frames=3000,
                max_buffer_bytes=4 * 1024 * 1024,
                heartbeat_timeout_ms=2500,
                secret_key=b"uav-edge-dev-hmac-secret-key-v1",
            )
            assert ota_res["applied"] is True
            assert ota_res["version"] == 2

            await outbound.put(None)
            await asyncio.wait_for(rx_task, timeout=2.0)
    finally:
        await coord.stop()


async def test_grpc_edge_disconnect_buffer_reconnect_zero_loss_zero_duplicates(
    tmp_path: Path,
) -> None:
    """Simulates edge blackout, durable buffering, duplicate-safe replay, and reconnect."""
    adapter = GrpcEdgeAdapter(
        uav_id="uav-alpha-01",
        bind_address="127.0.0.1:0",
        allow_insecure_dev=True,
    )
    repo = MissionRepository(str(tmp_path / "c2_replay.db"))
    coord = C2Coordinator(
        uav_id="uav-alpha-01",
        adapter=adapter,
        repository=repo,
        ws_hub=WebSocketHub(),
        metrics=C2Metrics(),
        thresholds=LinkThresholds(
            degraded_age_s=0.15,
            lost_age_s=0.35,
            failsafe_rtl_age_s=2.0,
        ),
        watchdog_interval_s=0.05,
    )
    await coord.start()

    base_ts = int(time.time() * 1000)

    async def run_edge_session(
        batches: list[list[edge_link_pb2.TelemetryFrameProto]],
    ) -> list[tuple[str, int]]:
        acks: list[tuple[str, int]] = []
        q: asyncio.Queue[edge_link_pb2.EdgeEvent | None] = asyncio.Queue()

        async def gen():
            while True:
                item = await q.get()
                if item is None:
                    break
                yield item

        async with grpc.aio.insecure_channel(f"127.0.0.1:{adapter.bound_port}") as ch:
            stub = edge_link_pb2_grpc.EdgeLinkServiceStub(ch)
            call = stub.LinkSession(gen())

            async def reader() -> None:
                async for cmd in call:
                    if cmd.WhichOneof("payload") == "ack_telemetry_up_to":
                        ack = cmd.ack_telemetry_up_to
                        acks.append((ack.session_id, int(ack.seq_id)))

            rtask = asyncio.create_task(reader())
            for batch in batches:
                await q.put(
                    edge_link_pb2.EdgeEvent(
                        telemetry_batch=edge_link_pb2.TelemetryBatch(frames=batch)
                    )
                )
                target_seq = max(int(f.seq_id) for f in batch)
                for _ in range(40):
                    if any(seq >= target_seq for _, seq in acks):
                        break
                    await asyncio.sleep(0.025)
            await q.put(None)
            await asyncio.wait_for(rtask, timeout=2.0)
        return acks

    try:
        # Phase 1: Live frames 1..10
        acks_1 = await run_edge_session(
            [
                [
                    _make_proto_frame(seq, session_id="s1", ts_ms=base_ts + seq * 100)
                    for seq in range(1, 11)
                ]
            ]
        )
        assert ("s1", 10) in acks_1
        assert await repo.count_telemetry("uav-alpha-01") == 10

        # Phase 2: Disconnected blackout -> coordinator transitions to LINK_LOST
        for _ in range(30):
            if coord.get_snapshot().link_state == LinkState.LINK_LOST:
                break
            await asyncio.sleep(0.05)
        assert coord.get_snapshot().link_state == LinkState.LINK_LOST

        # Phase 3: Reconnect with overlapping replay (seq 8..35, replayed=True) + live 36..40
        replay_frames = [
            _make_proto_frame(seq, session_id="s1", replayed=True, ts_ms=base_ts + seq * 100)
            for seq in range(8, 36)
        ]
        live_frames = [
            _make_proto_frame(seq, session_id="s1", replayed=False, ts_ms=base_ts + seq * 100)
            for seq in range(36, 41)
        ]
        acks_2 = await run_edge_session([replay_frames, live_frames])
        assert ("s1", 35) in acks_2
        assert ("s1", 40) in acks_2

        # Wait briefly for all frames to settle
        for _ in range(20):
            if await repo.count_telemetry("uav-alpha-01") == 40:
                break
            await asyncio.sleep(0.05)

        # Verify 0 loss, 0 duplicates, recovered state, accurate replay counter & latest seq=40
        assert await repo.count_telemetry("uav-alpha-01") == 40
        snap = coord.get_snapshot()
        assert snap.link_state == LinkState.CONNECTED
        assert snap.total_replayed_frames == len(replay_frames)
        assert snap.last_telemetry is not None
        assert snap.last_telemetry.seq_id == 40
    finally:
        await coord.stop()


async def test_grpc_edge_long_replay_refreshes_liveliness_and_bypasses_sw_ew(
    tmp_path: Path,
) -> None:
    """Multi-tick replay keeps link CONNECTED (no watchdog flap) and ignores software EW."""
    adapter = GrpcEdgeAdapter(
        uav_id="uav-alpha-01",
        bind_address="127.0.0.1:0",
        allow_insecure_dev=True,
    )
    repo = MissionRepository(str(tmp_path / "c2_long_replay.db"))
    coord = C2Coordinator(
        uav_id="uav-alpha-01",
        adapter=adapter,
        repository=repo,
        ws_hub=WebSocketHub(),
        metrics=C2Metrics(),
        thresholds=LinkThresholds(
            degraded_age_s=0.12,
            lost_age_s=0.25,
            failsafe_rtl_age_s=2.0,
        ),
        watchdog_interval_s=0.04,
    )
    await coord.start()

    # Enable software EW blackout to ensure grpc_edge bypasses in-process drops so
    # AckTelemetryUpTo never acknowledges unpersisted frames.
    coord.trigger_blackout(duration_s=30.0)

    base_ts = int(time.time() * 1000)
    acks: list[tuple[str, int]] = []
    q: asyncio.Queue[edge_link_pb2.EdgeEvent | None] = asyncio.Queue()

    async def gen():
        while True:
            item = await q.get()
            if item is None:
                break
            yield item

    try:
        async with grpc.aio.insecure_channel(f"127.0.0.1:{adapter.bound_port}") as ch:
            stub = edge_link_pb2_grpc.EdgeLinkServiceStub(ch)
            call = stub.LinkSession(gen())

            async def reader() -> None:
                async for cmd in call:
                    if cmd.WhichOneof("payload") == "ack_telemetry_up_to":
                        ack = cmd.ack_telemetry_up_to
                        acks.append((ack.session_id, int(ack.seq_id)))

            rtask = asyncio.create_task(reader())

            # Stream 8 replayed batches spaced 0.06s apart (~0.48s total > lost_age_s=0.25s).
            for seq in range(1, 9):
                await q.put(
                    edge_link_pb2.EdgeEvent(
                        telemetry_batch=edge_link_pb2.TelemetryBatch(
                            frames=[
                                _make_proto_frame(
                                    seq,
                                    session_id="long-replay",
                                    replayed=True,
                                    ts_ms=base_ts + seq * 100,
                                )
                            ]
                        )
                    )
                )
                for _ in range(40):
                    if ("long-replay", seq) in acks:
                        break
                    await asyncio.sleep(0.01)
                assert ("long-replay", seq) in acks
                assert await repo.count_telemetry("uav-alpha-01") == seq
                snap = coord.get_snapshot()
                assert snap.link_state == LinkState.CONNECTED
                assert snap.heartbeat_age_s is not None
                assert snap.heartbeat_age_s < 0.12
                await asyncio.sleep(0.06)

            # Live frame under software EW blackout must also persist & ACK in grpc_edge mode.
            await q.put(
                edge_link_pb2.EdgeEvent(
                    telemetry_batch=edge_link_pb2.TelemetryBatch(
                        frames=[
                            _make_proto_frame(
                                9,
                                session_id="long-replay",
                                replayed=False,
                                ts_ms=base_ts + 900,
                            )
                        ]
                    )
                )
            )
            for _ in range(40):
                if ("long-replay", 9) in acks:
                    break
                await asyncio.sleep(0.01)
            assert ("long-replay", 9) in acks
            assert await repo.count_telemetry("uav-alpha-01") == 9

            await q.put(None)
            await asyncio.wait_for(rtask, timeout=2.0)

        incidents = await repo.list_incidents(limit=20)
        to_states = [str(item["to_state"]) for item in incidents]
        assert LinkState.DEGRADED.value not in to_states
        assert LinkState.LINK_LOST.value not in to_states
    finally:
        await coord.stop()

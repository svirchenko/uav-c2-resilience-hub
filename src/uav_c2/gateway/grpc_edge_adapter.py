"""Hexagonal gRPC/Protobuf + mTLS server adapter for C++20 edge-agent companion daemons."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import struct
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import grpc

from uav_c2.domain.models import MissionWaypoint, TelemetryFrame
from uav_c2.gateway.proto import edge_link_pb2, edge_link_pb2_grpc

logger = logging.getLogger(__name__)


def _load_mtls_materials(
    ca_path: str, cert_path: str, key_path: str
) -> tuple[bytes, bytes, bytes]:
    return (
        Path(ca_path).read_bytes(),
        Path(cert_path).read_bytes(),
        Path(key_path).read_bytes(),
    )


def sign_edge_config(
    *,
    version: int,
    telemetry_hz: int,
    max_buffer_frames: int,
    max_buffer_bytes: int,
    heartbeat_timeout_ms: int,
    secret_key: bytes,
) -> bytes:
    """Compute canonical HMAC-SHA256 signature matching C++20 SignedConfigVerifier."""
    canonical = struct.pack(
        ">IIQQI",
        version,
        telemetry_hz,
        max_buffer_frames,
        max_buffer_bytes,
        heartbeat_timeout_ms,
    )
    return hmac.new(secret_key, canonical, hashlib.sha256).digest()


def proto_to_telemetry_frame(proto: Any) -> TelemetryFrame:
    """Convert uav_edge.v1.TelemetryFrameProto into immutable domain TelemetryFrame."""
    return TelemetryFrame(
        seq_id=int(proto.seq_id),
        session_id=str(proto.session_id) or "default",
        timestamp_utc=datetime.fromtimestamp(int(proto.timestamp_utc_ms) / 1000.0, tz=UTC),
        uav_id=str(proto.uav_id),
        lat=float(proto.lat),
        lon=float(proto.lon),
        alt_rel_m=float(proto.alt_rel_m),
        groundspeed_ms=float(proto.groundspeed_ms),
        heading_deg=float(proto.heading_deg) % 360.0,
        battery_pct=float(proto.battery_pct),
        flight_mode=str(proto.flight_mode) or "UNKNOWN",
        armed=bool(proto.armed),
        replayed=bool(proto.replayed),
        rssi_dbm=float(proto.rssi_dbm) if proto.HasField("rssi_dbm") else None,
        noise_dbm=float(proto.noise_dbm) if proto.HasField("noise_dbm") else None,
        measured_rtt_ms=(
            float(proto.measured_rtt_ms) if proto.HasField("measured_rtt_ms") else None
        ),
    )


class _EdgeLinkServicer(edge_link_pb2_grpc.EdgeLinkServiceServicer):
    """gRPC servicer delegating bi-directional LinkSession streams to GrpcEdgeAdapter."""

    def __init__(self, adapter: GrpcEdgeAdapter) -> None:
        self._adapter = adapter

    async def LinkSession(
        self,
        request_iterator: AsyncIterator[Any],
        context: grpc.aio.ServicerContext[Any, Any],
    ) -> AsyncIterator[Any]:
        async for cmd in self._adapter._handle_link_session(request_iterator, context):
            yield cmd


class GrpcEdgeAdapter:
    """UavLinkProtocol implementation receiving outbound gRPC/mTLS streams from edge-agent."""

    def __init__(
        self,
        uav_id: str = "uav-alpha-01",
        bind_address: str = "0.0.0.0:50051",
        tls_ca_path: str | None = None,
        tls_cert_path: str | None = None,
        tls_key_path: str | None = None,
        allow_insecure_dev: bool = False,
        command_timeout_s: float = 5.0,
    ) -> None:
        self._uav_id = uav_id
        self._bind_address = bind_address
        self._tls_ca_path = tls_ca_path
        self._tls_cert_path = tls_cert_path
        self._tls_key_path = tls_key_path
        self._allow_insecure_dev = allow_insecure_dev
        self._command_timeout_s = command_timeout_s

        self._server: grpc.aio.Server | None = None
        self._bound_port: int = 0
        self._running = False

        self._telemetry_queue: asyncio.Queue[
            tuple[TelemetryFrame, tuple[str, int] | None] | None
        ] = asyncio.Queue()
        self._active_cmd_queue: asyncio.Queue[Any | None] | None = None
        self._cmd_waiters: dict[str, asyncio.Future[tuple[bool, str]]] = {}
        self._cfg_waiters: dict[str, asyncio.Future[dict[str, object]]] = {}
        self._last_agent_health: dict[str, object] | None = None

    @property
    def adapter_name(self) -> str:
        return "grpc_edge"

    @property
    def bound_port(self) -> int:
        return self._bound_port

    @property
    def is_agent_connected(self) -> bool:
        return self._active_cmd_queue is not None

    @property
    def last_agent_health(self) -> dict[str, object] | None:
        return self._last_agent_health

    async def connect(self) -> None:
        if self._server is not None:
            return
        self._running = True
        self._telemetry_queue = asyncio.Queue()

        server = grpc.aio.server(
            options=[
                ("grpc.keepalive_permit_without_calls", 1),
                ("grpc.http2.min_recv_ping_interval_without_data_ms", 1000),
                ("grpc.http2.max_ping_strikes", 0),
            ]
        )
        edge_link_pb2_grpc.add_EdgeLinkServiceServicer_to_server(_EdgeLinkServicer(self), server)

        if self._allow_insecure_dev:
            self._bound_port = server.add_insecure_port(self._bind_address)
            logger.warning(
                "GrpcEdgeAdapter listening INSECURE (dev mode) on %s (port=%d)",
                self._bind_address,
                self._bound_port,
            )
        else:
            if not (self._tls_ca_path and self._tls_cert_path and self._tls_key_path):
                raise ValueError(
                    "mTLS paths (EDGE_GRPC_TLS_CA, EDGE_GRPC_TLS_CERT, EDGE_GRPC_TLS_KEY) "
                    "are required unless EDGE_GRPC_INSECURE=true"
                )
            ca_bytes, cert_bytes, key_bytes = await asyncio.to_thread(
                _load_mtls_materials,
                self._tls_ca_path,
                self._tls_cert_path,
                self._tls_key_path,
            )
            creds = grpc.ssl_server_credentials(
                [(key_bytes, cert_bytes)],
                root_certificates=ca_bytes,
                require_client_auth=True,
            )
            self._bound_port = server.add_secure_port(self._bind_address, creds)
            logger.info(
                "GrpcEdgeAdapter listening with mTLS on %s (port=%d)",
                self._bind_address,
                self._bound_port,
            )

        if self._bound_port <= 0:
            raise RuntimeError(f"Failed to bind gRPC server on {self._bind_address}")

        await server.start()
        self._server = server

    async def close(self) -> None:
        self._running = False
        if self._active_cmd_queue is not None:
            with contextlib.suppress(asyncio.QueueFull):
                self._active_cmd_queue.put_nowait(None)
            self._active_cmd_queue = None

        for fut in self._cmd_waiters.values():
            if not fut.done():
                fut.cancel()
        self._cmd_waiters.clear()

        for cfg_fut in self._cfg_waiters.values():
            if not cfg_fut.done():
                cfg_fut.cancel()
        self._cfg_waiters.clear()

        await self._telemetry_queue.put(None)

        if self._server is not None:
            await self._server.stop(grace=0.5)
            self._server = None
            self._bound_port = 0

    async def _handle_link_session(
        self,
        request_iterator: AsyncIterator[Any],
        context: grpc.aio.ServicerContext[Any, Any],
    ) -> AsyncIterator[Any]:
        peer = context.peer()
        logger.info("Edge companion agent connected via gRPC LinkSession (peer=%s)", peer)

        cmd_queue: asyncio.Queue[Any | None] = asyncio.Queue()
        previous = self._active_cmd_queue
        self._active_cmd_queue = cmd_queue
        if previous is not None:
            with contextlib.suppress(asyncio.QueueFull):
                previous.put_nowait(None)

        async def _reader() -> None:
            try:
                async for event in request_iterator:
                    which = event.WhichOneof("payload")
                    if which == "telemetry_batch":
                        frames = list(event.telemetry_batch.frames)
                        if not frames:
                            continue
                        batch_session = frames[-1].session_id or "default"
                        batch_max_seq = max(int(f.seq_id) for f in frames)
                        for idx, proto_frame in enumerate(frames):
                            domain_frame = proto_to_telemetry_frame(proto_frame)
                            ack_info = (
                                (batch_session, batch_max_seq)
                                if idx == len(frames) - 1
                                else None
                            )
                            await self._telemetry_queue.put((domain_frame, ack_info))
                    elif which == "command_ack":
                        ack = event.command_ack
                        fut = self._cmd_waiters.get(ack.command_id)
                        if fut is not None and not fut.done():
                            fut.set_result((bool(ack.accepted), str(ack.detail)))
                    elif which == "config_apply_result":
                        res = event.config_apply_result
                        cfg_fut = self._cfg_waiters.get(res.command_id)
                        if cfg_fut is not None and not cfg_fut.done():
                            cfg_fut.set_result(
                                {
                                    "command_id": str(res.command_id),
                                    "version": int(res.version),
                                    "applied": bool(res.applied),
                                    "rolled_back": bool(res.rolled_back),
                                    "detail": str(res.detail),
                                    "timestamp_utc_ms": int(res.timestamp_utc_ms),
                                }
                            )
                    elif which == "agent_health":
                        health = event.agent_health
                        self._last_agent_health = {
                            "uav_id": str(health.uav_id),
                            "session_id": str(health.session_id),
                            "store_depth": int(health.store_depth),
                            "evicted_total": int(health.evicted_total),
                            "replayed_total": int(health.replayed_total),
                            "rss_bytes": int(health.rss_bytes),
                            "active_config_version": int(health.active_config_version),
                            "timestamp_utc_ms": int(health.timestamp_utc_ms),
                        }
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.info("EdgeLinkSession reader ended (peer=%s): %s", peer, exc)
            finally:
                await cmd_queue.put(None)

        reader_task = asyncio.create_task(_reader(), name="grpc-edge-reader")
        try:
            # Send immediate GCS heartbeat so edge-agent watchdog marks uplink healthy at once.
            await self._enqueue_command(
                cmd_queue,
                edge_link_pb2.C2Command(
                    command_id=uuid.uuid4().hex[:12],
                    issued_at_utc_ms=int(time.time() * 1000),
                    gcs_heartbeat=edge_link_pb2.GcsHeartbeat(
                        sent_at_utc_ms=int(time.time() * 1000)
                    ),
                ),
            )
            while self._running:
                cmd = await cmd_queue.get()
                if cmd is None:
                    break
                yield cmd
        finally:
            reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader_task
            if self._active_cmd_queue is cmd_queue:
                self._active_cmd_queue = None
            logger.info("Edge companion agent disconnected (peer=%s)", peer)

    async def _enqueue_command(
        self, queue: asyncio.Queue[Any | None], cmd: Any
    ) -> None:
        await queue.put(cmd)

    async def _send_ack(self, session_id: str, seq_id: int) -> None:
        queue = self._active_cmd_queue
        if queue is None:
            return
        cmd = edge_link_pb2.C2Command(
            command_id=uuid.uuid4().hex[:12],
            issued_at_utc_ms=int(time.time() * 1000),
            ack_telemetry_up_to=edge_link_pb2.AckTelemetryUpTo(
                session_id=session_id,
                seq_id=seq_id,
            ),
        )
        await queue.put(cmd)

    async def _send_command_and_await_ack(self, cmd: Any) -> None:
        queue = self._active_cmd_queue
        if queue is None:
            raise RuntimeError("No edge-agent connected on gRPC uplink")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[bool, str]] = loop.create_future()
        self._cmd_waiters[cmd.command_id] = fut
        try:
            await queue.put(cmd)
            accepted, detail = await asyncio.wait_for(fut, timeout=self._command_timeout_s)
            if not accepted:
                raise RuntimeError(f"Edge agent rejected command: {detail}")
        except TimeoutError:
            raise RuntimeError(
                f"Timed out waiting for CommandAck from edge-agent (cmd={cmd.command_id})"
            ) from None
        finally:
            self._cmd_waiters.pop(cmd.command_id, None)

    async def notify_gcs_heartbeat(self) -> None:
        queue = self._active_cmd_queue
        if queue is None:
            return
        now_ms = int(time.time() * 1000)
        await queue.put(
            edge_link_pb2.C2Command(
                command_id=uuid.uuid4().hex[:12],
                issued_at_utc_ms=now_ms,
                gcs_heartbeat=edge_link_pb2.GcsHeartbeat(sent_at_utc_ms=now_ms),
            )
        )

    async def arm(self) -> None:
        await self._send_command_and_await_ack(
            edge_link_pb2.C2Command(
                command_id=uuid.uuid4().hex[:12],
                issued_at_utc_ms=int(time.time() * 1000),
                arm=edge_link_pb2.ArmCommand(),
            )
        )

    async def takeoff(self, alt_m: float = 30.0) -> None:
        await self._send_command_and_await_ack(
            edge_link_pb2.C2Command(
                command_id=uuid.uuid4().hex[:12],
                issued_at_utc_ms=int(time.time() * 1000),
                takeoff=edge_link_pb2.TakeoffCommand(alt_m=alt_m),
            )
        )

    async def upload_and_start_mission(
        self,
        waypoints: list[MissionWaypoint],
        auto_start: bool = True,
    ) -> None:
        wp_protos = [
            edge_link_pb2.MissionWaypointProto(
                lat=wp.lat,
                lon=wp.lon,
                alt_m=wp.alt_m,
                speed_ms=wp.speed_ms,
            )
            for wp in waypoints
        ]
        await self._send_command_and_await_ack(
            edge_link_pb2.C2Command(
                command_id=uuid.uuid4().hex[:12],
                issued_at_utc_ms=int(time.time() * 1000),
                upload_mission=edge_link_pb2.UploadMissionCommand(
                    waypoints=wp_protos,
                    auto_start=auto_start,
                ),
            )
        )

    async def return_to_launch(self) -> None:
        await self._send_command_and_await_ack(
            edge_link_pb2.C2Command(
                command_id=uuid.uuid4().hex[:12],
                issued_at_utc_ms=int(time.time() * 1000),
                return_to_launch=edge_link_pb2.ReturnToLaunchCommand(),
            )
        )

    async def apply_signed_config(
        self,
        *,
        version: int,
        telemetry_hz: int,
        max_buffer_frames: int,
        max_buffer_bytes: int,
        heartbeat_timeout_ms: int,
        secret_key: bytes,
        key_id: str = "dev-key-1",
    ) -> dict[str, object]:
        """Sign and transmit an OTA runtime config update and await ConfigApplyResult."""
        queue = self._active_cmd_queue
        if queue is None:
            raise RuntimeError("No edge-agent connected on gRPC uplink")
        sig = sign_edge_config(
            version=version,
            telemetry_hz=telemetry_hz,
            max_buffer_frames=max_buffer_frames,
            max_buffer_bytes=max_buffer_bytes,
            heartbeat_timeout_ms=heartbeat_timeout_ms,
            secret_key=secret_key,
        )
        cmd_id = uuid.uuid4().hex[:12]
        cmd = edge_link_pb2.C2Command(
            command_id=cmd_id,
            issued_at_utc_ms=int(time.time() * 1000),
            apply_signed_config=edge_link_pb2.ApplySignedConfigCommand(
                config=edge_link_pb2.SignedConfigPayload(
                    version=version,
                    telemetry_hz=telemetry_hz,
                    max_buffer_frames=max_buffer_frames,
                    max_buffer_bytes=max_buffer_bytes,
                    heartbeat_timeout_ms=heartbeat_timeout_ms,
                ),
                signature=sig,
                key_id=key_id,
            ),
        )
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, object]] = loop.create_future()
        self._cfg_waiters[cmd_id] = fut
        try:
            await queue.put(cmd)
            return await asyncio.wait_for(fut, timeout=self._command_timeout_s)
        except TimeoutError:
            raise RuntimeError(
                f"Timed out waiting for ConfigApplyResult (cmd={cmd_id})"
            ) from None
        finally:
            self._cfg_waiters.pop(cmd_id, None)

    async def stream_telemetry(self) -> AsyncIterator[TelemetryFrame]:
        """Yield telemetry frames and emit durable AckTelemetryUpTo after persistence."""
        while self._running:
            item = await self._telemetry_queue.get()
            if item is None:
                break
            frame, ack_info = item
            yield frame
            if ack_info is not None:
                await self._send_ack(ack_info[0], ack_info[1])

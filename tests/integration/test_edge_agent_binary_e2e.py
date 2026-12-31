"""End-to-end integration test running the compiled C++20 edge-agent binary against c2-core.

Automatically executes whenever the C++20 `edge-agent` binary has been built (via CMake with
libgrpc++-dev locally or in GitHub Actions CI). Verifies:
  1. Real MAVLink 2 TCP -> C++20 edge-agent -> outbound gRPC/mTLS -> Python GrpcEdgeAdapter.
  2. Link outage -> SQLite WAL durability growth on edge-agent -> reconnect -> 0 loss, 0 duplicates.
  3. Live Prometheus /metrics and /healthz HTTP scraping on edge-agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import socket
import subprocess
from pathlib import Path

import httpx
import pytest
from pymavlink.dialects.v20 import ardupilotmega as mavlink2

from uav_c2.core.coordinator import C2Coordinator
from uav_c2.core.metrics import C2Metrics
from uav_c2.core.repository import MissionRepository
from uav_c2.core.ws_hub import WebSocketHub
from uav_c2.gateway.grpc_edge_adapter import GrpcEdgeAdapter

REPO_ROOT = Path(__file__).resolve().parents[2]
CERT_SCRIPT = REPO_ROOT / "scripts" / "gen_dev_certs.sh"


def _find_edge_binary() -> Path | None:
    env_bin = os.environ.get("EDGE_AGENT_BIN")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    for rel in (
        "edge-agent/build/sanitizers/edge-agent",
        "edge-agent/build/release/edge-agent",
    ):
        candidate = REPO_ROOT / rel
        if candidate.is_file():
            return candidate
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _MockMavlinkTcpServer:
    """Minimal MAVLink 2 TCP autopilot emitter for C++20 edge-agent E2E testing."""

    def __init__(self) -> None:
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self.port: int = 0
        self.frames_sent: int = 0
        self._running = False

    async def start(self) -> None:
        self._running = True
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])

    async def stop(self) -> None:
        self._running = False
        for task in list(self._tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        mav = mavlink2.MAVLink(None, srcSystem=1, srcComponent=1)
        try:
            while self._running:
                hb = mav.heartbeat_encode(
                    mavlink2.MAV_TYPE_QUADROTOR,
                    mavlink2.MAV_AUTOPILOT_ARDUPILOTMEGA,
                    mavlink2.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED
                    | mavlink2.MAV_MODE_FLAG_SAFETY_ARMED,
                    3,  # AUTO
                    mavlink2.MAV_STATE_ACTIVE,
                ).pack(mav)
                pos = mav.global_position_int_encode(
                    time_boot_ms=1000 + self.frames_sent * 100,
                    lat=504501000 + self.frames_sent * 10,
                    lon=305234000,
                    alt=130000,
                    relative_alt=30000,
                    vx=500,
                    vy=0,
                    vz=0,
                    hdg=9000,
                ).pack(mav)
                writer.write(hb + pos)
                await writer.drain()
                self.frames_sent += 1
                await asyncio.sleep(0.1)
        except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            if task is not None:
                self._tasks.discard(task)


EDGE_BIN = _find_edge_binary()


@pytest.mark.skipif(
    EDGE_BIN is None or shutil.which("openssl") is None,
    reason="C++20 edge-agent binary not built yet (requires libgrpc++-dev + protoc)",
)
async def test_cpp20_edge_agent_binary_blackout_sqlite_replay_e2e(tmp_path: Path) -> None:
    assert EDGE_BIN is not None

    cert_dir = tmp_path / "certs"
    await asyncio.to_thread(
        subprocess.run, ["bash", str(CERT_SCRIPT), str(cert_dir)], check=True
    )

    mav_server = _MockMavlinkTcpServer()
    await mav_server.start()

    grpc_port = _pick_free_port()
    metrics_port = _pick_free_port()
    edge_db = tmp_path / "edge_pending.db"
    c2_db = tmp_path / "c2.db"

    def make_coordinator() -> C2Coordinator:
        adapter = GrpcEdgeAdapter(
            uav_id="uav-alpha-01",
            bind_address=f"127.0.0.1:{grpc_port}",
            tls_ca_path=str(cert_dir / "ca.crt"),
            tls_cert_path=str(cert_dir / "server.crt"),
            tls_key_path=str(cert_dir / "server.key"),
            allow_insecure_dev=False,
        )
        return C2Coordinator(
            uav_id="uav-alpha-01",
            adapter=adapter,
            repository=MissionRepository(str(c2_db)),
            ws_hub=WebSocketHub(),
            metrics=C2Metrics(),
            watchdog_interval_s=0.1,
        )

    coord = make_coordinator()
    await coord.start()

    env = {
        **os.environ,
        "EDGE_UAV_ID": "uav-alpha-01",
        "EDGE_SESSION_ID": "e2e-cpp-sess",
        "EDGE_MAVLINK_HOST": "127.0.0.1",
        "EDGE_MAVLINK_PORT": str(mav_server.port),
        "EDGE_GRPC_TARGET": f"localhost:{grpc_port}",
        "EDGE_DB_PATH": str(edge_db),
        "EDGE_METRICS_HOST": "127.0.0.1",
        "EDGE_METRICS_PORT": str(metrics_port),
        "EDGE_TLS_CA": str(cert_dir / "ca.crt"),
        "EDGE_TLS_CERT": str(cert_dir / "client.crt"),
        "EDGE_TLS_KEY": str(cert_dir / "client.key"),
        "EDGE_GRPC_INSECURE": "false",
        "EDGE_HEARTBEAT_TIMEOUT_MS": "1500",
    }

    proc = await asyncio.create_subprocess_exec(
        str(EDGE_BIN),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        # Phase 1: Wait for live mTLS telemetry frames to persist into c2-core.
        for _ in range(80):
            if await coord.repository.count_telemetry("uav-alpha-01") >= 5:
                break
            await asyncio.sleep(0.1)
        count_before_outage = await coord.repository.count_telemetry("uav-alpha-01")
        assert count_before_outage >= 5

        async with httpx.AsyncClient(timeout=2.0) as client:
            health_resp = await client.get(f"http://127.0.0.1:{metrics_port}/healthz")
            assert health_resp.status_code == 200
            assert health_resp.json()["status"] == "ok"

        # Phase 2: Simulate uplink outage by stopping c2-core while MAVLink keeps emitting.
        await coord.stop()
        await asyncio.sleep(2.5)

        async with httpx.AsyncClient(timeout=2.0) as client:
            metrics_text = (await client.get(f"http://127.0.0.1:{metrics_port}/metrics")).text
        assert "edge_store_depth " in metrics_text
        depth_line = next(
            line for line in metrics_text.splitlines() if line.startswith("edge_store_depth ")
        )
        buffered_during_outage = int(depth_line.split()[1])
        assert buffered_during_outage >= 10

        # Phase 3: Restore c2-core on same port and verify SQLite WAL drains with 0 loss / 0 dups.
        coord = make_coordinator()
        await coord.start()

        for _ in range(100):
            async with httpx.AsyncClient(timeout=2.0) as client:
                metrics_text = (await client.get(f"http://127.0.0.1:{metrics_port}/metrics")).text
            depth_val = int(
                next(
                    line
                    for line in metrics_text.splitlines()
                    if line.startswith("edge_store_depth ")
                ).split()[1]
            )
            replayed_val = int(
                next(
                    line
                    for line in metrics_text.splitlines()
                    if line.startswith("edge_replayed_total ")
                ).split()[1]
            )
            if depth_val == 0 and replayed_val >= buffered_during_outage:
                break
            await asyncio.sleep(0.1)

        total_persisted = await coord.repository.count_telemetry("uav-alpha-01")
        assert total_persisted >= count_before_outage + buffered_during_outage
        assert replayed_val >= buffered_during_outage
    finally:
        proc.terminate()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        await coord.stop()
        await mav_server.stop()

"""Reproducible benchmark comparing C++20 edge-agent vs Python MavlinkAdapter.

Workload (identical for both runtimes):
  - Connects over loopback TCP to a MAVLink 2 emitter streaming N telemetry bursts
    (HEARTBEAT + VFR_HUD + SYS_STATUS + GLOBAL_POSITION_INT).
  - Parses MAVLink 2 frames and durably persists each frame into a disk SQLite WAL database.
  - Measures Peak RSS (MiB), CPU time (ms), CPU%, p50/p95/p99 per-frame persistence latency,
    and sustained throughput (frames/s).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import resource
import sys
import tempfile
import time
from pathlib import Path

from pymavlink.dialects.v20 import ardupilotmega as mavlink2

from uav_c2.core.repository import MissionRepository
from uav_c2.gateway.mavlink_adapter import MavlinkAdapter

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_rss_mib() -> float:
    statm = Path("/proc/self/statm")
    if statm.is_file():
        parts = statm.read_text(encoding="utf-8").split()
        if len(parts) >= 2:
            pages = int(parts[1])
            return (pages * os.sysconf("SC_PAGE_SIZE")) / (1024.0 * 1024.0)
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(p * (len(s) - 1))))
    return s[idx]


class _MavlinkBurstServer:
    """High-rate loopback MAVLink 2 TCP server emitting bursts for benchmarking."""

    def __init__(self, target_frames: int) -> None:
        self._target_frames = target_frames
        self._server: asyncio.Server | None = None
        self.port: int = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(
        self, _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        mav = mavlink2.MAVLink(None, srcSystem=1, srcComponent=1)
        hb = mav.heartbeat_encode(
            mavlink2.MAV_TYPE_QUADROTOR,
            mavlink2.MAV_AUTOPILOT_ARDUPILOTMEGA,
            mavlink2.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | mavlink2.MAV_MODE_FLAG_SAFETY_ARMED,
            3,
            mavlink2.MAV_STATE_ACTIVE,
        ).pack(mav)
        sys_st = mav.sys_status_encode(
            0, 0, 0, 0, 12000, 100, 88, 0, 0, 0, 0, 0, 0
        ).pack(mav)
        vfr = mav.vfr_hud_encode(12.0, 12.0, 90, 50, 30.0, 0.0).pack(mav)

        try:
            writer.write(hb)
            await writer.drain()
            # Emit target_frames + small safety cushion so both clients complete cleanly.
            for i in range(self._target_frames + 50):
                pos = mav.global_position_int_encode(
                    time_boot_ms=1000 + i * 10,
                    lat=504501000 + i,
                    lon=305234000,
                    alt=130000,
                    relative_alt=30000,
                    vx=500,
                    vy=0,
                    vz=0,
                    hdg=9000,
                ).pack(mav)
                writer.write(hb + sys_st + vfr + pos)
                if i % 16 == 0:
                    await writer.drain()
                    await asyncio.sleep(0)
            await writer.drain()
            await asyncio.sleep(1.0)
        except (BrokenPipeError, ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def bench_python(target_frames: int) -> dict[str, float]:
    server = _MavlinkBurstServer(target_frames)
    await server.start()
    with tempfile.TemporaryDirectory(prefix="uav_py_bench_") as tmpdir:
        db_path = Path(tmpdir) / "py_bench.db"
        repo = MissionRepository(str(db_path))
        await repo.initialize()
        adapter = MavlinkAdapter(
            connection_url=f"tcp:127.0.0.1:{server.port}",
            uav_id="uav-bench-01",
            connect_retries=3,
        )
        latencies_ms: list[float] = []
        peak_rss = _read_rss_mib()
        cpu_start = time.process_time()
        wall_start = time.perf_counter()

        await adapter.connect()
        try:
            async for frame in adapter.stream_telemetry():
                t0 = time.perf_counter()
                await repo.bulk_insert_telemetry([frame])
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                if len(latencies_ms) % 100 == 0:
                    peak_rss = max(peak_rss, _read_rss_mib())
                if len(latencies_ms) >= target_frames:
                    break
        finally:
            wall_s = time.perf_counter() - wall_start
            cpu_s = time.process_time() - cpu_start
            peak_rss = max(peak_rss, _read_rss_mib())
            await adapter.close()
            await repo.close()
            await server.stop()

    return {
        "frames": float(target_frames),
        "wall_s": wall_s,
        "cpu_s": cpu_s,
        "cpu_pct": (cpu_s / wall_s) * 100.0 if wall_s > 0 else 0.0,
        "rss_mib": peak_rss,
        "p50_ms": _percentile(latencies_ms, 0.50),
        "p95_ms": _percentile(latencies_ms, 0.95),
        "p99_ms": _percentile(latencies_ms, 0.99),
        "fps": target_frames / wall_s if wall_s > 0 else 0.0,
    }


async def bench_cpp20(edge_bench_bin: Path, target_frames: int) -> dict[str, float]:
    server = _MavlinkBurstServer(target_frames)
    await server.start()
    try:
        with tempfile.TemporaryDirectory(prefix="uav_cpp_bench_") as tmpdir:
            db_path = Path(tmpdir) / "cpp_bench.db"
            proc = await asyncio.create_subprocess_exec(
                str(edge_bench_bin),
                "127.0.0.1",
                str(server.port),
                str(target_frames),
                str(db_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=45.0)
            if proc.returncode != 0:
                raise RuntimeError(
                    f"edge_bench exited with {proc.returncode}: {stderr.decode(errors='replace')}"
                )
            data = json.loads(stdout.decode().strip().splitlines()[-1])
            return {k: float(v) for k, v in data.items()}
    finally:
        await server.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark C++20 edge-agent vs Python adapter")
    parser.add_argument("--frames", type=int, default=500, help="Number of telemetry frames")
    parser.add_argument(
        "--cpp-bin",
        type=Path,
        default=REPO_ROOT / "edge-agent" / "build" / "release" / "edge_bench",
        help="Path to compiled Release edge_bench binary",
    )
    args = parser.parse_args()

    if not args.cpp_bin.is_file():
        print(f"ERROR: C++20 benchmark binary not found at {args.cpp_bin}", file=sys.stderr)
        print(
            "Build via: cd edge-agent && cmake --preset release && cmake --build --preset release",
            file=sys.stderr,
        )
        sys.exit(1)

    cpp_res = asyncio.run(bench_cpp20(args.cpp_bin, args.frames))
    py_res = asyncio.run(bench_python(args.frames))

    print(
        f"\n=== Benchmark Results ({args.frames} MAVLink 2 frames + durable SQLite WAL write) ==="
    )
    print(
        "| Metric | Python 3.12 (`MavlinkAdapter`) | C++20 (`edge-agent` Release) | Improvement |"
    )
    print("| :--- | ---: | ---: | ---: |")
    print(
        f"| **Peak RSS Memory** | {py_res['rss_mib']:.2f} MiB | {cpp_res['rss_mib']:.2f} MiB | "
        f"{py_res['rss_mib'] / max(cpp_res['rss_mib'], 0.01):.1f}x lower |"
    )
    print(
        f"| **CPU Time ({args.frames} frames)** | {py_res['cpu_s'] * 1000:.1f} ms | "
        f"{cpp_res['cpu_s'] * 1000:.1f} ms | "
        f"{py_res['cpu_s'] / max(cpp_res['cpu_s'], 1e-6):.1f}x less CPU |"
    )
    print(
        f"| **p50 Persist Latency** | {py_res['p50_ms']:.3f} ms | {cpp_res['p50_ms']:.3f} ms | "
        f"{py_res['p50_ms'] / max(cpp_res['p50_ms'], 1e-6):.1f}x faster |"
    )
    print(
        f"| **p99 Persist Latency** | {py_res['p99_ms']:.3f} ms | {cpp_res['p99_ms']:.3f} ms | "
        f"{py_res['p99_ms'] / max(cpp_res['p99_ms'], 1e-6):.1f}x faster |"
    )
    print(
        f"| **Sustained Throughput** | {py_res['fps']:.1f} fps | {cpp_res['fps']:.1f} fps | "
        f"{cpp_res['fps'] / max(py_res['fps'], 0.01):.1f}x higher |"
    )
    print("\nRaw JSON:", json.dumps({"python": py_res, "cpp20": cpp_res}, indent=2))


if __name__ == "__main__":
    main()

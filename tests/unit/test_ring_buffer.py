"""Unit tests for bounded TelemetryRingBuffer store-and-forward behavior."""

from datetime import UTC, datetime

import pytest

from uav_c2.domain.models import TelemetryFrame
from uav_c2.domain.ring_buffer import TelemetryRingBuffer


def _mk_frame(seq: int) -> TelemetryFrame:
    return TelemetryFrame(
        seq_id=seq,
        timestamp_utc=datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC),
        uav_id="uav-1",
        lat=50.45,
        lon=30.52,
        alt_rel_m=30.0,
        groundspeed_ms=10.0,
        heading_deg=90.0,
        battery_pct=90.0,
        flight_mode="AUTO",
        armed=True,
    )


def test_ring_buffer_evicts_oldest_when_full() -> None:
    buf = TelemetryRingBuffer(max_size=3)
    for seq in range(1, 6):
        buf.push(_mk_frame(seq))

    assert len(buf) == 3
    assert buf.evicted_count == 2

    replayed = buf.drain_after(last_acked_seq=3)
    assert [f.seq_id for f in replayed] == [4, 5]
    assert all(f.replayed for f in replayed)
    assert len(buf) == 0


def test_ring_buffer_rejects_invalid_capacity() -> None:
    with pytest.raises(ValueError):
        TelemetryRingBuffer(max_size=0)

"""Unit tests verifying SQLite idempotency and flight-session restart isolation."""

from datetime import UTC, datetime

import pytest

from uav_c2.core.repository import MissionRepository
from uav_c2.domain.models import TelemetryFrame


def _make_frame(seq_id: int, session_id: str = "sess-a", replayed: bool = False) -> TelemetryFrame:
    return TelemetryFrame(
        seq_id=seq_id,
        session_id=session_id,
        timestamp_utc=datetime(2026, 12, 29, 12, 0, seq_id % 60, tzinfo=UTC),
        uav_id="uav-alpha-01",
        lat=50.4501,
        lon=30.5234,
        alt_rel_m=30.0,
        groundspeed_ms=10.0,
        heading_deg=90.0,
        battery_pct=95.0,
        flight_mode="AUTO",
        armed=True,
        replayed=replayed,
    )


@pytest.mark.asyncio
async def test_idempotent_replay_and_session_restart_isolation() -> None:
    repo = MissionRepository(":memory:")
    await repo.initialize()
    try:
        # Initial batch in session A
        inserted_1 = await repo.bulk_insert_telemetry(
            [_make_frame(1, "sess-a"), _make_frame(2, "sess-a")]
        )
        assert inserted_1 == 2

        # Duplicate replay of seq 2 + new seq 3 in same session A
        inserted_2 = await repo.bulk_insert_telemetry(
            [
                _make_frame(2, "sess-a", replayed=True),
                _make_frame(3, "sess-a", replayed=True),
            ]
        )
        assert inserted_2 == 1
        assert await repo.count_telemetry("uav-alpha-01") == 3

        # Process restart starts new session B at seq_id=1 -> must NOT be dropped!
        inserted_3 = await repo.bulk_insert_telemetry(
            [_make_frame(1, "sess-b"), _make_frame(2, "sess-b")]
        )
        assert inserted_3 == 2
        assert await repo.count_telemetry("uav-alpha-01") == 5
    finally:
        await repo.close()

"""Async SQLite repository with session-scoped idempotent telemetry replay persistence."""

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite

from uav_c2.domain.models import MissionWaypoint, StateTransition, TelemetryFrame


class MissionRepository:
    """Persists missions, link-resilience incidents, and idempotent telemetry logs."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def initialize(self) -> None:
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")

        # Migrate legacy telemetry_log lacking session_id column cleanly
        async with self._conn.execute("PRAGMA table_info(telemetry_log)") as cur:
            cols = {row["name"] for row in await cur.fetchall()}
        if cols and "session_id" not in cols:
            await self._conn.execute("DROP TABLE telemetry_log;")

        await self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS missions (
                id TEXT PRIMARY KEY,
                uav_id TEXT NOT NULL,
                status TEXT NOT NULL,
                waypoints_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS telemetry_log (
                uav_id TEXT NOT NULL,
                session_id TEXT NOT NULL DEFAULT 'default',
                seq_id INTEGER NOT NULL,
                timestamp_utc TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                alt_rel_m REAL NOT NULL,
                groundspeed_ms REAL NOT NULL,
                heading_deg REAL NOT NULL,
                battery_pct REAL NOT NULL,
                flight_mode TEXT NOT NULL,
                armed INTEGER NOT NULL,
                replayed INTEGER NOT NULL DEFAULT 0,
                rssi_dbm REAL,
                noise_dbm REAL,
                PRIMARY KEY (uav_id, session_id, seq_id)
            );

            CREATE TABLE IF NOT EXISTS link_incidents (
                id TEXT PRIMARY KEY,
                uav_id TEXT NOT NULL,
                from_state TEXT NOT NULL,
                to_state TEXT NOT NULL,
                reason TEXT NOT NULL,
                heartbeat_age_s REAL NOT NULL,
                packet_loss_pct REAL NOT NULL,
                occurred_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_link_incidents_occurred_at
                ON link_incidents (occurred_at DESC);
            """
        )
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def save_mission(
        self,
        uav_id: str,
        waypoints: list[MissionWaypoint],
        status: str = "ACTIVE",
    ) -> str:
        conn = self._require_conn()
        mission_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        payload = json.dumps([wp.model_dump() for wp in waypoints])
        async with self._write_lock:
            await conn.execute(
                """
                INSERT INTO missions (id, uav_id, status, waypoints_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (mission_id, uav_id, status, payload, now, now),
            )
            await conn.commit()
        return mission_id

    async def record_incident(self, transition: StateTransition) -> str:
        conn = self._require_conn()
        inc_id = str(uuid.uuid4())
        async with self._write_lock:
            await conn.execute(
                """
                INSERT INTO link_incidents (
                    id, uav_id, from_state, to_state, reason,
                    heartbeat_age_s, packet_loss_pct, occurred_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    inc_id,
                    transition.uav_id,
                    transition.from_state.value,
                    transition.to_state.value,
                    transition.reason,
                    transition.heartbeat_age_s,
                    transition.packet_loss_pct,
                    transition.occurred_at.isoformat(),
                ),
            )
            await conn.commit()
        return inc_id

    async def bulk_insert_telemetry(self, frames: list[TelemetryFrame]) -> int:
        """Idempotently insert frames using composite PK (uav_id, session_id, seq_id)."""
        if not frames:
            return 0
        conn = self._require_conn()
        rows = [
            (
                f.uav_id,
                f.session_id,
                f.seq_id,
                f.timestamp_utc.isoformat(),
                f.lat,
                f.lon,
                f.alt_rel_m,
                f.groundspeed_ms,
                f.heading_deg,
                f.battery_pct,
                f.flight_mode,
                1 if f.armed else 0,
                1 if f.replayed else 0,
                f.rssi_dbm,
                f.noise_dbm,
            )
            for f in frames
        ]
        async with self._write_lock:
            before = conn.total_changes
            await conn.executemany(
                """
                INSERT OR IGNORE INTO telemetry_log
                    (uav_id, session_id, seq_id, timestamp_utc, lat, lon, alt_rel_m,
                     groundspeed_ms, heading_deg, battery_pct, flight_mode, armed,
                     replayed, rssi_dbm, noise_dbm)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            await conn.commit()
            return conn.total_changes - before

    async def list_incidents(self, limit: int = 50) -> list[dict[str, object]]:
        conn = self._require_conn()
        async with conn.execute(
            """
            SELECT id, uav_id, from_state, to_state, reason,
                   heartbeat_age_s, packet_loss_pct, occurred_at
            FROM link_incidents
            ORDER BY occurred_at DESC
            LIMIT ?
            """,
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [dict(r) for r in rows]

    async def count_telemetry(self, uav_id: str | None = None) -> int:
        conn = self._require_conn()
        if uav_id is None:
            sql = "SELECT COUNT(*) AS cnt FROM telemetry_log"
            params: tuple[object, ...] = ()
        else:
            sql = "SELECT COUNT(*) AS cnt FROM telemetry_log WHERE uav_id = ?"
            params = (uav_id,)
        async with conn.execute(sql, params) as cursor:
            row = await cursor.fetchone()
        return int(row["cnt"]) if row is not None else 0

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("MissionRepository is not initialized")
        return self._conn

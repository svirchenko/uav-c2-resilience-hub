"""WebSocket broadcast hub pushing real-time telemetry and link alerts to Operator UIs."""

import asyncio
from typing import Any

from fastapi import WebSocket


class WebSocketHub:
    """Tracks connected operator WebSocket clients and broadcasts JSON events safely.

    Broadcasts concurrently with a per-client send timeout so a stalled browser tab
    never creates backpressure on the C2 telemetry ingestion loop.
    """

    def __init__(self, send_timeout_s: float = 1.0) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()
        self._send_timeout_s = send_timeout_s

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def _send_one(self, ws: WebSocket, payload: dict[str, Any]) -> WebSocket | None:
        try:
            await asyncio.wait_for(ws.send_json(payload), timeout=self._send_timeout_s)
            return None
        except Exception:
            return ws

    async def broadcast(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            snapshot = list(self._clients)
        if not snapshot:
            return
        results = await asyncio.gather(*(self._send_one(ws, payload) for ws in snapshot))
        stale = [ws for ws in results if ws is not None]
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)

    @property
    def client_count(self) -> int:
        return len(self._clients)

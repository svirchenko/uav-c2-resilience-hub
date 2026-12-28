"""WebSocket broadcast hub pushing real-time telemetry and link alerts to Operator UIs."""

import asyncio
from typing import Any

from fastapi import WebSocket


class WebSocketHub:
    """Tracks connected operator WebSocket clients and broadcasts JSON events safely."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            snapshot = list(self._clients)
        if not snapshot:
            return
        stale: list[WebSocket] = []
        for ws in snapshot:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)

    @property
    def client_count(self) -> int:
        return len(self._clients)

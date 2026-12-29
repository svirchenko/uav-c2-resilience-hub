"""Bounded edge telemetry ring buffer for store-and-forward reconciliation after EW drops."""

from collections import deque

from uav_c2.domain.models import TelemetryFrame


class TelemetryRingBuffer:
    """Fixed-capacity ring buffer preventing edge OOM while retaining recent telemetry.

    When radio connectivity drops (partial loss or full blackout), dropped frames are
    buffered locally on the edge gateway. Upon recovery, ``drain_all()`` or
    ``drain_after(last_acked_seq)`` returns buffered frames tagged with ``replayed=True``
    for idempotent persistence in C2 Core.
    """

    def __init__(self, max_size: int = 2000) -> None:
        if max_size < 1:
            raise ValueError("max_size must be >= 1")
        self._max_size = max_size
        self._buffer: deque[TelemetryFrame] = deque(maxlen=max_size)
        self._evicted_count: int = 0

    @property
    def max_size(self) -> int:
        return self._max_size

    @property
    def evicted_count(self) -> int:
        return self._evicted_count

    def __len__(self) -> int:
        return len(self._buffer)

    def push(self, frame: TelemetryFrame) -> None:
        """Append a frame; if full, oldest frame is evicted automatically."""
        if len(self._buffer) == self._max_size:
            self._evicted_count += 1
        self._buffer.append(frame)

    def drain_after(self, last_acked_seq: int) -> list[TelemetryFrame]:
        """Return and clear buffered frames with ``seq_id > last_acked_seq``."""
        replayed = [
            frame.model_copy(update={"replayed": True})
            for frame in self._buffer
            if frame.seq_id > last_acked_seq
        ]
        self._buffer.clear()
        return replayed

    def drain_all(self) -> list[TelemetryFrame]:
        """Return and clear all buffered dropped frames for gap-aware idempotent replay.

        Unlike ``drain_after(high_water_mark)``, this preserves frames dropped during
        partial loss (DEGRADED) whose ``seq_id`` precedes later delivered frames;
        SQLite ``INSERT OR IGNORE`` guarantees idempotency if any frame was already stored.
        """
        replayed = [frame.model_copy(update={"replayed": True}) for frame in self._buffer]
        self._buffer.clear()
        return replayed

    def clear(self) -> None:
        self._buffer.clear()

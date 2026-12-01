"""Async token-bucket rate limiter (download and upload pacing)."""

from __future__ import annotations

import asyncio
import math
import time

__all__ = ["TokenBucket", "kbps_to_bps"]


def kbps_to_bps(value: float) -> int:
    """Convert a human KB/s setting to bytes/s (0 = unlimited)."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 0
    if value <= 0 or not math.isfinite(value):
        return 0
    return int(value * 1024)


class TokenBucket:
    """Simple, fair-enough limiter: callers await until `amount` bytes fit.

    A rate of 0 means unlimited (consume returns immediately), so the same
    object can be created unconditionally.
    """

    def __init__(self, rate_bps: int, burst: int | None = None) -> None:
        self.rate = max(0, int(rate_bps))
        self.capacity = max(1, int(burst if burst is not None else self.rate))
        self._tokens = float(self.capacity)
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self.rate > 0

    async def consume(self, amount: int) -> None:
        if self.rate <= 0 or amount <= 0:
            return
        async with self._lock:
            remaining = amount
            while remaining > 0:
                now = time.monotonic()
                self._tokens = min(
                    self.capacity,
                    self._tokens + (now - self._updated) * self.rate,
                )
                self._updated = now
                if self._tokens >= remaining:
                    self._tokens -= remaining
                    return
                take = int(self._tokens)
                if take > 0:
                    self._tokens -= take
                    remaining -= take
                need = max(0.005, min(1.0, remaining / self.rate))
                await asyncio.sleep(need)

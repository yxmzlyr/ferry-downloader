"""令牌桶限速。全局桶与任务桶串联使用，前者控总量，后者控单任务。"""
from __future__ import annotations

import asyncio
import time


class RateLimiter:
    def __init__(self, rate_kbps: int = 0) -> None:
        self.rate = rate_kbps * 1024
        self._tokens = 0.0
        self._stamp = time.monotonic()
        self._lock = asyncio.Lock()

    def set_rate(self, rate_kbps: int) -> None:
        rate = max(0, int(rate_kbps)) * 1024
        if self.rate == rate:
            return
        self.rate = rate
        self._tokens = 0.0
        self._stamp = time.monotonic()

    @property
    def unlimited(self) -> bool:
        return self.rate <= 0

    async def consume(self, amount: int) -> None:
        if self.unlimited or amount <= 0:
            return
        async with self._lock:
            remaining = amount
            while remaining > 0:
                if self.rate <= 0:  # 运行中被改成不限速
                    return
                capacity = max(self.rate, 64 * 1024)
                needed = min(remaining, capacity)
                now = time.monotonic()
                self._tokens = min(capacity, self._tokens + (now - self._stamp) * self.rate)
                self._stamp = now
                if self._tokens >= needed:
                    self._tokens -= needed
                    remaining -= needed
                    continue
                await asyncio.sleep(min((needed - self._tokens) / max(self.rate, 1), 0.2))


class ChainLimiter:
    """先扣全局额度，再扣任务额度；任一不限速时自动跳过。"""

    def __init__(self, *limiters: RateLimiter) -> None:
        self._limiters = [limiter for limiter in limiters if limiter is not None]

    async def consume(self, amount: int) -> None:
        for limiter in self._limiters:
            await limiter.consume(amount)

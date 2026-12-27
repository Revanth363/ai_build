import time
from dataclasses import dataclass

from fastapi import Request
from fastapi.responses import JSONResponse


@dataclass
class Bucket:
    tokens: float
    last_refill: float


class TokenBucketLimiter:
    """O(1) Token Bucket rate limiter."""

    def __init__(self, capacity: float = 200.0, refill_rate: float = 50.0) -> None:
        self.capacity = capacity
        self.refill_rate = refill_rate
        self._buckets: dict[str, Bucket] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        bucket = self._buckets.get(key)
        if bucket is None:
            self._buckets[key] = Bucket(tokens=self.capacity - 1.0, last_refill=now)
            return True

        elapsed = now - bucket.last_refill
        bucket.tokens = min(self.capacity, bucket.tokens + elapsed * self.refill_rate)
        bucket.last_refill = now

        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return True
        return False


rate_limiter = TokenBucketLimiter(capacity=500.0, refill_rate=200.0)


async def rate_limit_middleware(request: Request, call_next):
    # Skip rate limiting for docs, health, and eval hooks
    if request.url.path in ("/docs", "/openapi.json", "/health") or request.url.path.startswith("/api/eval"):
        return await call_next(request)

    client_ip = request.client.host if request.client else "unknown"
    if not rate_limiter.allow(client_ip):
        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "code": "RATE_LIMITED",
                    "message": "Too many requests, please slow down.",
                    "details": {},
                }
            },
        )
    return await call_next(request)

"""进程内滑动窗口限流；单实例本地部署可用，多实例应由网关统一限流。"""
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import Depends, HTTPException, Request


class SlidingWindowRateLimiter:
    def __init__(self):
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check(self, key: str, bucket: str, limit: int, window_seconds: int = 60) -> int:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            hits = self._hits[(key, bucket)]
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, int(hits[0] + window_seconds - now) + 1)
            hits.append(now)
            if len(self._hits) > 10000:
                for empty_key in [k for k, values in self._hits.items() if not values or values[-1] <= cutoff]:
                    self._hits.pop(empty_key, None)
            return 0


def rate_limit(bucket: str):
    def dependency(request: Request):
        container = request.app.state.container
        settings = container.settings
        if not settings.rate_limit_enabled:
            return
        client = request.client.host if request.client else "unknown"
        limiter = getattr(request.app.state, "rate_limiter", None)
        if limiter is None:
            limiter = SlidingWindowRateLimiter()
            request.app.state.rate_limiter = limiter
        retry_after = limiter.check(client, bucket, getattr(settings, f"{bucket}_rate_limit"))
        if retry_after:
            raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试", headers={"Retry-After": str(retry_after)})

    return Depends(dependency)

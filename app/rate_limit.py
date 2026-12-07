"""极简滑动窗口限流，防止解析接口被当成免费 CDN 扫描器。"""

from __future__ import annotations

import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self, calls: int, window: float) -> None:
        self._calls = calls
        self._window = window
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.time()
        bucket = self._hits[key]
        while bucket and now - bucket[0] > self._window:
            bucket.popleft()
        if len(bucket) >= self._calls:
            return False
        bucket.append(now)
        if len(self._hits) > 10_000:  # 防止字典无限增长
            self._sweep(now)
        return True

    def _sweep(self, now: float) -> None:
        for key in [k for k, b in self._hits.items() if not b or now - b[-1] > self._window]:
            self._hits.pop(key, None)

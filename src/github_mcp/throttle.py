"""Per-user request throttling (abuse protection for hosted multi-user deployments)."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from github_mcp.errors import RateLimitError


class UserThrottle:
    """Sliding-window limiter: at most ``limit`` calls per user per ``window`` seconds.

    In-memory, per process. For several replicas, put a shared limiter (e.g. at the
    reverse proxy or in Redis) in front as well.
    """

    def __init__(
        self,
        limit: int,
        window: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        max_users: int = 50_000,
    ) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._max_users = max_users
        self._hits: dict[str, deque[float]] = {}

    def check(self, user: str) -> None:
        if self.limit <= 0:
            return
        now = self._clock()
        hits = self._hits.get(user)
        if hits is None:
            if len(self._hits) >= self._max_users:
                self._evict(now)
            hits = self._hits[user] = deque()
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            retry = int(self.window - (now - hits[0])) + 1
            raise RateLimitError(
                f"Too many requests: this server allows {self.limit} tool calls per minute "
                "per user.",
                suggestion=f"Wait ~{retry}s before retrying, and batch work into fewer calls.",
            )
        hits.append(now)

    def _evict(self, now: float) -> None:
        stale = [u for u, h in self._hits.items() if not h or now - h[-1] >= self.window]
        for user in stale:
            del self._hits[user]
        if len(self._hits) >= self._max_users:  # still full: drop oldest-active users
            for user in sorted(self._hits, key=lambda u: self._hits[u][-1])[
                : len(self._hits) // 10
            ]:
                del self._hits[user]

"""Small in-memory TTL + LRU cache."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Generic, TypeVar

V = TypeVar("V")


@dataclass
class CacheEntry(Generic[V]):
    value: V
    expires_at: float
    etag: str | None = None

    def fresh(self, now: float) -> bool:
        return now < self.expires_at


class TTLCache(Generic[V]):
    """LRU cache whose entries expire after ``ttl`` seconds.

    Stale entries are kept (until evicted) so callers can revalidate them with
    an ETag instead of re-downloading.
    """

    def __init__(
        self,
        ttl: float,
        max_entries: int = 1024,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl = ttl
        self.max_entries = max_entries
        self._clock = clock
        self._data: OrderedDict[Hashable, CacheEntry[V]] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def now(self) -> float:
        return self._clock()

    def get_entry(self, key: Hashable) -> CacheEntry[V] | None:
        entry = self._data.get(key)
        if entry is not None:
            self._data.move_to_end(key)
        return entry

    def get(self, key: Hashable) -> V | None:
        entry = self.get_entry(key)
        if entry is not None and entry.fresh(self._clock()):
            self.hits += 1
            return entry.value
        self.misses += 1
        return None

    def set(
        self, key: Hashable, value: V, etag: str | None = None, ttl: float | None = None
    ) -> None:
        expires = self._clock() + (self.ttl if ttl is None else ttl)
        self._data[key] = CacheEntry(value=value, expires_at=expires, etag=etag)
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)

    def touch(self, key: Hashable) -> None:
        entry = self._data.get(key)
        if entry is not None:
            entry.expires_at = self._clock() + self.ttl

    def clear(self) -> None:
        self._data.clear()

    def __len__(self) -> int:
        return len(self._data)

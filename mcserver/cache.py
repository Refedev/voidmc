"""LRU bounded by payload bytes and entry count; zero disables caching.

bytes_used is a conservative payload budget, not a measurement of Python RSS.
The entry cap bounds dictionary/key overhead independently.
"""
from collections import OrderedDict
from typing import Generic, Hashable, TypeVar

T = TypeVar("T")


class ByteCache(Generic[T]):
    __slots__ = ("max_bytes", "max_entries", "bytes_used", "hits", "misses", "_items")

    def __init__(self, max_bytes: int, max_entries: int) -> None:
        self.max_bytes, self.max_entries = max_bytes, max_entries
        self.bytes_used = self.hits = self.misses = 0
        self._items: OrderedDict[Hashable, tuple[T, int]] = OrderedDict()

    def get(self, key: Hashable) -> T | None:
        item = self._items.get(key)
        if item is None:
            self.misses += 1
            return None
        self._items.move_to_end(key)
        self.hits += 1
        return item[0]

    def put(self, key: Hashable, value: T, size: int) -> None:
        if size < 0:
            raise ValueError("cache size cannot be negative")
        self.discard(key)
        if not self.max_entries or size > self.max_bytes or not self.max_bytes:
            return
        while self._items and (self.bytes_used + size > self.max_bytes or len(self._items) >= self.max_entries):
            _, (_, old_size) = self._items.popitem(last=False)
            self.bytes_used -= old_size
        self._items[key] = (value, size)
        self.bytes_used += size

    def discard(self, key: Hashable) -> None:
        old = self._items.pop(key, None)
        if old is not None:
            self.bytes_used -= old[1]

    def clear(self) -> None:
        self._items.clear()
        self.bytes_used = 0

    def __len__(self) -> int:
        return len(self._items)

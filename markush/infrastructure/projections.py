"""Small, bounded, process-local caches for rebuildable projections."""
from collections import OrderedDict
from threading import Lock, RLock

from markush.infrastructure.serialization import decode, encode


class ProjectionCache:
    """One active scope, multiple immutable projections. A new scope evicts the old one."""

    def __init__(self, entries=8, capacity=16*1024*1024, per_item=4*1024*1024):
        self._guard = Lock()
        # Bound lock memory independently of the number of formulas seen.
        self._builders = [RLock() for _ in range(32)]
        self._scope = None
        self._values = OrderedDict()
        self._size = 0
        self._limit = entries
        self._capacity = capacity
        self._item = min(capacity, per_item)

    def read(self, scope, key, produce):
        with self._guard:
            if scope != self._scope:
                self._values.clear()
                self._size = 0
                self._scope = scope
            data = self._values.get(key)
            if data is not None:
                self._values.move_to_end(key)
        if data is not None:
            return decode(data)
        # Never block a hit or hold the global lock during RDKit work.
        with self._builders[hash(key) % len(self._builders)]:
            with self._guard:
                data = self._values.get(key) if self._scope == scope else None
                if data is not None:
                    self._values.move_to_end(key)
            if data is not None:
                return decode(data)
            return self._produce(scope, key, produce)

    def _produce(self, scope, key, produce):
        result = produce()
        data = encode(result).encode("utf8")
        if len(data) <= self._item:
            with self._guard:
                if scope == self._scope and key not in self._values:
                    self._values[key] = data
                    self._size += len(data)
                    while len(self._values) > self._limit or self._size > self._capacity:
                        self._size -= len(self._values.popitem(last=False)[1])
        return result

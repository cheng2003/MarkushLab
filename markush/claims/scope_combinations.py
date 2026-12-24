"""Enumerate exact covers of the written sites, including multi-port bridges.

A count here is a count of term tuples before chemistry and applicability
checks. Even a counted tuple still has to be rebuilt to establish a product.
"""
from collections import Counter, defaultdict
from functools import lru_cache
from math import prod


class _CountLimit(Exception):
    pass


class CombinationSpace:
    def __init__(self, required, options):
        self.required, self.slots = required, options
        self.by_slot = defaultdict(list)
        self.by_domain = defaultdict(list)
        for term, slots in options.items():
            if not slots or not slots <= required:
                raise ValueError("取值必须占用通式中已有的连接位。")
            self.by_domain[slots].append(term)
            for slot in slots:
                self.by_slot[slot].append((term,slots))

    def first(self, unused):
        return min(unused, key=lambda slot: (len(self.by_slot[slot]),slot))

    def count(self, expired):
        """Count each bridge once. Unknown if the exact-cover graph is too costly."""
        if self.by_slot.keys() != self.required:
            return 0
        if sum(map(len,self.by_domain))==len(self.required):
            return prod(map(len,self.by_domain.values()))
        shapes = {slot:Counter(slots for _,slots in choices) for slot,choices in self.by_slot.items()}
        visited = 0

        @lru_cache(maxsize=None)
        def size(unused):
            nonlocal visited
            if not unused:
                return 1
            visited += 1
            if visited>4096 or expired():
                raise _CountLimit
            return sum(n*size(unused-slots) for slots,n in shapes[self.first(unused)].items()
                       if slots<=unused)

        try:
            return size(self.required)
        except _CountLimit:
            return None
        finally:
            size.cache_clear()

    def combinations(self, expired):
        def visit(unused, chosen):
            if not unused:
                yield tuple(sorted(chosen))
                return
            for term,slots in self.by_slot[self.first(unused)]:
                if expired():
                    return
                if slots<=unused:
                    yield from visit(unused-slots, (*chosen,term))

        return visit(self.required, ())

    def neighbours(self, witness):
        """Change one domain at a time, preserving each existing bridge topology."""
        for i, term in enumerate(witness):
            for candidate in self.by_domain[self.slots[term]]:
                if candidate!=term:
                    yield tuple(sorted((*witness[:i],candidate,*witness[i+1:])))

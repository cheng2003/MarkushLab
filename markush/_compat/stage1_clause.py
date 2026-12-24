"""Compatibility alias for markush.claims.clauses."""
import sys

from markush.claims import clauses as _implementation

sys.modules[__name__] = _implementation

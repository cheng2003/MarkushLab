"""Compatibility alias for markush.claims.coverage."""
import sys

from markush.claims import coverage as _implementation

sys.modules[__name__] = _implementation

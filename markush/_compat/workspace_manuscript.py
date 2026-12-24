"""Compatibility alias for markush.claims.manuscript."""
import sys

from markush.claims import manuscript as _implementation

sys.modules[__name__] = _implementation

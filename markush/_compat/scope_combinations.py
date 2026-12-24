"""Compatibility alias for markush.claims.scope_combinations."""
import sys

from markush.claims import scope_combinations as _implementation

sys.modules[__name__] = _implementation

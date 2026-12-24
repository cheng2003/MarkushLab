"""Compatibility alias for markush.claims.scope_progress."""
import sys

from markush.claims import scope_progress as _implementation

sys.modules[__name__] = _implementation

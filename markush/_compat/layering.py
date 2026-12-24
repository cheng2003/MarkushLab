"""Compatibility alias for markush.claims.layering."""
import sys

from markush.claims import layering as _implementation

sys.modules[__name__] = _implementation

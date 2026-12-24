"""Compatibility alias for markush.claims.upper_layering."""
import sys

from markush.claims import upper_layering as _implementation

sys.modules[__name__] = _implementation

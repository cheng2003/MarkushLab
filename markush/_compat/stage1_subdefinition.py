"""Compatibility alias for markush.claims.subdefinitions."""
import sys

from markush.claims import subdefinitions as _implementation

sys.modules[__name__] = _implementation

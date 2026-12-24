"""Compatibility alias for markush.claims.generalization."""
import sys

from markush.claims import generalization as _implementation

sys.modules[__name__] = _implementation

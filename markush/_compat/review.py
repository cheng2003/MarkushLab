"""Compatibility alias for markush.claims.layer_review."""
import sys

from markush.claims import layer_review as _implementation

sys.modules[__name__] = _implementation

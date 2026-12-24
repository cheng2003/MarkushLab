"""Compatibility alias for markush.claims.outline."""
import sys

from markush.claims import outline as _implementation

sys.modules[__name__] = _implementation

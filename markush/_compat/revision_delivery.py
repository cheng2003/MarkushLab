"""Compatibility alias for markush.api.delivery."""
import sys

from markush.api import delivery as _implementation

sys.modules[__name__] = _implementation

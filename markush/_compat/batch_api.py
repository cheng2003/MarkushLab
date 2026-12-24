"""Compatibility alias for markush.api.batches."""
import sys

from markush.api import batches as _implementation

sys.modules[__name__] = _implementation

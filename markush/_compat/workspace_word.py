"""Compatibility alias for markush.exports.manuscript."""
import sys

from markush.exports import manuscript as _implementation

sys.modules[__name__] = _implementation

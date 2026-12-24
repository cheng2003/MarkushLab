"""Compatibility alias for markush.exports.chemdraw."""
import sys

from markush.exports import chemdraw as _implementation

sys.modules[__name__] = _implementation

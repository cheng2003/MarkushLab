"""Compatibility alias for markush.exports.delivery."""
import sys

from markush.exports import delivery as _implementation

sys.modules[__name__] = _implementation

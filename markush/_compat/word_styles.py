"""Compatibility alias for markush.exports.styles."""
import sys

from markush.exports import styles as _implementation

sys.modules[__name__] = _implementation

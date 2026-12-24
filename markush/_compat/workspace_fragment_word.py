"""Compatibility alias for markush.exports.fragment_layout."""
import sys

from markush.exports import fragment_layout as _implementation

sys.modules[__name__] = _implementation

"""Compatibility alias for markush.exports.manuscript_audit."""
import sys

from markush.exports import manuscript_audit as _implementation

sys.modules[__name__] = _implementation

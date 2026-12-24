"""Compatibility alias for markush.exports.cdx_audit."""
import sys

from markush.exports import cdx_audit as _implementation

sys.modules[__name__] = _implementation

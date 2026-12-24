"""Compatibility alias for markush.claims.text_audit."""
import sys

from markush.claims import text_audit as _implementation

sys.modules[__name__] = _implementation

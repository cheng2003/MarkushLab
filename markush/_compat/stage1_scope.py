"""Compatibility alias for markush.claims.scope_audit."""
import sys

from markush.claims import scope_audit as _implementation

sys.modules[__name__] = _implementation

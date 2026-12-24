"""Compatibility alias for markush.claims.relations."""
import sys

from markush.claims import relations as _implementation

sys.modules[__name__] = _implementation

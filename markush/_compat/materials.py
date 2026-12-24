"""Compatibility alias for markush.documents.handlers."""
import sys

from markush.documents import handlers as _implementation

sys.modules[__name__] = _implementation

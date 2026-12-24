"""Compatibility alias for markush.documents.pdf_vision."""
import sys

from markush.documents import pdf_vision as _implementation

sys.modules[__name__] = _implementation

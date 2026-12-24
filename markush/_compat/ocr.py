"""Compatibility alias for markush.documents.ocr."""
import sys

from markush.documents import ocr as _implementation

sys.modules[__name__] = _implementation

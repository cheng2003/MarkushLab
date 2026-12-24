"""Compatibility alias for markush.documents.pdf_quality."""
import sys

from markush.documents import pdf_quality as _implementation

sys.modules[__name__] = _implementation

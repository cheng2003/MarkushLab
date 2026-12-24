"""Compatibility alias for markush.documents.formula_image."""
import sys

from markush.documents import formula_image as _implementation

sys.modules[__name__] = _implementation

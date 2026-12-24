"""Compatibility alias for markush.api.formulas.previews."""
import sys

from markush.api.formulas import previews as _implementation

sys.modules[__name__] = _implementation

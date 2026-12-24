"""Compatibility alias for markush.formulas.shared_layout."""
import sys

from markush.formulas import shared_layout as _implementation

sys.modules[__name__] = _implementation

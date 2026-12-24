"""Compatibility alias for markush.api.formulas.edits."""
import sys

from markush.api.formulas import edits as _implementation

sys.modules[__name__] = _implementation

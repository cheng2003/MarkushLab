"""Compatibility alias for markush.formulas.network_check."""
import sys

from markush.formulas import network_check as _implementation

sys.modules[__name__] = _implementation

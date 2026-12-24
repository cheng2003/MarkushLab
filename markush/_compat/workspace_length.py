"""Compatibility alias for markush.formulas.designs.chain_length."""
import sys

from markush.formulas.designs import chain_length as _implementation

sys.modules[__name__] = _implementation

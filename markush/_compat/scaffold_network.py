"""Compatibility alias for markush.formulas.scaffold_network."""
import sys

from markush.formulas import scaffold_network as _implementation

sys.modules[__name__] = _implementation

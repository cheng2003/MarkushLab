"""Compatibility alias for markush.formulas.designs.sites."""
import sys

from markush.formulas.designs import sites as _implementation

sys.modules[__name__] = _implementation

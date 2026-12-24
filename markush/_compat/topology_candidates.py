"""Compatibility alias for markush.formulas.topology_candidates."""
import sys

from markush.formulas import topology_candidates as _implementation

sys.modules[__name__] = _implementation

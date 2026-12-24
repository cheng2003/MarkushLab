"""Compatibility alias for markush.chem.term_semantics."""
import sys

from markush.chem import term_semantics as _implementation

sys.modules[__name__] = _implementation

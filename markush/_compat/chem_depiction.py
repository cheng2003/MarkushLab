"""Compatibility alias for markush.chem.depiction."""
import sys

from markush.chem import depiction as _implementation

sys.modules[__name__] = _implementation

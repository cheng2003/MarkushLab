"""Compatibility alias for markush.chem.inputs."""
import sys

from markush.chem import inputs as _implementation

sys.modules[__name__] = _implementation

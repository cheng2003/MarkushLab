"""Compatibility alias for markush.agents.scaffold_assist."""
import sys

from markush.agents import scaffold_assist as _implementation

sys.modules[__name__] = _implementation

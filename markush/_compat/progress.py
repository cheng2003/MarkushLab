"""Compatibility alias for markush.jobs.progress."""
import sys

from markush.jobs import progress as _implementation

sys.modules[__name__] = _implementation

"""Compatibility alias for markush.jobs.documents."""
import sys

from markush.jobs import documents as _implementation

sys.modules[__name__] = _implementation

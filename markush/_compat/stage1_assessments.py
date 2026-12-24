"""Compatibility alias for markush.revisions.assessments."""
import sys

from markush.revisions import assessments as _implementation

sys.modules[__name__] = _implementation

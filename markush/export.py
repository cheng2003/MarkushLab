"""Stable entry point for the system draft and legacy claim helpers."""
import sys
from types import ModuleType

from .exports import drafts as _implementation, figures as _figures


class _LegacyDrafts(ModuleType):
    # The old drawing hook also controls Word images and ChemDraw previews.
    # Keep the forwarding here so the renderer never imports draft assembly.
    def __setattr__(self, name, value):
        if name == "_draw_structure":
            _figures._draw_structure = value
        super().__setattr__(name, value)


_implementation.__class__ = _LegacyDrafts
sys.modules[__name__] = _implementation

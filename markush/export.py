"""Stable entry point for the system draft and legacy claim helpers."""
import sys
from types import ModuleType

from .claims import body as _body, fragment_sources as _sources
from .exports import drafts as _implementation, figures as _figures


# The same public hooks drive the readback audit, Word images and ChemDraw previews.
# Forward only these names, including restoration after a temporary replacement.
_HOOK_OWNERS = {
    "_draw_structure": _figures,
    "claim_display_parts": _sources,
    "claim_fragment_size_class": _sources,
    "stage1_formula_content": _body,
    "linked_formula_content": _body,
    "site_definition_paragraphs": _body,
    "combination_limit_content": _body,
    "audit_formula_text": _body,
}


class _LegacyDrafts(ModuleType):
    def __setattr__(self, name, value):
        if owner := _HOOK_OWNERS.get(name):
            setattr(owner, name, value)
        super().__setattr__(name, value)


_implementation.__class__ = _LegacyDrafts
sys.modules[__name__] = _implementation

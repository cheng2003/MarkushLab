"""Compatibility imports for formula and fragment wording now owned by claims."""
from markush.claims.definitions import (
    FRAGMENT_REFERENCE, _peeled_sub_paragraphs, _site_definition_entries,
    claim_display_parts, combination_definition, combination_limit_content,
    factor_stage1_combinations, linked_formula_content, nested_definition_paragraphs,
    preferred_l3_sentence as _preferred_l3_sentence, restriction_sentence,
    site_definition_paragraphs, stage1_formula_content, stage1_term,
    unknown_references as _unknown_references, upper_definition_paragraphs,
)

__all__ = [
    "FRAGMENT_REFERENCE", "claim_display_parts", "combination_definition", "combination_limit_content",
    "factor_stage1_combinations", "linked_formula_content", "nested_definition_paragraphs",
    "restriction_sentence", "site_definition_paragraphs", "stage1_formula_content", "stage1_term",
    "upper_definition_paragraphs", "_preferred_l3_sentence", "_unknown_references",
    "_peeled_sub_paragraphs", "_site_definition_entries",
]

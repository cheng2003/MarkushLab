"""Exercise formula, choice and template operations outside the search loops."""

from pathlib import Path
import subprocess
import sys

import pytest


def test_pure_components_do_not_load_search_or_application_services():
    script = """
import sys
from markush.formulas.formula_identity import formula_metrics
from markush.substituents.fragments.templates import rejoin_template
from markush.substituents.matching.choice_families import grouped_choices

assert formula_metrics([])["groups"] == 0
assert grouped_choices({}) == []
assert rejoin_template("C([*:1])[*:2]", [None]) == "C[*:1]"
blocked = {"markush.formulas.total_formula", "markush.substituents.fragments.split",
           "markush.substituents.matching.candidates", "markush.claims.upper_layering",
           "markush.agents.ai_preview", "markush.storage", "docx", "fastapi"}
assert not blocked & sys.modules.keys(), sorted(blocked & sys.modules.keys())
"""
    subprocess.run([sys.executable, "-B", "-c", script], cwd=Path(__file__).parents[2], check=True)


def test_drawing_identity_allows_renumbering_but_not_removing_an_observed_combination():
    from markush import total_formula
    from markush.formulas import formula_identity

    assert total_formula.same_formula is formula_identity.same_formula
    assert total_formula.formula_metrics is formula_identity.formula_metrics
    original = {"core": "CO[*:1]", "assignments": {"a": ["CC[*:1]"], "b": ["C[*:1]"]}}
    renumbered = {"core": "[*:2]OC", "combinations": [["[*:2]C"], ["[*:2]CC"]]}
    partial = {**renumbered, "combinations": [["[*:2]C"]]}
    assert total_formula.same_formula(original, renumbered)
    assert not total_formula.same_formula(original, partial)
    assert total_formula.formula_metrics([original, renumbered, partial]) == {
        "formulas": 3,
        "groups": 3,
        "fixed_atoms": [2, 2, 2],
        "r_sites": 3,
        "combinations": 5,
    }


def test_choice_families_preserve_source_order_and_require_a_common_assignment():
    from markush import stage1_candidates
    from markush.substituents.matching import choice_families

    assert stage1_candidates.grouped_choices is choice_families.grouped_choices
    shared = ["R1=C[*:1]", "R2=CCC[*:2]"]
    first = ["R1=O[*:1]", "R2=CC[*:2]"]
    second = ["R1=N[*:1]", "R2=CC[*:2]"]
    third = ["R1=N[*:1]", "R2=OC[*:2]"]
    pending = {
        "b": {"reason": "first", "options": [first, shared]},
        "c": {"reason": "second", "options": [shared, second]},
        "a": {"reason": "third", "options": [third, shared]},
        "unmatched": {"reason": "empty", "options": []},
    }
    one, two = stage1_candidates.grouped_choices(pending)
    assert (one["key"], one["ids"], two["key"], two["ids"]) == (
        "F1",
        ["b", "c"],
        "F2",
        ["a"],
    )
    assert [o["assignments"] for o in one["options"]] == [
        {"b": first, "c": second},
        {"b": shared, "c": shared},
    ]
    assert all(not option["suggested_ids"] for family in (one, two) for option in family["options"])


def test_template_retains_child_order_and_respects_the_live_search_limit(monkeypatch):
    from markush import fragment_split
    from markush.substituents.fragments import templates

    assert fragment_split.parse_fragment_template is templates.parse_fragment_template
    assert fragment_split.child_ownership_query is templates.child_ownership_query
    assert fragment_split.rejoin_template is templates.rejoin_template
    original = "CC([*:4])O"
    site, scaffold, count, _, labels = templates.parse_fragment_template(
        original,
        "[*:2]C([*:4])[*:1]",
        replacement_format="smiles",
        return_labels=True,
    )
    assert (site, count, labels) == (4, 2, ["R1", "R2"])
    branches = fragment_split.match_fragment_to_template(original, scaffold, count)
    assert branches == ("C[*:2]", "O[*:3]")
    assert templates.rejoin_template(scaffold, branches) == "CC(O)[*:1]"
    assert templates.rejoin_template(scaffold, list(reversed(branches))) is None
    monkeypatch.setattr(fragment_split, "MAX_TEMPLATE_STATES", 0)
    with pytest.raises(fragment_split.TemplateSearchLimit):
        fragment_split.match_fragment_to_template(original, scaffold, count)

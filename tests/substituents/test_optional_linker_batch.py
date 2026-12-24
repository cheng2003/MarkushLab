"""Focused regressions for optional linker omissions in Stage 1 batches."""

import pytest

from markush.chemistry import import_csv, molecule, rebuild, split_linked_r_values
from markush.linked_r_batch import chain_split_plan, linked_r_chain
from tests.support.stage1_integrity import inputs, series


def _case(core, assignments, *, source_core="c1ccccc1[*:1]"):
    rows = import_csv(inputs(source_core, assignments))
    edges = linked_r_chain(molecule(core))
    return rows, edges, chain_split_plan(series(core, assignments), rows, edges)


def _rebuild_all(core, plan):
    return {identifier: rebuild(core, parts) for identifier, parts in plan["assignments"].items()}


@pytest.mark.parametrize("reverse", [False, True])
def test_two_middle_linkers_are_inferred_from_a_complete_batch_reference(reverse):
    core = "c1ccccc1[*:1][*:2][*:3][*:4]"
    pairs = [("A", ["ONSC[*:1]"]), ("B", ["OC[*:1]"])]
    assignments = dict(reversed(pairs) if reverse else pairs)
    rows, edges, plan = _case(core, assignments)

    assert len(edges) == 3
    assert not plan["pending_groups"]
    assert set(plan["assignments"]) == set(assignments)
    assert _rebuild_all(core, plan) == {row["id"]: row["key"] for row in rows}
    values, _ = split_linked_r_values(plan["assignments"]["B"])
    dummy_links = [value for value in values.values() if "[*:" in value and "-" in value]
    assert len(dummy_links) == 2


def test_nonconsecutive_site_numbers_do_not_change_cut_selection():
    core = "c1ccccc1[*:1][*:3][*:5][*:8]"
    assignments = {"A": ["ONSC[*:1]"], "B": ["OC[*:1]"]}
    rows, edges, plan = _case(core, assignments)

    assert len(edges) == 3
    assert not plan["pending_groups"]
    assert _rebuild_all(core, plan) == {row["id"]: row["key"] for row in rows}


def test_nonadjacent_omissions_are_inferred_from_the_complete_reference():
    core = "c1ccccc1[*:1][*:2][*:3][*:4][*:5]"
    assignments = {"A": ["ONCSC[*:1]"], "B": ["OCC[*:1]"]}
    rows, _, plan = _case(core, assignments)

    assert not plan["pending_groups"]
    assert set(plan["assignments"]) == {"A", "B"}
    assert _rebuild_all(core, plan) == {row["id"]: row["key"] for row in rows}
    values, _ = split_linked_r_values(plan["assignments"]["B"])
    assert "-" in values["R2"] and "-" in values["R4"]
    assert rebuild(core, plan["assignments"]["A"]) == rows[0]["key"]


def test_repeated_same_elements_with_multiple_reasonable_cuts_require_review():
    core = "c1ccccc1[*:1][*:2][*:3][*:4]"
    assignments = {"A": ["OCCC[*:1]"], "B": ["OC[*:1]"]}
    _, _, plan = _case(core, assignments)

    # Repeated atom identities can support more than one chemically valid boundary;
    # don't lock a cut solely because one traversal happened to find it first.
    assert "B" not in plan["assignments"]
    pending = next(item for item in plan["pending_groups"] if "B" in item["ids"])
    assert len(pending["optional_bond_cuts"]) == 3


def test_retained_positions_must_be_supported_by_the_same_reference():
    core = "c1ccccc1[*:1][*:2][*:3][*:4]"
    # Only A has the proximal carbon. Only B has the terminal oxygen.
    assignments = {"A": ["FNSC[*:1]"], "B": ["ONSS[*:1]"], "C": ["OC[*:1]"]}
    _, _, plan = _case(core, assignments)
    assert set(plan["assignments"]) == {"A", "B"}
    pending, = plan["pending_groups"]
    assert pending["ids"] == ["C"] and pending["optional_bond_cuts"]


def test_short_structure_without_a_complete_reference_does_not_force_two_linkers():
    core = "c1ccccc1[*:1][*:2][*:3][*:4]"
    assignments = {"B": ["OC[*:1]"]}
    _, _, plan = _case(core, assignments)

    assert "B" not in plan["assignments"]
    assert any("B" in item["ids"] for item in plan["pending_groups"])

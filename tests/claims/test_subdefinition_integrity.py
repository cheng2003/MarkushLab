"""Trace and validation coverage for partially matched child variables."""

import pytest

from markush.chemistry import import_csv
from markush.contracts import Revision
from markush.fragment_split import preview_fragment_split
from markush.assignment_trace import input_assignment_trace
from tests.support.stage1_integrity import clean_stage1, compute, inputs, series


def _definition(core, original, template):
    group = series(core, {"A": [original]})
    rules = Revision(batch_id="b", stage=1, title="test", groups=[group]).model_dump()
    definition = preview_fragment_split(rules, original, template, group_name="G",
                                        replacement_format="smiles")["definition"]
    return group, definition


def _trace(group):
    row, = import_csv(inputs(group["core"], group["assignments"]))
    trace = input_assignment_trace(row, {"groups": [group]})
    assignment, = trace["assignments"]
    return trace, assignment


def test_unreconstructable_child_stays_visible_as_unresolved():
    group, definition = _definition("N[*:2]", "C[*:2]", "[*:2]C[*:3]")
    definition["options"][0]["value"] = "Cl[*:2]"
    group["sub_definitions"] = [definition]

    _, assignment = _trace(group)

    child, = assignment["sub_definitions"]
    assert child["status"] == "unresolved"
    assert child["fragment"] == "C[*:2]"
    assert child["values"] == [{"name": definition["variables"][0], "kind": "unresolved", "value": None}]


def test_symmetric_child_template_is_reported_as_ambiguous():
    original = "Fc1cccc(Cl)c1[*:2]"
    group, definition = _definition("N[*:2]", original, "[*:2]c1c([*:1])cccc1[*:3]")
    group["sub_definitions"] = [definition]

    _, assignment = _trace(group)

    child, = assignment["sub_definitions"]
    assert child["status"] == "ambiguous"
    assert child["fragment"] == original
    assert all(value["kind"] == "unresolved" and value["value"] is None for value in child["values"])


def test_verified_hydrogen_is_distinguished_from_an_unresolved_empty_value():
    group, definition = _definition("N[*:2]", "C[*:2]", "[*:2]C[*:3]")
    group["sub_definitions"] = [definition]

    _, assignment = _trace(group)

    child, = assignment["sub_definitions"]
    assert child["status"] == "verified"
    assert child["fragment"] == "C[*:2]"
    assert child["values"] == [{"name": definition["variables"][0], "kind": "hydrogen", "value": None}]


@pytest.mark.parametrize("source", ["manual", "upper"])
@pytest.mark.parametrize("value", ["Cl[*:2]", ""])
def test_invalid_child_value_from_any_source_is_flagged_and_blocks_clean_stage1(source, value):
    group, definition = _definition("N[*:2]", "C[*:2]", "[*:2]C[*:3]")
    definition["source"] = source
    definition["options"][0]["value"] = value
    group["sub_definitions"] = [definition]

    result = compute(inputs(group["core"], group["assignments"]), [group])

    assert result["validation"]["status"] == "needs_correction"
    assert any(issue["code"] == "invalid_sub_definition" and issue["id"] == "A"
               for issue in result["validation"]["issues"])
    assert not clean_stage1(result)


def test_unrelated_child_definition_is_not_traced_or_reported_as_invalid():
    group, definition = _definition("N[*:2]", "C[*:2]", "[*:2]C[*:3]")
    group["assignments"]["B"] = ["CC[*:2]"]
    group["sub_definitions"] = [definition]

    row = next(row for row in import_csv(inputs(group["core"], group["assignments"])) if row["id"] == "B")
    trace = input_assignment_trace(row, {"groups": [group]})
    result = compute(inputs(group["core"], group["assignments"]), [group])

    assert trace["assignments"][0].get("sub_definitions", []) == []
    assert not any(issue["code"] == "invalid_sub_definition" for issue in result["validation"]["issues"])

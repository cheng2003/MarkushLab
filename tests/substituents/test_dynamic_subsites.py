"""Dynamic subvariable regressions for seven linked branch positions."""

from markush.chemistry import import_csv, rebuild
from markush.contracts import Revision
from markush.fragment_split import preview_fragment_split
from markush.assignment_trace import input_assignment_trace
from tests.support.stage1_integrity import compute, inputs, series


CORE = "N[*:9]"
VARIABLE_COUNT = 7


def _chain(branches):
    atoms = [f"C({branch})" if branch else "C" for branch in branches]
    return "[*:9]" + "".join(atoms) + "C"


def _case():
    complete = ["F"] * VARIABLE_COUNT
    partly_hydrogen = ["F", None, "F", None, "F", "F", None]
    assignments = {"A": [_chain(complete)], "B": [_chain(partly_hydrogen)]}
    group = series(CORE, assignments, list(assignments.values()))
    rules = Revision(batch_id="b", stage=1, title="dynamic children", groups=[group]).model_dump()
    template = "[*:9]" + "".join(f"C([*:{index}])" for index in range(1, VARIABLE_COUNT + 1)) + "C"
    preview = preview_fragment_split(rules, assignments["A"][0], template,
                                    group_name="G", replacement_format="smiles")
    group["sub_definitions"] = [preview["definition"]]
    return group, rules, preview, inputs(CORE, assignments)


def test_preview_and_revision_accept_seven_dynamic_subvariables():
    group, _, preview, _ = _case()

    assert len(preview["variables"]) == VARIABLE_COUNT
    assert len(preview["matched_fragments"]) == 2
    validated = Revision(batch_id="b", stage=1, title="dynamic children", groups=[group])
    assert len(validated.groups[0].sub_definitions[0].variables) == VARIABLE_COUNT


def test_full_and_hydrogen_cases_keep_all_children_and_rebuild_per_input():
    group, rules, preview, data = _case()
    rules["groups"][0] = group
    result = compute(data, [group])

    assert result["exact"]
    assert result["verified_ids"] == ["A", "B"]
    rows = import_csv(data, retain_unspecified=True)
    for row in rows:
        trace = input_assignment_trace(row, rules)
        assert trace["source"]["line"] == row["line"]
        assert trace["status"] == "rebuilt"
        assignment, = trace["assignments"]
        definition, = assignment["sub_definitions"]
        assert definition["status"] == "verified"
        assert definition["fragment"] == group["assignments"][row["id"]][0]
        assert len(definition["values"]) == VARIABLE_COUNT
        assert {item["name"] for item in definition["values"]} == set(preview["variables"])
        occupied = set(range(7)) if row["id"] == "A" else {0, 2, 4, 5}
        assert {v["name"]: (v["kind"], v["value"]) for v in definition["values"]} == {
            "R9" + letter: (("fragment", f"F[*:{i+2}]") if i in occupied else ("hydrogen", None))
            for i, letter in enumerate("abcdefg")
        }
        assert rebuild(CORE, group["assignments"][row["id"]]) == row["key"]

    hydrogen = next(row for row in rows if row["id"] == "B")
    hydrogen_trace = input_assignment_trace(hydrogen, rules)["assignments"][0]["sub_definitions"][0]
    assert sum(value["kind"] == "hydrogen" for value in hydrogen_trace["values"]) == 3
    assert sum(value["kind"] == "fragment" for value in hydrogen_trace["values"]) == 4

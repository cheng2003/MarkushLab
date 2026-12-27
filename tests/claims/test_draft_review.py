"""A recoverable warning can point back to a claim, a variable and its rows."""

from copy import deepcopy
import pytest
from markush.contracts import Revision
from tests.claims.test_claim_body import example_rules
from markush.claims.draft_review import audit_draft
from markush.revisions.validation import stage1_preview


def test_independent_and_dependent_references_are_separate_and_read_only():
    r = example_rules()
    before = deepcopy(r)
    d = stage1_preview(r)
    assert r == before
    assert d["local_review"] == dict(checked=3, skipped=0, findings=[], count=0)
    draft = deepcopy(d)
    assert audit_draft(r, d) == d["local_review"] and draft == d


@pytest.mark.parametrize(
    "change,expected",
    [
        ("omit", "missing_value"),
        ("swap", "different_site"),
        ("figure", "figure_mismatch"),
        ("ref", "diagram_reference"),
        ("term", "unlisted_value"),
        ("rename", "diagram_reference"),
        ("missing", "figure_mismatch"),
        ("repeat", "repeated_value"),
        ("definition", "missing_definition"),
    ],
)
def test_trace_definition_value_and_picture_disagreements(change, expected):
    r = example_rules()
    d = stage1_preview(r)
    mappings = d["structure_review"]["mappings"]
    first = list(mappings[0])
    if change == "omit":
        mappings.pop(0)
    if change == "swap":
        first[2] = "R8"
        mappings[0] = tuple(first)
    if change == "figure":
        d["fragments"][0]["smiles"] = mappings[1][-1]
    if change == "missing":
        d["fragments"].pop(0)
    if change == "ref":
        d["body"][1]["label"] = "式（I-2）"
    if change == "rename":
        d["body"][1]["site_labels"] = {"1": "R7"}
    if change == "term":
        mappings.append((*first[:4], "O[*:1]"))
    if change == "repeat":
        mappings.append(tuple(first))
    if change == "definition":
        d["body"] = [b for b in d["body"] if b.get("role") != "limit"]
    original = deepcopy(d)
    result = audit_draft(r, d)
    row = next(item for item in result["findings"] if item["code"] == expected)
    assert row["claim"] == 1 and row["group"] == "G"
    assert row["site"] == "R1"
    if change != "term":
        assert "A" in row["ids"]
    assert result["count"] >= 1 and original == d


def test_common_short_names_hydrogen_and_subsets_need_no_picture():
    r = example_rules()
    r["claims"] = r["claims"][:1]
    r["groups"][0]["assignments"] = {"A": ["F[*:1]"], "B": ["Br[*:1]"], "C": ["[H][*:1]"]}
    d = stage1_preview(r)
    assert not d["fragments"]
    assert d["local_review"]["count"] == 0 and d["local_review"]["checked"] == 3
    mappings = d["structure_review"]["mappings"]
    mappings[0] = (*mappings[0][:3], "溴", mappings[0][4])
    (mismatch,) = audit_draft(r, d)["findings"]
    assert mismatch["code"] == "text_value" and mismatch["ids"] == ["A"]


def test_nonqualifying_child_value_identifies_only_the_restricted_claim():
    r = example_rules()
    d = stage1_preview(r)
    mappings = d["structure_review"]["mappings"]
    mappings[-1] = ("2", *mappings[1][1:])
    result = audit_draft(r, d)
    assert {item["claim"] for item in result["findings"]} == {2}
    assert next(item["ids"] for item in result["findings"] if item["code"] == "missing_value") == ["A"]


def test_a_shared_value_is_attributed_only_to_rows_allowed_by_this_child():
    rules = example_rules()
    first = ["F[*:1]", "C[*:2]"]
    rules["groups"][0].update(
        core="c1nc([*:2])ccc1[*:1]",
        assignments={"A": first, "B": ["F[*:1]", "CC[*:2]"]},
    )
    rules["claims"][1]["combinations"] = {"G": [first]}
    draft = stage1_preview(rules)
    assert not draft["local_review"]["count"]
    mapping = draft["structure_review"]["mappings"]
    mapping[:] = [row for row in mapping if not (row[0] == "2" and row[2] == "R1")]
    (warning,) = audit_draft(rules, draft)["findings"]
    assert warning["claim"] == 2 and warning["site"] == "R1" and warning["ids"] == ["A"]


def test_mixed_x_sites_do_not_hide_ordinary_r_value_disagreements():
    r = Revision(
        batch_id="demo",
        stage=1,
        title="mixed",
        groups=[
            dict(
                name="G",
                core="[cH:1]1cccc([*:3])c1",
                x_sites=1,
                assignments={"A": ["X1=CH", "F[*:3]"], "B": ["X1=N", "Cl[*:3]"]},
            )
        ],
    ).model_dump()
    d = stage1_preview(r)
    assert d["local_review"]["checked"] == 2
    assert not d["local_review"]["count"]
    assert d["local_review"]["skipped"] == 1
    d["structure_review"]["mappings"].pop()
    (issue,) = audit_draft(r, d)["findings"]
    assert (issue["claim"], issue["site"], issue["ids"]) == (1, "R3", ["B"])
    next(item for item in d["body"] if item["kind"] == "formula")["x_sites"] = 0
    assert "diagram_reference" in [item["code"] for item in audit_draft(r, d)["findings"]]

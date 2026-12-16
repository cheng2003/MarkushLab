"""Local comparison of previously verified positional cuts. No model or storage."""
from time import monotonic

import pytest

from markush.chain_advisor import compare_tools
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.contracts import DrawingComparison
from markush.drawing_advisor import DrawingTools
from markush.stage1_drawing import catalog


SINGLE = ("Cc3ccc(F)cc3", "Oc3cc(Cl)ccn3", "Nc3ccc(C#N)cc3", "CCc3ncc(C)cc3", "NC(=O)c3ccc(Cl)cc3")
RING, FIRST, LAST = "after_first_ring", "after_unit_1", "before_last_unit"


def position_comparison(tails, choices, *, held=(), excluded=()):
    template = "N#Cc1nnc({})c2ccccc12"
    data = "id,SMILES\n" + "".join(f"{i},{template.format(t)}\n" for i,t in enumerate(tails, 1))
    records = import_csv(data.encode())
    core = normalize_markush_smiles(template.format("[*:8][*:14]"))
    trial = catalog(dict(records=records, formula=dict(core=core), protected=[], history={}))
    positions = {p["id"]:p["options_by_id"] for p in trial["position_choices"]}
    families = {k:f["key"] for f in trial["families"] for k in f["ids"]}
    selections = [dict(family=families[k], option=positions[rule][k], ids=[k]) for k,rule in choices.items()]
    body = DrawingComparison(job_id="test", expected_head=None, selections=selections, held_ids=[*choices, *held],
                             excluded_ids=list(excluded), family=None, use_model=False)
    tools = DrawingTools("test", None, records, None, {}, [], trial, body)
    report = compare_tools(tools, body, monotonic(), fixed=True, cache=None, snapshot=None)
    passed = [t for t in report["trials"] if t["passed"]]
    assert len(passed) == 2 and all(t["scope_complete"] for t in passed)
    remaining = families.keys() - choices.keys() - set(held) - set(excluded)
    for t in passed:
        picks = t["proposal"]["picks"]
        assert {k for p in picks for k in p["ids"]} == remaining
        assert t["after"] == len(remaining) + len(choices)
    return report, positions


@pytest.mark.parametrize("choices,expected", [
    ({"1":FIRST}, None),                   # fewer extras contradict the user's explicit cut
    ({"1":RING}, 1),                        # ordinary ranking agrees with the example
    ({"1":RING, "3":FIRST}, None),          # two incompatible examples, never majority vote
])
def test_position_preselection_respects_current_not_just_saved_choices(choices, expected):
    report, _ = position_comparison(SINGLE, choices)
    assert [t["extras"] for t in report["trials"]] == [15, 20]
    assert report["local_selected"] == 1
    assert report["preselected"] == expected


@pytest.mark.parametrize("tail,ranked,expected", [
    ("Oc3ccc(NC(C)=O)cc3", 2, None),  # first unit wins on scope, conflicts with chosen last unit
    (SINGLE[4], 1, 1),                # the retained ring trial has the exact same picks as last unit
])
def test_duplicate_position_plans_compared_by_remaining_picks(tail, ranked, expected):
    tails = (*SINGLE[:2], "CCOc3ccc(-c4ncccc4C)cc3", tail)
    report, positions = position_comparison(tails, {"3":LAST})
    assert len(positions) == 3 and len(report["trials"]) == 2
    assert positions[RING]["3"] != positions[LAST]["3"]
    assert all(positions[RING][k] == positions[LAST][k] for k in ("1","2","4"))
    assert report["trials"][0]["proposal"]["choice"] == RING
    assert report["local_selected"] == ranked
    assert report["preselected"] == expected


def test_held_and_excluded_rows_are_neither_examples_nor_targets():
    report, _ = position_comparison(SINGLE, {}, held=("1",), excluded=("3",))
    assert report["local_selected"] == report["preselected"] == 1

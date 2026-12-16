"""Compare only full, independently rebuilt alternatives without changing a draft."""
from copy import deepcopy
import json

import pytest

from markush import drawing_alternatives as comparison
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.contracts import DrawingPreview
from markush.stage1_drawing import catalog, make_plan


def drawing(core="c1ccc([*:1][*:2])cc1", smiles=("CCc1ccccc1", "NNc1ccccc1")):
    rows = import_csv(("id,SMILES\n" + "".join(f"K{i},{s}\n" for i, s in enumerate(smiles))).encode())
    formula = dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)
    trial = catalog(dict(formula=formula, records=rows, protected=[], history={}))
    body = DrawingPreview(job_id="synthetic", expected_head=None)
    baseline = make_plan("b", None, rows, None, {}, trial, body)
    return dict(batch="b", previous=None, records=rows, prior=None, history={}, decisions=[],
                trial=trial, body=body, baseline=baseline)


@pytest.mark.parametrize("core, smiles, near, far", [
    ("c1ccc([*:1][*:2])cc1", ("CCc1ccccc1", "NNc1ccccc1"), "R1", "R2"),
    ("O=C(N[*:9][*:4])c1cnccc1", ("CCNC(=O)c1cnccc1", "NONC(=O)c1cnccc1"), "R9", "R4"),
    ("Fc1ccc([*:8][*:7])cc1 |$;;;;;Rb;Ra;;$|", ("CCc1ccc(F)cc1", "ONc1ccc(F)cc1"), "Rb", "Ra"),
    ("Fc1ccc([*:8][*:7])cc1", ("[13CH3]Cc1ccc(F)cc1", "ONc1ccc(F)cc1"), "R8", "R7"),
])
def test_full_comparison_uses_real_anchors_and_preserves_every_input(core, smiles, near, far):
    args = drawing(core, smiles)
    assert args["baseline"]["outcome"]["draft_scope"]["extra_count"] == 2
    before = deepcopy(args)
    direct, hydrogen = comparison.scope_options(**args)
    assert (direct["key"], hydrogen["key"]) == ("direct", "terminal_h")
    assert near in direct["label"] and "单键" in direct["label"]
    assert far in hydrogen["label"] and "H" in hydrogen["label"]
    for choice in (direct, hydrogen):
        assert choice["verified"] == 2 and choice["ids"] == ["K0", "K1"]
        assert choice["scope_complete"] and choice["extra_count"] == 0
        assert json.loads(json.dumps(choice)) == choice
    assert before == args


def test_no_terminal_h_on_chlorine_means_no_partial_h_comparison():
    args = drawing("Fc1ccc([*:8][*:7])cc1", ("CCc1ccc(F)cc1", "ClNc1ccc(F)cc1"))
    direct, = comparison.scope_options(**args)
    assert (direct["key"], direct["verified"], direct["extra_count"]) == ("direct", 2, 0)


def test_preserves_an_unrelated_r_site_and_reports_real_remaining_extras():
    args = drawing("c1cc([*:3])cc([*:1][*:2])c1N", ("CCc1cc(F)ccc1N", "NNc1cc(Cl)ccc1N"))
    assert args["baseline"]["outcome"]["draft_scope"]["extra_count"] == 6
    direct, hydrogen = comparison.scope_options(**args)
    assert direct["extra_count"] == hydrogen["extra_count"] == 2


@pytest.mark.parametrize("guard", ["exclusion", "history", "lock", "manual", "undo", "limit", "count", "tail",
                                    "no_extra"])
def test_no_second_calculation_when_not_comparable(monkeypatch, guard):
    args = drawing()
    if guard == "exclusion":
        args["trial"]["excluded_ids"] = ["K0"]
    elif guard == "history":
        args["history"] = {"K1": {"chosen": ["x"]}}
    elif guard == "lock":
        args["decisions"] = [{"id": "K0", "kind": "lock"}]
    elif guard == "manual":
        args["body"] = DrawingPreview(job_id="synthetic", expected_head=None,
                                      selections=[dict(family="F1", option="O1", ids=["K1"])])
    elif guard == "undo":
        args["body"] = DrawingPreview(job_id="synthetic", expected_head=None, undo_ids=["K0"])
    elif guard == "limit":
        args["baseline"]["rules"]["write_combination_limits"] = True
    elif guard == "count":
        monkeypatch.setattr(comparison, "MAX_COMPARE_ROWS", 1)
    elif guard == "tail":
        monkeypatch.setattr(comparison, "MAX_TAIL_ATOMS", 2)
    else:
        args = drawing(smiles=("CCc1ccccc1", "COc1ccccc1"))
        assert not args["baseline"]["outcome"]["draft_scope"]["extra_count"]
    monkeypatch.setattr(comparison, "make_plan", lambda *a: pytest.fail("unexpected whole-draft calculation"))
    assert comparison.scope_options(**args) == []


def test_a_failed_alternative_does_not_hide_the_other_or_change_the_baseline(monkeypatch):
    args = drawing()
    before = deepcopy(args)
    calls = []

    def fault(*params):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("simulated engine failure")
        return make_plan(*params)

    monkeypatch.setattr(comparison, "make_plan", fault)
    hydrogen, = comparison.scope_options(**args)
    assert len(calls) == 2 and hydrogen["key"] == "terminal_h"
    assert args == before

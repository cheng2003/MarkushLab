"""A bridge may exchange local labels without changing its atom sources or its cut."""
from copy import deepcopy
from time import monotonic

import pytest
from rdkit import Chem

from markush.chemistry import import_csv, molecule, normalize_markush_smiles, rebuild
from markush.drawing_scratch import job_payload
from markush.site_equivalence import collapse
from markush.stage1_candidates import solve_rows
from markush.stage1_drawing import catalog
from markush.stage1_mutations import combo_key
from markush.total_formula import grown_reference_templates
from markush.workspace_proposals import evaluate


CORE = "NC([*:1])([*:2])C([*:3])C([*:4])([*:5])F"
SELF_CONTAINED = "NC1(Cl)CC(F)(Br)[C@H]1C"
OTHER_CUT = "NC1(Cl)CC(F)(Br)C1C"


def example(smiles):
    rows = import_csv(f"ID,SMILES\nA,{smiles}\n".encode(), retain_unspecified=True)
    return dict(core=normalize_markush_smiles(CORE)), rows


@pytest.mark.parametrize("smiles", ["NC1(Cl)CC(F)(Br)CC1", SELF_CONTAINED,
                                    SELF_CONTAINED.replace("@", "@@")])
def test_bridge_labels_collapse_only_with_a_complete_source_and_isomeric_cut(smiles):
    group, rows = example(smiles)
    payload = job_payload(group, None, False, "bridge", rows, dict(history={}, protected=[]))
    summary, auto, pending = evaluate(group, rows)
    assert not pending and summary["equivalent"] == ["A"]
    assert catalog(payload)["auto"] == auto
    assert rebuild(group["core"], auto["A"]) == rows[0]["key"]
    assert sum(t.count("*") == 2 for t in auto["A"]) == 1
    if "@" in smiles:
        assert any("@" in t and t.count("*") == 2 for t in auto["A"])
    raw = catalog(payload, keep_equivalent_choices=True)
    assert len(raw["families"][0]["options"]) == (8 if "@" in smiles else 4)
    # Reversing the atom traversal must not change the labels or cut.
    mol = molecule(smiles)
    text = Chem.MolToSmiles(mol, canonical=False, rootedAtAtom=mol.GetNumAtoms()-1)
    assert combo_key(evaluate(*example(text))[1]["A"]) == combo_key(auto["A"])


def test_two_distinct_bridge_placements_stay_manual():
    group, rows = example(OTHER_CUT)
    _, raw = solve_rows(group, rows)
    assert len(raw["A"]["options"]) == 8
    summary, auto, pending = evaluate(group, rows)
    assert not auto and summary["ambiguous"] == ["A"]
    options = pending["A"]["options"]
    assert len(options) == len(pending["A"]["alignments"]) == 2
    assert {next(t for t in p if t.endswith("[*:3]")) for p in options} == {"[H][*:3]", "C[*:3]"}
    assert all(rebuild(group["core"], p) == rows[0]["key"] for p in options)


def test_input_only_stereo_without_an_independent_cut_is_not_an_automatic_match():
    group, rows = example("NC1(Cl)[C@H](C)C(F)(Br)[C@@H]1I")
    summary, auto, pending = evaluate(group, rows)
    assert not auto and summary["ambiguous"] == ["A"]
    assert len(pending["A"]["alignments"]) == 2
    assert all(rebuild(group["core"], p) != rows[0]["key"] for p in pending["A"]["options"])


@pytest.mark.parametrize("reason", ["saved", "history", "incomplete", "pinned", "missing_alignment",
                                    "unproven_projection", "different_source"])
def test_saved_and_unproved_bridge_allocations_stay_available(reason, monkeypatch):
    group, rows = example(SELF_CONTAINED)
    auto, pending = solve_rows(group, rows)
    original = deepcopy(pending["A"]["options"])
    inherited = next(p for p in original if rebuild(group["core"], p) != rows[0]["key"])
    kwargs = {}
    if reason == "saved":
        kwargs.update(preferred={"A": inherited}, require_match=True)
    elif reason == "history":
        kwargs["protected"] = {"A": dict(chosen=list(combo_key(inherited)))}
    elif reason == "incomplete":
        pending["A"]["candidates_truncated"] = True
    elif reason == "pinned":
        group["pins"] = [dict(core=group["core"], atoms=[a.GetIdx() for a in molecule(
            group["core"]).GetAtoms() if not a.GetAtomicNum()])]
    elif reason == "missing_alignment":
        pending["A"]["alignments"].append([999])
    elif reason == "different_source":
        rows[0]["raw"] = "CO"
    else:
        monkeypatch.setattr("markush.site_equivalence._projection", lambda *a: None)
    assert not collapse(group, rows, auto, pending, **kwargs)
    assert not auto and pending["A"]["options"] == original


def test_preferred_direct_bridge_orientation_is_preserved():
    group, rows = example(SELF_CONTAINED)
    auto, pending = solve_rows(group, rows)
    preferred = next(p for p in reversed(pending["A"]["options"])
                     if rebuild(group["core"], p) == rows[0]["key"])
    assert collapse(group, rows, auto, pending, preferred={"A": preferred}, require_match=True) == ["A"]
    assert auto["A"] == preferred and not pending


def independent_sizes(reference, target, maps):
    mols = list(map(molecule, [reference, target]))
    alignment = dict(reference_index=0, states=["reference", "timeout"],
                     maps=[[{i: i for i in range(mols[0].GetNumAtoms())}], maps])
    cores = grown_reference_templates(mols, alignment, monotonic()+5, min_atoms=5,
                                     exclude_stereo=True, require_alignment=False,
                                     include_constituent_rings=True)
    return [core.GetNumHeavyAtoms() for core in cores]


def test_independent_ring_growth_ignores_unfinished_correspondence():
    # A provisional alignment puts an external stereocentre on a ring carbon.
    ref, target = "Oc1ccccc1", "C[C@H](F)Oc1ccccc1"
    assert independent_sizes(ref, target, [{1: 1}]) == independent_sizes(ref, target, []) == [7, 6]


def test_independent_ring_growth_checks_stereo_at_each_actual_placement():
    assert not independent_sizes("C1CCCCC1", "C[C@H]1CCCCN1", [])
    # The first ring carries a specified centre. The second one is safe.
    assert independent_sizes("C1CCCCC1", "C[C@H]1CCCCN1CC2CCCCC2", []) == [6]

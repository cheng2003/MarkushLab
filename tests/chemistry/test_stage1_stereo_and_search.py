"""Independent structures for ambiguity, incomplete searches and stereo-safe redraws."""
from copy import deepcopy

import pytest
from rdkit import Chem

from markush import chemistry, linked_r_batch, linked_r_graph, stage1_candidates, standalone_sites
from markush.chemistry import import_csv, molecule, normalize_markush_smiles, rebuild, serialize_draft_mol
from markush.core_edit import _split_remaining
from markush.stage1_candidates import solve_rows
from markush.stage1_mutations import combo_key


def case(core, *targets, **kw):
    group = dict(core=normalize_markush_smiles(core), **kw)
    rows = import_csv(("id,SMILES\n" + "".join(f"{i},{t}\n" for i,t in enumerate(targets))).encode())
    assert all(not row["problems"] for row in rows)
    return group, rows


def check(group, row, terms):
    assert rebuild(group["core"], terms, x_sites=group.get("x_sites", 0),
                   atom_choices=group.get("atom_choices")) == row["key"]


@pytest.mark.parametrize("core,left,right", [
    ("N#Cc1nc(C=C[*:12])cc(Br)c1", "N#Cc1nc(/C=C/Cl)cc(Br)c1", r"N#Cc1nc(/C=C\F)cc(Br)c1"),
    ("CC([*:12])N[C@H](Br)CO", "C[C@H](F)N[C@H](Br)CO", "C[C@@H](F)N[C@H](Br)CO"),
    ("CC([*:12])C#N", "C[C@H](Br)C#N", "C[C@@H](Br)C#N"),
])
def test_unspecified_tetrahedra_retain_each_input_but_missing_ez_requires_redraw(core, left, right):
    group, rows = case(core, left, right)
    original = deepcopy((group, rows))
    auto, pending = solve_rows(group, rows)
    assert (group, rows) == original
    if "@" in left:
        assert not pending and set(auto) == {"0", "1"}
        assert auto["0"] == auto["1"]
        assert solve_rows(group, rows[::-1]) == (auto, pending)
    else:
        assert not auto and set(pending) == {"0", "1"}
    for row, opposite in (rows, rows[::-1]):
        if "@" in left:
            key = row["key"]
            assert rebuild(group["core"], auto[row["id"]], input_key=key) == key
            assert rebuild(group["core"], auto[row["id"]]) != key
            symbol = "Br" if "C#N" in core else "F"
            suggestion = normalize_markush_smiles(row["raw"].replace(symbol, "[*:12]"))
        else:
            item = pending[row["id"]]
            assert item["code"] == "stereo_missing" and not item["options"]
            assert "补" in item["reason"]
            suggestion = item["suggested_core"]
        edited = molecule(suggestion)
        before = molecule(group["core"])
        Chem.RemoveStereochemistry(edited)
        Chem.RemoveStereochemistry(before)
        assert serialize_draft_mol(edited) == serialize_draft_mol(before)
        revised = dict(core=suggestion)
        accepted, rejected = solve_rows(revised, rows)
        assert set(accepted) == {row["id"]}
        check(revised, row, accepted[row["id"]])
        assert rejected[opposite["id"]]["code"] == "stereo_conflict"
        assert "suggested_core" not in rejected[opposite["id"]]


def test_missing_stereo_never_replaces_an_existing_center_or_changes_numbering(monkeypatch):
    group, rows = case("CC([*:12])N[C@H](Br)CO", "C[C@H](F)N[C@@H](Br)CO")
    auto, pending = solve_rows(group, rows)
    assert not auto and pending["0"]["code"] == "stereo_conflict"
    assert "suggested_core" not in pending["0"]
    # If a decomposition ever renumbers the port, its core is not a safe proposal.
    def invalid(*args, **kw):
        return dict(groups=[dict(core="C[C@H]([*:13])N[C@@H](Br)CO",
                                 assignments={"0": ["F[*:13]"]})], pending=[])
    monkeypatch.setattr(stage1_candidates, "decompose", invalid)
    auto, pending = solve_rows(group, rows)
    assert not auto and "suggested_core" not in pending["0"]


@pytest.mark.parametrize("core,target,kwargs", [
    ("NC=C[*:6][*:7]", "N/C=C/CO", {}),
    ("N#C[C:1](=O)NC=C[*:6]", r"N#CC(=O)N/C=C\Cl", dict(x_sites=1, atom_choices={"X1":["C", "N"]})),
    ("NC=C([*:6])[*:7]", "N/C=C(/F)Cl", {}),
])
def test_a_concrete_or_truncated_stereo_core_is_not_a_replacement_for_the_drawing(core, target, kwargs):
    group, rows = case(core, target, **kwargs)
    auto, pending = solve_rows(group, rows)
    assert not auto and pending["0"]["code"] == "stereo_missing"
    assert "E/Z" in pending["0"]["reason"] and "suggested_core" not in pending["0"]


def test_stereo_proposal_preserves_numbered_alias_and_isotope():
    group, rows = case("[13CH3]C=C[*:3] |$;;;Ra$|", "[13CH3]/C=C/F")
    auto, pending = solve_rows(group, rows)
    assert not auto and pending["0"]["suggested_core"] == "[13CH3]/C=C/[*:3] |$;;;Ra$|"
    changed = {"core": pending["0"]["suggested_core"]}
    accepted, blocked = solve_rows(changed, rows)
    assert not blocked
    check(changed, rows[0], accepted["0"])


def test_explicit_stereo_disambiguates_repeated_ports_for_both_enantiomers():
    group, rows = case("N#CC[C@]([*:8])([*:9])O", "N#CC[C@](Br)(I)O", "N#CC[C@@](Br)(I)O")
    auto, pending = solve_rows(group, rows)
    assert not pending and set(auto) == {"0", "1"}
    for row, expected in zip(rows, (["Br[*:8]", "I[*:9]"], ["Br[*:9]", "I[*:8]"]), strict=True):
        assert combo_key(auto[row["id"]]) == combo_key(expected)
        check(group, row, expected)


def diazole_cases():
    return case("Fc1c(Br)[c:1]([*:7])[n:2]([*:8])c1",
                "Fc1c(Br)nn(C)c1", "Fc1c(Br)n(C)nc1", "Fc1c(Br)[nH]nc1",
                "Fc1c(Br)n[nH]c1", "Fc1c(Br)c(Cl)n(O)c1",
                x_sites=2, atom_choices={"X1":["C","N"], "X2":["N"]})


def test_multi_x_distinguishes_local_vacancy_from_h_and_from_substitution():
    group, rows = diazole_cases()
    auto, pending = solve_rows(group, rows)
    assert not pending
    candidates = [["X1=N", "X2=N", "[*:7]", "C[*:8]"],
                  ["X1=N", "X2=N", "[*:8]", "C[*:7]"],
                  ["X1=N", "X2=N", "[*:8]", "[H][*:7]"],
                  ["X1=N", "X2=N", "[*:7]", "[H][*:8]"],
                  ["X1=C", "X2=N", "Cl[*:7]", "O[*:8]"]]
    for row, expected in zip(rows, candidates, strict=True):
        assert combo_key(auto[row["id"]]) == combo_key(expected)
        check(group, row, expected)
    assert solve_rows(group, rows[::-1]) == (auto, pending)


def test_equivalent_nitrogens_retain_both_numbered_local_vacancies():
    group, rows = case("Fc1c[c:1]([*:17])[n:2]([*:18])c1", "Fc1cnn(CC#N)c1",
                       x_sites=2, atom_choices={"X1":["C","N"],"X2":["N"]})
    auto, pending = solve_rows(group, rows)
    assert not auto and pending["0"]["code"] == "ambiguous_assignment"
    options = pending["0"]["options"]
    assert len(options) == 2
    assert {p for option in options for p in option if p.startswith("[*:")} == {"[*:17]", "[*:18]"}
    for option in options:
        check(group, rows[0], option)
    solved, errors = {}, {}
    _split_remaining(group, rows, solved, errors)
    assert not solved and errors["0"]["candidate_groups"] == options


def test_exhausted_vacancy_budget_blocks_earlier_valid_x_solution(monkeypatch):
    group, rows = diazole_cases()
    monkeypatch.setattr(stage1_candidates, "MAX_CONCRETE_TRIALS", 3)
    auto, pending = solve_rows(group, rows)
    assert not auto
    assert all(item["code"] == "search_limited" and not item["options"] for item in pending.values())
    assert "缺位" in pending["4"]["reason"]


@pytest.mark.parametrize("linker", ["COC", "CCOCC", "CNC"])
def test_symmetric_anchors_do_not_prove_equivalence_of_three_bridge_pairings(linker):
    group, rows = case("c1([*:1])c([*:2])c([*:3])c([*:4])c([*:5])c1[*:6]",
                       f"c12c({linker}2)c3c({linker}3)c4c1{linker}4")
    auto, pending = solve_rows(group, rows)
    assert not auto and len(pending["0"]["options"]) == 2
    paired = set()
    for terms in pending["0"]["options"]:
        check(group, rows[0], terms)
        paired.add(tuple(sorted(tuple(sorted(a.GetAtomMapNum() for a in molecule(part).GetAtoms()
                                             if not a.GetAtomicNum())) for part in terms)))
    assert paired == {((1,2), (3,4), (5,6)), ((1,6), (2,3), (4,5))}


def test_complete_candidates_across_two_independent_substituent_chains(monkeypatch):
    group, rows = case("Clc1c([*:1][*:2])cc([*:3][*:4])cn1", "Clc1c(CCC)cc(CCO)cn1")
    auto, pending = solve_rows(group, rows)
    assert not auto and len(pending["0"]["options"]) == 4
    for terms in pending["0"]["options"]:
        assert len(terms) == 4
        check(group, rows[0], terms)
    monkeypatch.setattr(linked_r_graph, "MAX_GRAPH_STATES", 3)
    auto, pending = solve_rows(group, rows)
    assert not auto and pending["0"]["code"] == "search_limited" and not pending["0"]["options"]


def test_unknown_segment_verification_error_is_not_a_proof_of_uniqueness(monkeypatch):
    group, rows = case("Clc1c([*:1][*:2])cc([*:3][*:4])cn1", "Clc1c(CCC)cc(CO)cn1")
    before, options = solve_rows(group, rows)
    assert not before and len(options["0"]["options"]) == 2
    original = linked_r_graph.validate_linked_r_values
    def reject_first(*args, **kwargs):
        monkeypatch.setattr(linked_r_graph, "validate_linked_r_values", original)
        raise ValueError("unclassified segment verification failure")
    monkeypatch.setattr(linked_r_graph, "validate_linked_r_values", reject_first)
    auto, pending = solve_rows(group, rows)
    assert not auto and pending["0"]["code"] == "calculation_failed"
    assert "unclassified" not in str(pending)


@pytest.mark.parametrize("module,core,target", [
    (linked_r_batch, "Clc1nc([*:4][*:7])cc(F)c1", "Clc1nc(COC)cc(F)c1"),
    (linked_r_graph, "Clc1nc([*:4]([*:7])[*:9])cc(F)c1", "Clc1nc(C(N)N)cc(F)c1"),
    (standalone_sites, "Clc1nc2c(cc1F)[*:7]2", "Clc1nc2c(cc1F)CCC2"),
])
@pytest.mark.parametrize("error", [RuntimeError, ValueError])
def test_unclassified_inner_rebuild_error_cannot_approve_the_remaining_choice(module, core, target, error,
                                                                             monkeypatch):
    group, rows = case(core, target)
    accepted, waiting = solve_rows(group, rows)
    assert accepted or waiting["0"]["options"]
    calls = []
    def inject(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise error("private diagnostic")
        return rebuild(*args, **kwargs)
    monkeypatch.setattr(module, "rebuild", inject)
    auto, pending = solve_rows(group, rows)
    assert calls and not auto
    assert pending["0"]["code"] == "calculation_failed" and not pending["0"]["options"]
    assert "private diagnostic" not in str(pending)


@pytest.mark.parametrize("core,target,count", [
    ("[*:4][*:1]c1ccc([*:2][*:3])cc1", "COc1ccc(NCC)cc1", 4),
    ("Nc1cc([*:1])cc([*:2][*:3])c1", "Nc1cc(COC)cc(CN)c1", 3),
])
def test_competing_scaffold_orientations_include_all_complete_linked_cuts(core, target, count):
    group, rows = case(core, target)
    auto, pending = solve_rows(group, rows)
    assert not auto and len(pending["0"]["options"]) == count
    assert "unsplit" not in pending["0"]
    for option in pending["0"]["options"]:
        check(group, rows[0], option)


def test_linked_orientation_search_aborts_on_a_limit_in_any_competing_placement(monkeypatch):
    group, rows = case("[*:4][*:1]c1ccc([*:2][*:3])cc1", "COc1ccc(NCC)cc1")
    monkeypatch.setattr(linked_r_graph, "MAX_GRAPH_STATES", 1)
    auto, pending = solve_rows(group, rows)
    assert not auto and pending["0"]["code"] == "search_limited"
    assert not pending["0"]["options"]


def test_chain_length_internal_failure_does_not_choose_the_other_length_or_affect_neighbours(monkeypatch):
    group, rows = case("N[C0-C3]C[C1-C4]O", "NCCCO", "NCCO")
    def inject(*args, **kwargs):
        result = rebuild(*args, **kwargs)
        if result == rows[0]["key"] and any("-" in part for part in args[1]):
            raise ValueError("do not echo")
        return result
    monkeypatch.setattr(chemistry, "rebuild", inject)
    auto, pending = solve_rows(group, rows)
    assert set(auto) == {"1"} and pending["0"]["code"] == "calculation_failed"
    assert "do not echo" not in str(pending)


def test_failure_while_verifying_a_concrete_subcore_blocks_a_competing_x_choice(monkeypatch):
    group, rows = case("Fc1c[c:1]([*:17])[n:2]([*:18])c1", "Fc1cnn(CC#N)c1",
                       x_sites=2, atom_choices={"X1":["C","N"],"X2":["N"]})
    def inject(core, parts, **kwargs):
        if "[*:17]" in core:
            raise ValueError("do not echo")
        return rebuild(core, parts, **kwargs)
    monkeypatch.setattr(chemistry, "rebuild", inject)
    auto, pending = solve_rows(group, rows)
    assert not auto and pending["0"]["code"] == "calculation_failed"
    assert "do not echo" not in str(pending)

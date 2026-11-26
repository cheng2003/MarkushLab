from itertools import product
from types import SimpleNamespace

import pytest

from markush import chemistry
from markush.chemistry import coverage, decompose, import_csv, molecule, rebuild

CORE = "[*:1]c1nccc([*:2])c1"


def test_true_difference_with_equal_product_count():
    rows = import_csv(b"no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n")
    group = decompose(rows, CORE)["groups"][0]
    assert coverage(rows, [group])["exact"]
    group["combinations"] = [group["assignments"]["1"], group["assignments"]["3"], ["Cl[*:1]", "CC[*:2]"]]
    outcome = coverage(rows, [group])
    assert outcome["generated_count"] == 3 and outcome["missing_ids"] == ["2"] and len(outcome["extras"]) == 1
    assert not coverage(rows, [group], limit=2)["complete"]


def test_stereo_swap_fails_per_id():
    rows = import_csv(b"no.,SMILES\n1,N[C@@H](C)c1ncccc1\n2,N[C@H](C)c1ncccc1\n")
    group1 = {"name": "1", "core": rows[1]["key"], "assignments": {"1":[]}}
    group2 = {"name": "2", "core": rows[0]["key"], "assignments": {"2":[]}}
    result = coverage(rows, [group1, group2])
    assert result["missing_ids"] == [] and result["extras"] == []
    assert not result["complete"] and [item["id"] for item in result["issues"]] == ["1", "2"]


def test_bridge_and_invalid_attachment():
    core = "[*:1]c1ccccc1[*:2]"
    assert rebuild(core, ["[*:1]OCO[*:2]"]) == import_csv(b"no.,SMILES\n1,c1ccc2c(c1)OCO2\n")[0]["key"]
    with pytest.raises(ValueError, match="R1、R2"):
        rebuild(core, ["[*:1]OCO[*:1]"])


def test_linker_keeps_two_fixed_rings_and_must_join_them():
    rows = import_csv(
        b"id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\n"
        b"C,Fc1ccc(COCc2ccccn2)cc1\nD,CC(=O)NCCO\n"
    )
    groups = [group for candidate in chemistry.propose(rows) for group in candidate["groups"]]
    linker, = [group for group in groups if set(group["assignments"]) == {"A", "B", "C"}]
    assert len(chemistry.Chem.GetMolFrags(molecule(linker["core"]))) == 2
    assert coverage(rows, groups)["exact"]
    with pytest.raises(ValueError, match="未连接"):
        rebuild(linker["core"], ["C[*:1]", "C[*:2]"])


def test_optional_substituent_can_be_hydrogen():
    rows = import_csv(
        b"id,SMILES\nA,Fc1nc2cc(NCC3CC3)ccc2s1\nB,Clc1nc2cc(NCC3CCC3)ccc2s1\n"
        b"C,Brc1nc2cc(NCC3CCOCC3)ccc2s1\nD,c1nc2cc(NCC)ccc2s1\nE,CNC(=O)C1CCCCC1\n"
    )
    groups = [group for candidate in chemistry.propose(rows) for group in candidate["groups"]]
    series, = [group for group in groups if set(group["assignments"]) == {"A", "B", "C", "D"}]
    assert any("[H]" in part for part in series["assignments"]["D"])
    assert coverage(rows, groups)["exact"]


@pytest.mark.parametrize("inputs", [
    b"1,FC(F)c1ncccc1\n2,ClC(Cl)c1ncccc1\n",
    b"1,FC(F)(F)c1ncccc1\n2,ClC(Cl)(Cl)c1ncccc1\n",
    b"1,F[C@](Cl)(Br)c1ncccc1\n2,F[C@@](Cl)(Br)c1ncccc1\n",
])
def test_multiple_substituents_at_one_unlabeled_atom_roundtrip(inputs):
    rows = import_csv(b"id,SMILES\n" + inputs)
    result = decompose(rows, "Cc1ncccc1")
    assert not result["pending"]
    outcome = coverage(rows, result["groups"])
    assert outcome["exact"]
    assert outcome["verified_ids"] == ["1", "2"]


def test_keeps_partial_mcs_only_after_round_trip(monkeypatch):
    rows = import_csv(b"no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n")
    monkeypatch.setattr(chemistry.rdFMCS, "FindMCS", lambda *_: SimpleNamespace(
        smartsString="c1ccncc1", canceled=True))
    candidate = chemistry.propose(rows)[0]
    assert candidate["search_limited"] is True
    assert candidate["method"] == "common_substructure"
    assert coverage(rows, candidate["groups"])["exact"]


def test_series_scaffold_fallback_still_checks_identity(monkeypatch):
    rows = import_csv(b"no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n")
    monkeypatch.setattr(chemistry, "scaffold", lambda _: (None, True))
    candidate = chemistry.propose(rows)[0]
    assert candidate["method"] == "series_scaffold"
    assert coverage(rows, candidate["groups"])["exact"]


def test_keeps_distinct_exact_r_site_options():
    rows = import_csv(b"no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n")
    candidate, = chemistry.propose(rows)
    alternative, = candidate["alternatives"]
    assert alternative["id"] == "C1-B"
    assert alternative["groups"][0]["core"] != candidate["groups"][0]["core"]
    assert coverage(rows, candidate["groups"])["exact"]
    assert coverage(rows, alternative["groups"])["exact"]


def test_cross_series_candidate_keeps_matching_family_and_separates_unrelated_structure():
    rows = import_csv(
        b"id,SMILES\n"
        b"1,COc1nc2cccc(NCCc3ccc(F)cc3)c2s1\n"
        b"2,COc1nc2cccc(NCCc3ccc(Cl)cc3)c2s1\n"
        b"3,COc1nc2cccc(NCCC3CCOCC3)c2s1\n"
        b"4,Cc1cncc(N2CCCCC2)c1\n"
    )
    merged, other = chemistry.propose(rows)
    assert merged["method"] in {"shared_ring_system", "shared_branch_core"}
    group, = merged["groups"]
    assert set(group["assignments"]) == {"1", "2", "3"}
    assert other["method"] == "fixed_structure" and other["input_ids"] == ["4"]
    assert coverage(rows, [group, *other["groups"]])["exact"]


def test_alignment_and_import_issues_are_explicit():
    rows = import_csv(b"no.,SMILES\n1,Fc1ccc(-c2ccc(Cl)cc2)cc1\n2,C1CC\n3,NC(C)c1ncccc1\n4,CC[NH3+].[Cl-]\n")
    assert rows[1]["problems"] == ["invalid_smiles"]
    assert rows[2]["problems"] == ["unspecified_stereo"]
    assert rows[3]["problems"] == ["multiple_components"]
    assert len(decompose(rows, "c1ccccc1")["pending"][0]["atoms"]) == 2


def test_x1_is_one_ring_position_with_correlated_r_values():
    core = "[*:1]c1cc[cH:1]cc1C(=O)N"
    observed = [["X1=CH", "F[*:1]"], ["X1=N", "Cl[*:1]"]]
    rows = import_csv(b"id,SMILES\nA,Fc1ccccc1C(N)=O\nB,Clc1ccncc1C(N)=O\n")
    group = {"name": "X", "core": core, "x1": True, "assignments": dict(zip(("A", "B"), observed))}
    outcome = coverage(rows, [group], scope="open")
    assert outcome["verified_ids"] == ["A", "B"]
    assert not outcome["exact"] and not outcome["missing_ids"] and not outcome["extras"]

    mixed = ["X1=N", "F[*:1]"]
    outcome = coverage(rows, [{**group, "combinations": [observed[1], mixed]}])
    assert outcome["verified_ids"] == ["A", "B"] and outcome["generated_count"] == 2
    assert outcome["missing_ids"] == ["A"]
    assert outcome["extras"] == [{
        "group": "X", "smiles": chemistry.identity(chemistry.molecule("Fc1ccncc1C(N)=O")), "fragments": mixed,
    }]
    for invalid in (["F[*:1]"], ["X1=N", "X1=CH", "F[*:1]"], ["X1=O", "F[*:1]"]):
        with pytest.raises(ValueError, match="X1"):
            rebuild(core, invalid, x1=True)


def test_element_choices_keep_fused_nitrogen_and_absent_substituents_correlated():
    rows = import_csv(b"id,SMILES\nA,CN1CCN(C(=O)c2c(Cl)c3ccccc3n2C)CC1\n"
                      b"B,CN1CCN(C(=S)c2c(Cl)n3ccccc3n2)CC1\n")
    group = {"name": "元素变化", "core": "CN1CCN(C(=[O:2])c2c([*:2])[c:1]3ccccc3n2[*:1])CC1",
             "x_sites": 2, "atom_choices": {"X1": ["C", "N"], "X2": ["O", "S"]},
             "assignments": {"A": ["X1=C", "X2=O", "C[*:1]", "Cl[*:2]"],
                             "B": ["X1=N", "X2=S", "[*:1]", "Cl[*:2]"]}}
    assert coverage(rows, [group])["exact"]
    with pytest.raises(ValueError, match="R2"):
        rebuild(group["core"], ["X1=N", "X2=S", "[*:1]", "[*:2]"],
                x_sites=2, atom_choices=group["atom_choices"])
    with pytest.raises(ValueError, match="X2"):
        rebuild(group["core"], ["X1=N", "X2=N", "[*:1]", "Cl[*:2]"],
                x_sites=2, atom_choices=group["atom_choices"])


def test_two_atom_variables_preserve_the_observed_pairs_and_substituents():
    rows = import_csv(b"id,SMILES\nA,NC(=O)c1cc(C)c(F)cc1Cl\nB,NC(=O)c1nc(CC)c(F)nc1Cl\n")
    observed = {"A": ["X1=CH", "X2=CH", "C[*:1]"], "B": ["X1=N", "X2=N", "CC[*:1]"]}
    group = {"name": "X", "core": "NC(=O)c1[cH:1]c([*:1])c(F)[cH:2]c1Cl", "x_sites": 2,
             "assignments": observed}
    assert coverage(rows, [group])["exact"]
    crossed = ["X1=CH", "X2=N", "C[*:1]"]
    outcome = coverage(rows, [{**group, "combinations": [observed["B"], crossed]}])
    assert outcome["verified_ids"] == ["A", "B"]
    assert outcome["missing_ids"] == ["A"]
    assert len(outcome["extras"]) == 1 and outcome["extras"][0]["fragments"] == crossed
    with pytest.raises(ValueError, match="X2"):
        rebuild(group["core"], ["X1=CH", "C[*:1]"], x_sites=2)


def test_ring_atom_alignment_uses_attachment_positions_without_fixing_the_substituents():
    rows = import_csv(b"""id,SMILES
A01,CCOc1cc(F)c2cc(C)ccc2c1
A02,CCOc1cc(Br)c2cc(CC)ccc2c1
A03,CCOc1cc(Cl)c2cc(OCCC3CC3)ccc2c1
A04,CCOc1cc(OC)c2cc(CCO)ccc2c1
A05,CCOc1cc(C#N)c2cc(C(C)C)ccc2c1
A06,CCOc1cc(O)c2cc(-c3ccc(C)cc3)ccc2c1
A07,CCOc1cc2ccc(OCCC3CC3)cc2c(Cl)n1
A08,CCOc1cc2ccc(CCO)cc2c(OC)n1
A09,CCOc1cc2ccc(C(C)C)cc2c(C#N)n1
A10,CCOc1cc2ccc(-c3ccc(C)cc3)cc2c(O)n1
A11,CCOc1cc2ccc(OC)cc2c(CC)n1
A12,CCOc1cc2ccc(CNC)cc2c(OCC)n1
N1,O=C(O)C1CCCCC1
N2,CCOc1nnc(C)s1
""")
    expected = {row["id"]: "X1=CH" if i < 6 else "X1=N" for i, row in enumerate(rows[:12])}
    for inputs in (rows, rows[::-1]):
        groups = [g for candidate in chemistry.propose(inputs) for g in candidate["groups"]]
        group, = [g for g in groups if chemistry.atom_variable_count(g)]
        assert {number: parts[0] for number, parts in group["assignments"].items()} == expected
        assert len(chemistry.labels(molecule(group["core"]))) == 2
        assert coverage(inputs, groups)["exact"]


def test_ring_atom_alignment_uses_the_whole_attached_saturated_ring():
    from scripts.stage1_atom_benchmark import panel

    data = panel("CN1CCC(c2[cH:1]c([*:3])c(F)[cH:2]c2[*:4])CC1", "staggered",
                 ("O=C(O)C1CCCCC1", "CCOc1nnc(C)s1"))
    rows = import_csv(data)
    groups = [g for candidate in chemistry.propose(rows) for g in candidate["groups"]]
    group, = [g for g in groups if chemistry.atom_variable_count(g) == 2]
    expected = {row["id"] for row in rows if row["id"].startswith("A")}
    assert set(group["assignments"]) == expected
    pairs = {tuple(parts[:2]) for parts in group["assignments"].values()}
    assert len(pairs) == 3
    assert {("X1=CH", "X2=CH"), ("X1=N", "X2=N")} <= pairs
    assert coverage(rows, groups)["exact"]


def seeded_series(core, combinations, singles=()):
    structures = [rebuild(core, parts) for parts in combinations] + list(singles)
    csv = "id,SMILES\n" + "".join(f"{chr(65 + index)},{smiles}\n" for index, smiles in enumerate(structures))
    rows = import_csv(csv.encode())
    assignments = {row["id"]: parts for row, parts in zip(rows, combinations)}
    group = {"name": "合成骨架", "core": core, "assignments": assignments}
    candidate = {"id": "seed", "core": core, "input_ids": list(assignments), "method": "common_substructure",
                 "groups": [group], "pending": [], "alternatives": [], "search_limited": False}
    return rows, [candidate, *chemistry.fixed_candidates(rows[len(combinations):])]


@pytest.mark.parametrize("seed_size,extra,should_merge", [
    (3, "c1nc2cc(NCC)ccc2s1", True),
    (3, "CNC(=O)C1CCCCC1", False),
    (2, "c1nc2cc(NCC)ccc2s1", False),
], ids=["hydrogen", "unrelated", "below_three_seed_members"])
def test_optional_sites_stage(seed_size, extra, should_merge):
    core = "[*:1]c1nc2cc(NCC[*:2])ccc2s1"
    combinations = [[f"{halogen}[*:1]", f"{ring}[*:2]"] for halogen, ring in (
        ("F", "C1CC1"), ("Cl", "C1CCC1"), ("Br", "C1CCCC1"),
    )]
    rows, baseline = seeded_series(core, combinations[:seed_size], (extra,))
    candidates = chemistry.optional_site_candidates(rows, baseline)
    chemistry.validate_candidates(rows, candidates)
    if should_merge:
        merged, = candidates
        assert merged["method"] == "shared_optional_sites"
        assert "[H]" in "".join(merged["groups"][0]["assignments"]["D"])
    else:
        assert candidates == baseline


@pytest.mark.parametrize("seed_size,same_context,expected", [
    (4, True, [{"A", "B", "C", "E"}, {"D"}]),
    (4, False, [{"A", "B", "C", "D"}, {"E"}]),
    (3, True, [{"A", "B", "C"}, {"D"}]),
], ids=["recovers_separate_member", "unrelated", "below_four_seed_members"])
def test_weak_ring_refinement_stage(seed_size, same_context, expected):
    core = "[*:1]c1ccc([*:2])cc1"
    combinations = [["F[*:1]", "CCCCNC(=O)CC[*:2]"], ["Cl[*:1]", "CCCNC(=O)CC[*:2]"],
                    ["Br[*:1]", "CNCCNC(=O)CC[*:2]"], ["Cl[*:1]", "CO[*:2]"]]
    extra = rebuild(core, ["I[*:1]", "CCNC(=O)CC[*:2]"]) if same_context else "CNC(=O)C1CCCCC1"
    rows, baseline = seeded_series(core, combinations[:seed_size], (extra,))
    candidates = chemistry.refine_weak_ring_groups(rows, baseline)
    chemistry.validate_candidates(rows, candidates)
    assert [set(candidate["input_ids"]) for candidate in candidates] == expected


@pytest.mark.parametrize("seed_size,same_context,should_merge", [
    (3, True, True), (3, False, False), (2, True, False),
], ids=["variable_previously_fixed_arm", "unrelated", "below_three_seed_members"])
def test_variable_branch_stage(seed_size, same_context, should_merge):
    core = "CCCOc1ccc2sc([*:1])nc2c1"
    combinations = [[part] for part in ("C[*:1]", "CC[*:1]", "CCC[*:1]")]
    extra = rebuild("CC(C)COc1ccc2sc([*:1])nc2c1", ["CCCC[*:1]"]) if same_context else "CNC(=O)C1CCCCC1"
    rows, baseline = seeded_series(core, combinations[:seed_size], (extra,))
    candidates = chemistry.add_variable_branch(rows, baseline)
    chemistry.validate_candidates(rows, candidates)
    if should_merge:
        merged, = candidates
        assert merged["method"] == "shared_variable_branch"
        assert len(chemistry.labels(molecule(merged["groups"][0]["core"]))) == 2
    else:
        assert candidates == baseline


@pytest.mark.parametrize("core,first_arm,should_split", [
    ("[*:1]c1ccc([*:2])cc1", "CCCC[*:2]", True),
    ("[*:1]c1ncc([*:2])cc1", "CCCC[*:2]", False),
    ("[*:1]c1ccc([*:2])cc1", "CCC[*:2]", False),
], ids=["weak_carbon_ring", "heteroatom_context", "exactly_twice_core_weight"])
def test_distinct_aryl_stage(core, first_arm, should_split):
    rows, baseline = seeded_series(core, [["CCC[*:1]", first_arm], ["CCCC[*:1]", "CCCC[*:2]"]])
    candidates = chemistry.keep_distinct_aryl_structures(rows, baseline)
    chemistry.validate_candidates(rows, candidates)
    if should_split:
        assert [candidate["input_ids"] for candidate in candidates] == [["A"], ["B"]]
        assert all(candidate["method"] == "fixed_structure" for candidate in candidates)
    else:
        assert candidates == baseline


def test_aryl_context_preserves_mixed_stereo_series():
    combinations = [("F", "CC"), ("Cl", "C"), ("OC", "O"), ("Br", "N")]
    rows = [
        {"id": str(index), "problems": [], "key": rebuild(
            f"C{tag}(F)(COc1c([*:1])cccc1)C[*:2]", [f"[*:1]{first}", f"[*:2]{second}"]
        )}
        for index, (tag, (first, second)) in enumerate(product(("[C@]", "[C@@]", "C"), combinations))
    ]
    candidate, = chemistry.propose(rows)
    group, = candidate["groups"]
    assert chemistry.labels(molecule(group["core"]))
    assert coverage(rows, [group])["exact"]


def test_bridge_keeps_both_endpoints_when_other_substituents_also_change():
    combinations = [("F", "CC"), ("Cl", "C"), ("OC", "O")]
    rows = [
        {"id": str(index), "problems": [], "key": rebuild(
            "Cc1cc([*:1])c([*:3])c([*:4])c1[*:2]",
            [f"[*:1]{first}", f"[*:2]{second}", f"[*:3]{bridge}[*:4]"]
        )}
        for index, ((first, second), bridge) in enumerate(product(combinations, ("OCCO", "OCS", "NC(=O)CC")))
    ]
    candidate, = chemistry.propose(rows)
    group, = candidate["groups"]
    bridge_ends = {
        tuple(sorted(chemistry.labels(molecule(part))))
        for combo in group["assignments"].values() for part in combo
        if len(chemistry.labels(molecule(part))) == 2
    }
    assert len(bridge_ends) == 1
    assert all(any(tuple(sorted(chemistry.labels(molecule(part)))) in bridge_ends for part in combo)
               for combo in group["assignments"].values())
    assert coverage(rows, [group])["exact"]


def test_aligned_ether_and_thioether_keep_one_element_variable():
    combinations = [("F", "CC"), ("Cl", "C"), ("OC", "O"), ("Br", "OC")]
    rows = [
        {"id": str(index), "problems": [], "key": rebuild(
            f"CC{atom}c1cc([*:1])c([*:2])cc1", [f"[*:1]{first}", f"[*:2]{second}"]
        )}
        for index, (atom, (first, second)) in enumerate(product(("O", "S"), combinations))
    ]
    candidate, = chemistry.propose(rows)
    group, = candidate["groups"]
    assert group["atom_choices"] == {"X1": ["O", "S"]}
    assert coverage(rows, [group])["exact"]


def test_validate_candidates_rejects_wrong_multiplicity_and_cross_group_extra():
    rows = import_csv(b"id,SMILES\n1,c1ccccc1\n2,c1ccncc1\n3,broken\n")
    first, second = chemistry.fixed_candidates(rows[:2])
    chemistry.validate_candidates(rows, [first, second])
    with pytest.raises(ValueError, match="只能分配一次"):
        chemistry.validate_candidates(rows, [first, first, second])
    with pytest.raises(ValueError, match="只能分配一次"):
        chemistry.validate_candidates(rows, [first])
    rows, candidates = seeded_series("[*:1]c1ccccc1", [["F[*:1]"]], ("Clc1ccccc1",))
    candidates[0]["groups"][0]["combinations"] = [["F[*:1]"], ["Cl[*:1]"]]
    assert coverage(rows, [item["groups"][0] for item in candidates])["exact"]
    with pytest.raises(ValueError, match="分组的已列组合"):
        chemistry.validate_candidates(rows, candidates)


def test_propose_falls_back_when_refinement_loses_a_valid_record(monkeypatch):
    rows = import_csv(b"id,SMILES\n1,c1ccccc1\n2,c1ccncc1\n3,NC(C)c1ncccc1\n")
    baseline = chemistry.propose(rows, passes=())
    monkeypatch.setattr(chemistry, "optional_site_candidates", lambda _, candidates: candidates[1:])
    stages = []
    output = chemistry.propose(rows, passes=("optional_site_candidates",), trace=lambda stage, _: stages.append(stage))
    assert stages == ["baseline", "optional_site_candidates", "fallback:baseline"]
    assert output[0].pop("validation_fallback") == "baseline"
    assert baseline == output
    chemistry.validate_candidates(rows, output)
    assert coverage(rows, [group for item in output for group in item["groups"]])["pending"][0]["id"] == "3"


def test_propose_keeps_valid_records_when_the_baseline_cannot_find_a_core(monkeypatch):
    rows = import_csv(b"id,SMILES\n1,CCO\n2,CCCO\n")
    monkeypatch.setattr(chemistry, "scaffold", lambda _: (None, True))
    output = chemistry.propose(rows, passes=())
    assert output[0]["validation_fallback"] == "fixed_structures"
    assert [item["input_ids"] for item in output] == [["1"], ["2"]]
    chemistry.validate_candidates(rows, output)


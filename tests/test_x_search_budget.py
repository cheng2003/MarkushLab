"""Large X searches must match independent full-molecule enumeration, including ambiguity."""
from collections import defaultdict
from copy import deepcopy
from itertools import product

import pytest
from rdkit import Chem

from markush import stage1_candidates as candidates, stage1_mutations
from markush.chemistry import import_csv, normalize_markush_smiles, rebuild
from markush.stage1_drawing import catalog


AROMATIC = "O=C(N[*:11])c1[cH:1][cH:2][cH:3][cH:4][cH:5]1"
CHAIN = "".join(f"[CH2:{n}]C" for n in range(1,6))


def group(core, domain, count=5):
    return dict(core=normalize_markush_smiles(core),x_sites=count,
                atom_choices={f"X{i}":list(domain) for i in range(1,count+1)})


def rows(*targets):
    records = import_csv(("id,SMILES\n"+"".join(f"T{i},{s}\n" for i,s in enumerate(targets))).encode())
    assert all(not r["problems"] for r in records)
    return records


def full_domain(domain, build):
    """Use no application rebuild, decomposition or identity helper for the expected assignments."""
    oracle = defaultdict(set)
    for values in product(domain,repeat=5):
        mol = Chem.MolFromSmiles(build(values))
        assert mol is not None
        oracle[Chem.MolToSmiles(mol,isomericSmiles=True)].add(values)
    return oracle


def compare(formula, records, oracle):
    auto, pending = candidates.solve_rows(formula, records)
    for row in records:
        key = row["id"]
        expected = oracle[row["key"]]
        assert (key in auto) == (len(expected)==1)
        options = [auto[key]] if key in auto else pending[key]["options"]
        assert len(options) == len(expected)
        observed = set()
        for parts in options:
            values = dict(term.split("=",1) for term in parts if term.startswith("X"))
            observed.add(tuple(values[f"X{i}"] for i in range(1,6)))
            assert rebuild(formula["core"],parts,x_sites=5,atom_choices=formula["atom_choices"]) == row["key"]
        assert observed == expected
    return auto, pending


def test_all_aromatic_directions_and_all_32_assignments_match_full_enumeration():
    domain = ("CH","N")
    formula = group(AROMATIC, domain)
    oracle = full_domain(domain,lambda v:"CNC(=O)c1"+"".join("c" if x=="CH" else "n" for x in v)+"1")
    assert len(oracle)==20 and sum(map(len,oracle.values()))==32
    records = rows(*oracle)
    before = deepcopy((formula,records))
    auto, pending = compare(formula,records,oracle)
    assert len(auto)==8 and len(pending)==12
    assert all(item["code"]=="ambiguous_assignment" for item in pending.values())
    assert (formula,records)==before
    assert compare(formula,records[::-1],oracle)==(auto,pending)
    # The legacy implicit CH/N choice table has the very same chemical domain.
    assert candidates.solve_rows(dict(core=formula["core"],x_sites=5),records)==(auto,pending)


def test_element_projection_preserves_an_entire_1024_member_domain_and_shares_equal_rows(monkeypatch):
    domain = ("C","N","O","S")
    formula = group("F"+CHAIN+"[*:11]",domain)
    oracle = full_domain(domain,lambda v:"F"+"".join(s+"C" for s in v)+"Cl")
    assert len(oracle)==1024
    calls = []
    original = candidates.split_concrete
    def watch(group, subset, concrete, variables, vacancies):
        calls.append(len(subset))
        return original(group,subset,concrete,variables,vacancies)
    monkeypatch.setattr(candidates,"split_concrete",watch)
    # Keep each import under the production row ceiling.
    targets = list(oracle)
    for batch in (targets[:512]+targets[:2],targets[512:]):
        auto, pending = compare(formula,rows(*batch),oracle)
        assert not pending and len(auto)==len(batch)
    assert len(calls)==1024 and calls.count(2)==2


def test_over_budget_neighbour_does_not_disable_rows_with_one_or_multiple_provable_choices():
    formula = group(AROMATIC, ("C","CH","N"))
    records = rows("CNC(=O)c1ccccc1","CNC(=O)c1nnnnn1","CNC(=O)c1ncncn1","FC(F)(F)F")
    auto, pending = candidates.solve_rows(formula,records)
    assert set(auto)=={"T1"}
    assert pending["T0"]["code"]=="search_limited" and not pending["T0"]["options"]
    assert pending["T2"]["code"]=="ambiguous_assignment" and len(pending["T2"]["options"])==4
    assert pending["T3"]["code"]=="template_mismatch"
    trial = catalog(dict(formula=formula, records=records, protected=[], history={}))
    assert trial["auto_ids"]==["T1"]
    assert {k for f in trial["families"] for k in f["ids"]}=={"T2"}
    assert {p["id"]:p["code"] for p in trial["pending"]}=={"T0":"search_limited","T3":"template_mismatch"}


def test_truncated_mapping_cannot_masquerade_as_a_unique_x_assignment(monkeypatch):
    formula = group(AROMATIC,("CH","N"))
    records = rows("CNC(=O)c1cccnc1")
    assert len(candidates.solve_rows(formula,records)[1]["T0"]["options"])==2
    monkeypatch.setattr(candidates,"MAX_X_ALIGNMENTS",1)
    auto, pending = candidates.solve_rows(formula,records)
    assert not auto and pending["T0"]["code"]=="search_limited" and not pending["T0"]["options"]


def test_vacancy_mask_budget_is_local_to_the_projected_assignments(monkeypatch):
    formula = group("Fc1c(Br)[c:1]([*:7])[n:2]([*:8])c1[CH2:3]C[CH2:4]C[CH2:5]C[CH2:6]CCl",("C","N"),6)
    formula["atom_choices"]["X2"]=["N"]
    records = rows("Fc1c(Br)nn(C)c1CCCCCCCCCl","Fc1c(Br)n(C)nc1CCCCCCCCCl","Fc1c(Br)c(I)n(C)c1CCCCCCCCCl")
    auto, pending = candidates.solve_rows(formula,records)
    assert not pending and "[*:7]" in auto["T0"] and "[*:8]" in auto["T1"]
    assert "X1=C" in auto["T2"] and "I[*:7]" in auto["T2"]
    monkeypatch.setattr(candidates,"MAX_CONCRETE_TRIALS",2)
    auto, pending = candidates.solve_rows(formula,records)
    assert set(auto)=={"T2"} and set(pending)=={"T0","T1"}
    assert all(p["code"]=="search_limited" and "缺位" in p["reason"] for p in pending.values())


def test_stereo_isotopes_and_hydrogen_rules_are_not_relaxed_by_projection():
    prefix = "[13CH3][C@H](Cl)/C=C/"
    formula = group(prefix+CHAIN+"[*:11]", ("C","CH","N"))
    target = prefix+"CCCCCCCCCCBr"
    records = rows(target, target.replace("@","@@"), target.replace("=C/","=C\\"),
                   target.replace("[13CH3]","C"), prefix+"[13CH2]CCCCCCCCCBr")
    auto, pending = candidates.solve_rows(formula,records)
    assert set(auto)=={"T0"} and all(not p["options"] for p in pending.values())
    assert all(f"X{i}=C" in auto["T0"] for i in range(1,6))
    assert rebuild(formula["core"],auto["T0"],x_sites=5,atom_choices=formula["atom_choices"])==records[0]["key"]


def test_linked_ports_restored_without_mutating_stereo_or_isotope_labels():
    formula = group("F"+CHAIN+"[*:17][*:19]",("C","N"))
    records = rows("FCCCCCCCCCCCO")
    auto, pending = candidates.solve_rows(formula,records)
    assert not pending
    assert "R19=O[*:6]" in auto["T0"] and "R17=C([*:6])[*:17]" in auto["T0"]
    parts = ["X1=N","R17=[*:7][C@](Cl)([2H])[*:9]","F[*:7]"]
    out = stage1_mutations.remap_ports(parts,{7:9,9:7})
    assert out[0]==parts[0] and out[2]==parts[2]
    restored = stage1_mutations.remap_ports(out,{7:9,9:7})
    assert stage1_mutations.combo_key(restored)==stage1_mutations.combo_key(parts)


@pytest.mark.parametrize("isotope", ["2", "3"])
def test_labeled_h_is_not_ordinary_ch_at_the_exact_option_limit(isotope):
    core = "O=C(N[*:29])c1[c:1]([*:17])[cH:2]c(-c2[cH:3][cH:4][cH:5]nc2)nc1"
    formula = group(core, ("C", "CH", "N"))
    records = rows(f"CNC(=O)c1c([{isotope}H])cc(-c2cccnc2)nc1", "CNC(=O)c1ccc(-c2cccnc2)nc1")
    auto, pending = candidates.solve_rows(formula, records)
    assert not auto and pending["T1"]["code"] == "search_limited" and not pending["T1"]["options"]
    assert pending["T0"]["code"] == "ambiguous_assignment" and len(pending["T0"]["options"]) == 16
    for parts in pending["T0"]["options"]:
        assert "X1=C" in parts and f"[{isotope}H][*:17]" in parts
        assert rebuild(formula["core"], parts, x_sites=5, atom_choices=formula["atom_choices"]) == records[0]["key"]


def test_12_sites_with_244_million_nominal_assignments_need_one_concrete_search(monkeypatch):
    chain = "".join(f"[CH2:{n}]C" for n in range(1, 13))
    formula = group("F"+chain+"[*:71]", ("C", "CH", "N", "O", "S"), count=12)
    wanted = ("C", "N", "O", "S") * 3
    records = rows("F"+"".join(v+"C" for v in wanted)+"Br")
    original = candidates.split_concrete
    calls = []
    def watch(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(candidates, "split_concrete", watch)
    auto, pending = candidates.solve_rows(formula, records)
    assert not pending and len(calls) == 1
    assert all(f"X{i}={v}" in auto["T0"] for i,v in enumerate(wanted, 1))
    assert rebuild(formula["core"], auto["T0"], x_sites=12, atom_choices=formula["atom_choices"]) == records[0]["key"]


@pytest.mark.parametrize("error", [RuntimeError, ValueError])
def test_unexpected_alignment_error_is_neither_a_mismatch_nor_a_partial_solution(monkeypatch, error):
    formula = group(AROMATIC, ("CH", "N"))
    records = rows("CNC(=O)c1ccccc1", "CNC(=O)c1nnnnn1")
    original = candidates._x_options
    def problem(target, *args):
        if Chem.MolToSmiles(target) == records[0]["key"]:
            raise error("test failure")
        return original(target, *args)
    monkeypatch.setattr(candidates, "_x_options", problem)
    auto, pending = candidates.solve_rows(formula, records)
    assert set(auto) == {"T1"} and pending["T0"]["code"] == "calculation_failed"
    assert not pending["T0"]["options"] and "test failure" not in pending["T0"]["reason"]

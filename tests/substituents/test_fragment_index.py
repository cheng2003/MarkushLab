"""Synthetic ownership oracles for the variable-region read model."""
from copy import deepcopy

import pytest
from rdkit import Chem

from markush.chemistry import import_csv, molecule, rebuild
from markush.fragment_index import fragment_index, saved_index, select
from markush.stage1_drawing import catalog
from tests.support.review_examples import series
from tests.support.fragment_networks import MIXED, dataset


def inspect(data):
    trial = catalog(data)
    original = deepcopy(trial)
    index = fragment_index(data, trial)
    assert original == trial
    return index


def group(index, site):
    found, = select(index, site=site)["groups"]
    return found


def by_source(index):
    return {(tuple(g["sites"]), s["id"]): f["id"] for g in index["groups"] for f in g["fragments"]
            for s in f["sources"]}


def test_first_sixteen_are_independent_of_the_other_site():
    from scripts.replays.fragment_index import replay
    result, _ = replay(16)
    reversed_ids, _ = replay(16, shuffle=True)
    assert result == reversed_ids and len(set(result.values())) == 15
    assert result["001"] == result["016"] != result["002"]


@pytest.mark.parametrize("core,values,count", [
    ("F[*:3]Cl", ["FCCl", "F[13CH2]Cl", "FNCl", "F[NH2+]Cl", "FCCOCl", "FOCCCl",
                  "FC/C=C/COCl", "FC/C=C\\COCl", "F[C@H](N)CCl", "F[C@@H](N)CCl"], 10),
    ("F[*:7][*:4]Cl", ["FCOCl", "FOCCl"], 2),
    ("F[*:8]([*:23])[*:25]", ["FC(O)N", "FC(N)O", "FC(N)S"], 2),
    ("FC1=C(Cl)[*:11]=[*:9][*:10]=[*:12]1", ["Fc1c(Cl)cccc1", "Fc1c(Cl)nccc1"], 2),
    (*series("adjacent"), 5),
    (*series("remote"), 8),
    (*series("complex"), 3),
    (*series("same"), 6),
])
def test_structure_orientation_and_specified_stereo_survive_reencoding(core, values, count):
    index = inspect(dataset(core, values))
    assert index["summary"]["fragments"] == count
    assert index["summary"]["molecules"] == len(values)
    again = dataset(core, [Chem.MolToSmiles(molecule(s), canonical=False,
                                             rootedAtAtom=molecule(s).GetNumAtoms()-1) for s in values])
    again["records"].reverse()
    assert by_source(index) == by_source(inspect(again))


def test_aliases_and_chain_order_are_separate_from_internal_slot_ids():
    g, = inspect(dataset("F[L][Y][Q]", ["FCOCC"]))["groups"]
    assert g["labels"] == ["L", "Y", "Q"] and g["sites"] == ["R1", "R2", "R3"]
    first, = inspect(dataset(*series("complex")))["groups"]
    assert first["sites"] == ["R17", "R4", "R33"]
    assert sum(f["count"] for f in first["fragments"]) == 4


def test_one_region_with_three_scaffold_anchors():
    core = "Clc1nc([*:4][*:5])ccc1[*:27](c2ccncc2)c3ccoc3"
    index = inspect(dataset(core, ["Clc1nc(CO)ccc1N(c2ccncc2)c3ccoc3"]))
    item, = group(index, "R27")["fragments"]
    source, = item["sources"]
    assert len(item["ends"]) == len({p["anchor"] for p in source["ports"]}) == 3
    assert len(set(source["bond_map"])) == 3 and index["summary"]["occurrences"] == 2


@pytest.mark.parametrize("n", [6, 7])
def test_local_permutations_and_mixed_boundaries_share_one_product(n):
    pairs = "".join(f"C([*:{2*i+3}])([*:{2*i+4}])" for i in range(n))
    core = "N" + pairs + "C[O:1]C[C0-C2]c1cc([*:17][*:24])cc([*:29]Cl)c1F"
    smi = "N" + "C(F)(Cl)" * n + "COCCc1cc(CCO)cc(OCl)c1F"
    data = dataset(core, [smi], x_sites=1, atom_choices={"X1": ["O", "S"]})
    trial = catalog(data)
    assert not trial["pending"] and not trial["auto"]
    family, = trial["families"]
    assert len(family["options"]) == 2
    for option in family["options"]:
        parts = option["assignments"]["001"]
        assert rebuild(trial["core"], parts, x_sites=1, atom_choices=trial["atom_choices"]) == data["records"][0]["key"]
    index = fragment_index(data, trial)
    assert index["summary"]["states"] == {"verified": 2*n+3, "split_pending": 1}
    assert index["summary"]["molecules"] == 1
    assert group(index, "R1")["constraints"]["lengths"] == {"R1": [0, 2]}
    assert group(index, "X1")["fragments"][0]["element"] == "O"
    assert group(index, "R29")["fragments"][0]["structure"] == "O([*:1])[*:2]"
    assert group(index, "R17")["fragments"][0]["structure"] == "OCC[*:1]"


def test_short_values_are_not_interchangeable():
    h = inspect(dataset("FC([*:4])C#N", ["FCC#N"]))
    assert group(h, "R4")["fragments"][0]["kind"] == "hydrogen"
    bond = inspect(dataset(MIXED, ["Nc1cc(CCO)ccc1Cl"]))
    direct = group(bond, "R1")["fragments"][0]
    assert direct["kind"] == "direct" and direct["order"] == "SINGLE"
    assert direct["sources"][0]["bond_map"] == [0]
    rows = import_csv(b"id,SMILES\nA,c1ccncc1\n")
    formula = dict(core="c1cc[c:1]([*:1])cc1", x_sites=1, atom_choices={"X1": ["C", "N"]},
                   assignments={"A": ["X1=N", "[*:1]"]})
    absent = group(saved_index(formula, rows), "R1")["fragments"][0]
    assert absent["kind"] == "not_applicable" and absent["condition"] == "X1 为芳香氮"
    bad = inspect(dataset("FC([*:4])C#N", ["CCC"]))
    assert not group(bad, "R4")["fragments"]
    assert group(bad, "R4")["unresolved"][0]["state"] == "review"


def test_complete_outer_network_survives_incomplete_cut_enumeration(monkeypatch):
    data = dataset("N[*:1][*:2]", ["NCOC"])
    full = inspect(data)
    monkeypatch.setattr("markush.stage1_candidates.MAX_ROW_CHOICES", 1)
    trial = catalog(data)
    assert trial["pending"][0]["code"] == "search_limited"
    incomplete = fragment_index(data, trial)
    item, = group(incomplete, "R1")["fragments"]
    assert item["id"] == group(full, "R1")["fragments"][0]["id"]
    assert item["states"] == {"split_pending": 1}
    assert item["sources"][0]["choices"] == 0 and item["sources"][0]["reason"] == "search_limited"
    monkeypatch.setattr("markush.standalone_sites.MAX_SCAFFOLD_PLACEMENTS", 1)
    assert not group(fragment_index(data, trial), "R1")["fragments"]


def test_incomplete_alignment_or_bad_source_never_certifies_the_whole_row(monkeypatch):
    data = dataset("NC1CC[*:9]CC1", ["NC1CCOCC1"])
    trial = catalog(data)
    source = group(fragment_index(data, trial), "R9")["fragments"][0]["sources"][0]
    assert source["orientation"] == "equivalent"
    monkeypatch.setattr("markush.fragment_projection.MAX_ALIGNMENTS", 1)
    limited = group(fragment_index(data, trial), "R9")
    assert not limited["fragments"] and limited["unresolved"][0]["state"] == "boundary_pending"
    data["records"][0]["raw"] = "CC"
    bad = group(fragment_index(data, trial), "R9")
    assert not bad["fragments"] and bad["unresolved"][0]["reason"] == "source_mismatch"


def test_variable_landing_and_invalid_ids_have_explicit_evidence():
    from tests.support.variable_attachment import LEFT, RIGHT, formula, records, ring_rule
    base = formula(LEFT[0].format("[*:8]" + RIGHT[0]))
    data = dict(formula=dict(base, positions=ring_rule(base)), records=records()[:4], history={}, protected=[])
    ix = inspect(data)
    assert ix["summary"]["inputs"] == ix["summary"]["fragments"] == 4
    assert len({f["landing"] for g in ix["groups"] for f in g["fragments"]}) == 2
    data = dataset("F[*:7][*:4]Cl", ["FCOCl", "FCOCl"])
    data["records"][1].update(id="001", problems=["duplicate_id"])
    data["records"][0]["problems"] = ["duplicate_id"]
    ix = inspect(data)
    assert [r["line"] for r in ix["invalid"]] == [2, 3] and not ix["summary"]["occurrences"]


def test_saved_sub_definition_changes_only_its_own_region():
    from markush.contracts import Revision
    from markush.fragment_split import preview_fragment_split
    core = "[*:5]c1ccc([*:1][*:2])cc1"
    parts = ["R1=N([*:1])S(=O)(C)[*:3]", "R2=C[*:3]", "[*:5]Oc1ccccc1"]
    rows = import_csv(f"id,SMILES\nSUB,{rebuild(core, parts)}\n".encode(), retain_unspecified=True)
    original = dict(name="G", core=core, assignments={"SUB": parts})
    rules = Revision(batch_id="b", stage=1, title="test", groups=[original]).model_dump()
    definition = preview_fragment_split(rules, parts[2], "[*:5]Oc1ccc([*:6])cc1",
                                        group_name="G", replacement_format="smiles")["definition"]
    before = saved_index(original, rows)
    after = saved_index(dict(original, sub_definitions=[definition]), rows)
    assert group(before, "R5")["id"] != group(after, "R5")["id"]
    assert group(before, "R1")["id"] == group(after, "R1")["id"]
    assert group(after, "R5")["fragments"][0]["states"] == {"verified": 1}


def test_mixed_saved_sub_definition_and_pinned_scaffold_keep_ownership():
    from markush.contracts import Revision
    from markush.fragment_split import preview_fragment_split
    pairs = "".join(f"C([*:{2*i+3}])([*:{2*i+4}])" for i in range(6))
    core = "N" + pairs + "C[O:1]C[C0-C2]c1cc([*:17][*:24])c([*:35])c([*:29]Cl)c1F"
    value = "N" + "C(F)(Cl)" * 6 + "COCCc1cc(CCO)c(Oc2ccccc2)c(OCl)c1F"
    data = dataset(core, [value], x_sites=1, atom_choices={"X1": ["O", "S"]})
    formula = data["formula"]
    mol = molecule(formula["core"])
    root = next(a for a in mol.GetAtoms() if a.GetAtomicNum() == 9 and a.GetNeighbors()[0].GetIsAromatic())
    data["pins"] = [dict(core=formula["core"], atoms=[root.GetIdx()])]
    first = catalog(data)
    family, = first["families"]
    assert len(family["options"]) == 2 and not first["pending"]
    parts = family["options"][0]["assignments"]["001"]
    parent, = [p for p in parts if ":35]" in p]
    group_data = dict(formula, name="G", assignments={"001": parts})
    rules = Revision(batch_id="b", stage=1, title="test", groups=[group_data]).model_dump()
    child = preview_fragment_split(rules, parent, "[*:35]Oc1ccc([*:36])cc1",
                                   group_name="G", replacement_format="smiles")["definition"]
    saved = dict(group_data, sub_definitions=[child], pins=data["pins"])
    result = saved_index(saved, data["records"])
    assert result["pins"] == data["pins"] and result["summary"]["states"] == {"verified": 17}
    assert group(result, "R35")["constraints"]["sub_definitions"]
    assert not group(result, "R17")["constraints"]
    assert by_source(result)[("R17", "R24"), "001"] == by_source(fragment_index(data, first))[("R17", "R24"), "001"]


def test_only_positions_proved_by_all_alignments_are_reported():
    data = dataset("FC([*:1])([*:2])C#N", ["FC(C)(C)C#N"])
    index = inspect(data)
    assert index["summary"]["occurrences"] == 0
    assert index["summary"]["states"] == {"boundary_pending": 2}
    assert all(g["unresolved"][0]["reason"] == "multiple_landings" for g in index["groups"])


@pytest.mark.parametrize("example", ["12", "complex", "remote"])
def test_local_join_matches_the_full_per_candidate_projection(monkeypatch, example):
    data = dataset(*series(example))
    trial = catalog(data)
    compact = fragment_index(data, trial)
    monkeypatch.setattr("markush.fragment_index._common_chain", lambda *_: None)
    assert compact == fragment_index(data, trial)


def test_changed_tail_or_bad_rebuild_cannot_reuse_the_first_projection():
    data = dataset(*series("12"))
    trial = catalog(data)
    family = next(f for f in trial["families"] if "001" in f["ids"])
    second = family["options"][1]["assignments"]["001"]
    second[second.index("Cl[*:3]")] = "Br[*:3]"
    index = fragment_index(data, trial)
    assert index["summary"]["molecules"] == 11
    for g in index["groups"]:
        assert g["unresolved"][0]["id"] == "001"
        assert g["unresolved"][0]["reason"] == "rebuild_mismatch"


def test_out_of_range_chain_is_evidence_only_not_a_split_to_confirm():
    data = dataset(MIXED, ["NCCCc1cc(CCO)ccc1Cl"])
    result = inspect(data)
    hit, = group(result, "R1")["fragments"][0]["sources"]
    assert hit["state"] == "review" and hit["reason"] == "chain_domain" and hit["choices"] == 0
    assert not result["summary"]["states"].get("verified")


def test_aromatic_atom_and_conditional_vacancy_survive_ring_reversal():
    saved = dict(core="c1cc[c:1]([*:1])cc1", x_sites=1, atom_choices={"X1": ["C", "N"]},
                 assignments={"A": ["X1=N", "[*:1]"]})
    indexes = [saved_index(saved, import_csv(f"id,SMILES\nA,{s}\n".encode()))
               for s in ("c1ccncc1", "n1ccccc1")]
    for index in indexes:
        item, = group(index, "X1")["fragments"]
        assert item["element"] == "N" and all(p["order"] == "AROMATIC" for p in item["ends"])
        assert item["sources"][0]["orientation"] == "equivalent"
    assert by_source(indexes[0]) == by_source(indexes[1])


def test_asymmetric_aromatic_atom_keeps_port_order_when_remote_side_chain_changes():
    # An open ring must be drawn in a Kekulé form, but that local rendering
    # must not depend on which remote substituent determined the first double bond.
    saved = dict(core="Fc1c[c:1]([*:1])cc([*:2])c1", x_sites=1,
                 atom_choices={"X1": ["C", "N"]},
                 assignments={i: ["X1=N", "[*:1]", "[*:2]" + t]
                              for i, t in (("A", "C"), ("B", "Cl"), ("C", "CC"))})
    rows = import_csv(b"id,SMILES\nA,Fc1cncc(C)c1\nB,Fc1cncc(Cl)c1\nC,CCc1cncc(F)c1\n")
    index = saved_index(saved, rows)
    item, = group(index, "X1")["fragments"]
    assert item["count"] == 3 and len(group(index, "R2")["fragments"]) == 3
    assert [end["order"] for end in item["ends"]] == ["AROMATIC", "AROMATIC"]
    for row, source in zip(rows, item["sources"], strict=True):
        assert "orientation" not in source
        mol = molecule(row["raw"])
        # Distinguish the directions using the fixed fluorine, not the raw indices.
        fluorine = next(a.GetIdx() for a in mol.GetAtoms() if a.GetAtomicNum() == 9)
        distances = [len(Chem.GetShortestPath(mol, p["anchor"], fluorine)) for p in source["ports"]]
        assert sorted(distances) == [3, 5]
        if row["id"] == "A":
            reference = distances
        assert distances == reference


def test_identical_heavy_atom_owners_cannot_hide_two_exchanging_hydrogen_anchors():
    from markush.assignment_trace import input_assignment_trace

    row, = import_csv(b"id,SMILES\nA,Fc1ccccc1\n")
    formula = dict(core="Fc1cc([*:1])cc([*:2])c1", name="test",
                   assignments={"A": ["[H][*:1]", "[H][*:2]"]})
    assignment, = input_assignment_trace(row, dict(groups=[formula]))["assignments"]
    assert len(assignment["terms"]) == 2
    for term in assignment["terms"]:
        assert term["alignment"] == "ambiguous" and term["mapping_count"] == 2
        assert {tuple(v["attachment_atoms"]) for v in term["mapping_examples"]} == {(3,), (5,)}


def test_single_bridge_projection_reuses_the_checked_product_and_stereo_evidence(monkeypatch):
    from markush import assignment_trace, site_equivalence
    from markush.stage1_candidates import solve_rows
    from tests.support.bridge_assignments_and_growth import example, SELF_CONTAINED

    formula, rows = example(SELF_CONTAINED)
    _, pending = solve_rows(formula, rows)
    options = pending["A"]["options"]
    expected = []
    for parts in options:
        proof = {}
        assert rebuild(formula["core"], parts, input_key=rows[0]["key"], evidence=proof) == rows[0]["key"]
        expected.append((site_equivalence._projection(rows[0], formula, parts), proof))
    assert {bool(proof.get("centers")) for _, proof in expected} == {True, False}
    original = assignment_trace.rebuild_molecule
    calls = []

    def count(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(assignment_trace, "rebuild_molecule", count)
    for parts, (terms, old_proof) in zip(options, expected, strict=True):
        proof = {}
        assert site_equivalence._projection(rows[0], formula, parts, proof) == terms
        assert proof == old_proof
    assert len(calls) == len(options)
    assert site_equivalence._projection(dict(rows[0], key="CO"), formula, options[0], {}) is None

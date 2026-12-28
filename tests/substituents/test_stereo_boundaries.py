"""Regression cases for boundary orientation, aromatic fusion and empty chains."""
from itertools import product

import pytest
from rdkit import Chem

from markush.chemistry import decompose, molecule, rebuild
from markush.substituents.drawing.catalog import catalog
from markush.substituents.fragments.index import saved_index
from tests.support.fragment_networks import dataset
from tests.support.review_examples import table
from tests.support.workspace_review import save_first
from tests.support import workspace_v2

lab = workspace_v2.lab


@pytest.mark.parametrize("chain", ["[C0-C2][*:3]", "[C0-C2]"])
def test_numbered_terminal_hydrogen_retains_its_port_in_anchor_parity(chain):
    inputs = ["N[C@]([H])(O)F", "N[C@](C)(O)F", "N[C@@](C)(O)F", "N[C@@]([H])(O)F"]
    params = Chem.SmilesParserParams()
    params.removeHs = False
    explicit = [Chem.MolFromSmiles(s, params) for s in inputs]
    assert [Chem.FindMolChiralCenters(m, useLegacyImplementation=False)[0][1]
            for m in explicit] == ["R", "R", "S", "S"]
    # Compare the same local neighbourhood by replacing H in place. An R/S
    # label alone would not suffice if the substituents changed CIP priorities.
    for h, c in [(0, 1), (3, 2)]:
        atom, = [a for a in explicit[h].GetAtoms() if a.GetAtomicNum() == 1]
        atom.SetAtomicNum(6)
        atom.SetNoImplicit(False)
        Chem.SanitizeMol(explicit[h])
        assert Chem.MolToSmiles(explicit[h]) == Chem.MolToSmiles(explicit[c])

    data = dataset(f"NC({chain})([*:2])F", inputs)
    trial = catalog(data)
    assigned = dict(trial["auto"])
    for family in trial["families"]:
        for option in family["options"]:
            for key, parts in option["assignments"].items():
                if "O[*:2]" in parts:
                    assert key not in assigned
                    assigned[key] = parts
    assert len(assigned) == 4 and all("O[*:2]" in parts for parts in assigned.values())
    index = saved_index(dict(data["formula"], assignments=assigned), data["records"])
    oxygen, = [g for g in index["groups"] if g["sites"] == ["R2"]]
    assert not oxygen["unresolved"]
    assert sorted(sorted(s["id"] for s in f["sources"]) for f in oxygen["fragments"]) == [
        ["001", "002"], ["003", "004"]]


def test_different_zero_length_choices_cannot_flip_anchor_orientation():
    core = "NC([C0-C2]C[C0-C2]Cl)([*:2])F"
    inputs = ["N[C@](CCCl)(O)F", "N[C@@](CCCl)(O)F", "N[C@](CCCl)(O)F"]
    assert [Chem.FindMolChiralCenters(molecule(smiles), useLegacyImplementation=False)[0][1]
            for smiles in inputs] == ["R", "S", "R"]
    data = dataset(core, inputs)
    options = catalog(data)["families"][0]["options"]
    assert len(options) == 2
    for choices in product(range(2), repeat=3):
        assignments = {row["id"]: options[c]["assignments"][row["id"]]
                       for row, c in zip(data["records"], choices, strict=True)}
        group = dict(data["formula"], assignments=assignments)
        index = saved_index(group, data["records"])
        oxygen, = [g for g in index["groups"] if g["sites"] == ["R2"]]
        assert not oxygen["unresolved"]
        assert sorted(sorted(s["id"] for s in f["sources"]) for f in oxygen["fragments"]) == [
            ["001", "003"], ["002"]]


@pytest.mark.parametrize(("core", "values"), [
    ("N[C0-C2]C([*:4])([*:5])C#N", ["NC1(CCO1)C#N", "N[C@]1(CCO1)C#N", "N[C@@]1(CCO1)C#N"]),
    ("N[C0-C2]C([*:6])C([*:7])C#N",
     ["NCC1C(C#N)CCO1", "N[C@H]1C(C#N)CCO1", "N[C@@H]1C(C#N)CCO1"]),
])
def test_chiral_ring_next_to_direct_repeat_retains_each_source(core, values):
    data = dataset(core, values)
    trial = catalog(data)
    assert not trial["pending"]
    assert "001" in trial["auto"]
    for row in data["records"][1:]:
        key = row["id"]
        cases = [(trial["auto"][key], trial.get("stereo_rings", {}))] if key in trial["auto"] else [
            (option["assignments"][key], option.get("ring_variants", {}))
            for family in trial["families"] for option in family["options"] if key in option["assignments"]]
        assert cases
        for parts, variants in cases:
            assert rebuild(data["formula"]["core"], parts, input_key=row["key"]) == row["key"]
            ring, = [term for term in parts if not term.startswith("R")]
            figure = variants.get(key, {}).get(ring, trial["rings"].get(ring))
            assert figure and "@" in figure["figure"]


def test_aromatic_annulation_is_not_a_generic_bond_order_wildcard():
    core = "Nc1c([*:6])c([*:7])ccc1Cl"
    inputs = ["Nc1c2c(ccc1Cl)cccc2", "Nc1c2c(ccc1Cl)cco2", "Nc1c2c(ccc1Cl)cc[nH]2",
              "Nc1c2c(ccc1Cl)CCO2", "Nc1c2c(ccc1Br)cccc2"]
    data = dataset(core, inputs)
    trial = catalog(data)
    assert list(trial["auto"]) == ["001", "002", "003", "004"]
    assert [r["id"] for r in trial["pending"]] == ["005"]
    for row in data["records"][:4]:
        term, = trial["auto"][row["id"]]
        assert rebuild(data["formula"]["core"], [term]) == row["key"]
        assert trial["rings"][term]["bond"] == "AROMATIC"
        assert trial["rings"][term]["slots"] == ["R6", "R7"]


@pytest.mark.parametrize("collect_choices", [False, True])
def test_fused_assignment_requires_unique_placement_and_direction(collect_choices):
    unique = dataset("Nc1c([*:6])c([*:7])ccc1Cl", ["Nc1c2c(ccc1Cl)cco2"])
    result = decompose(unique["records"], unique["formula"]["core"], collect_choices=collect_choices)
    assert not result["pending"]
    group, = result["groups"]
    assert rebuild(group["core"], group["assignments"]["001"]) == unique["records"][0]["key"]

    ambiguous = dataset("c1c([*:6])c([*:7])ccc1", ["c1ccc2ccccc2c1", "c1ccc2ccoc2c1"])
    result = decompose(ambiguous["records"], ambiguous["formula"]["core"], collect_choices=collect_choices)
    assert not result["groups"]
    assert [row["id"] for row in result["pending"]] == ["001", "002"]
    assert all(row.get("code") != "template_mismatch" for row in result["pending"])


def test_aromatic_edge_figure_does_not_flip_with_remote_substituent():
    data = dataset("c1([*:6])c([*:7])c([*:3])cc(Cl)c(Cl)1",
                   ["c12c(ccc(Cl)c(Cl)1)CCO2", "c12c(c(Br)cc(Cl)c(Cl)1)CCO2"])
    trial = catalog(data)
    assert len(trial["auto"]) == 2
    term, = trial["rings"]
    for key in trial["auto"]:
        assert trial.get("stereo_rings", {}).get(key, {}).get(term, trial["rings"][term]) == trial["rings"][term]


@pytest.mark.parametrize("prefix", ["CCN", "N", "Fc1cccc(Cl)c1"])
def test_zero_chain_plus_terminal_hydrogen_has_an_empty_but_proven_boundary(prefix):
    data = dataset(prefix + "[C0-C2][*:2]", [prefix])
    parts = ["R1=[*:1][*:3]", "R2=[H][*:3]"]
    assert rebuild(data["formula"]["core"], parts) == data["records"][0]["key"]
    group = dict(data["formula"], assignments={"001": parts})
    region, = saved_index(group, data["records"])["groups"]
    assert not region["unresolved"]
    fragment, = region["fragments"]
    assert fragment["kind"] == "hydrogen"
    assert not fragment["sources"][0]["atom_map"]
    auto = catalog(data)["auto"]["001"]
    assert any(t.startswith("R1=") and t.count("*") == 2 for t in auto)
    assert "R2=[H][*:3]" in auto
    assert "001" not in catalog(dataset(prefix + "[C1-C2][*:2]", [prefix]))["auto"]


def test_collapsed_direct_bond_and_hydrogen_share_the_same_real_attachment():
    from markush.substituents.review.assignment_trace import _trace_assignment

    data = dataset("CCN[C0-C2][*:2]", ["CCN"])
    group = dict(data["formula"], name="chain", assignments=catalog(data)["auto"])
    terms = _trace_assignment(data["records"][0], group)["terms"]
    assert {term["kind"] for term in terms} == {"repeat_zero", "hydrogen"}
    for term in terms:
        assert term["alignment"] == "unique"
        assert term["attachment_atoms"] == (2,)
        assert not term["atom_indices"] and not term["bond_indices"]


def test_zero_repeat_label_requires_an_optional_chain_with_the_right_degree():
    from markush.substituents.review.assignment_trace import _term_details

    def kind(core, part):
        group = dataset(core, ["CCN"])["formula"]
        return _term_details(group, [part])[0][0]["kind"]

    assert kind("CCN[*:1]", "[H][*:1]") == "hydrogen"
    assert kind("CCN[C0-C2]", "[H][*:1]") == "repeat_zero"
    assert kind("CCN[C1-C2]", "[H][*:1]") == "hydrogen"
    assert kind("CCN[C0-C2][*:2]", "R1=[H][*:1]") == "hydrogen"
    assert kind("CCN[*:1][*:2]", "R1=[*:1][*:3]") == "single_bond"


def test_saved_zero_chain_and_hydrogen_keep_their_exact_source(lab):
    client, root, _ = lab
    base = save_first(client, root, table(["CCN", "CCNC"]), "CCN[C0-C2][*:2]")
    for endpoint in ("variables", "manuscript"):
        data = client.get(base+"/workspace/"+endpoint).json()
        assert not data["fragment_pending"]
        hydrogen, = [item for item in data["fragment_sets"] if item["structure"] == "[H][*:1]"]
        plan, = hydrogen["plans"]
        assert [(s["site"], s["kind"]) for s in plan["segments"]] == [
            ("R1", "repeat_zero"), ("R2", "hydrogen")]
        source, = plan["sources"]
        assert (source["line"], source["id"]) == (2, "001")
        assert source["ports"] == [{"slot": "R1", "anchor": 2}]
        assert source["atoms"] == [[], []] and source["bonds"] == []


def test_hydrogen_without_consistent_anchor_proof_is_pending(lab, monkeypatch):
    from markush.substituents.review import fragments

    client, root, _ = lab
    base = save_first(client, root, table(["CCN", "CCNC"]), "CCN[C0-C2][*:2]")
    original = fragments.saved_index

    def corrupt_anchor(*args):
        result = original(*args)
        for group in result["groups"]:
            for fragment in group["fragments"]:
                if fragment["kind"] == "hydrogen":
                    fragment["sources"][0]["ports"][0]["anchor"] = 0
        return result

    monkeypatch.setattr(fragments, "saved_index", corrupt_anchor)
    data = client.get(base+"/workspace/variables").json()
    missing, = data["fragment_pending"]
    assert missing["sources"] == [{"line": 2, "id": "001", "reason": "mapping"}]
    item, = data["fragment_sets"]
    assert item["plans"][0]["sources"][0]["id"] == "002"


def test_invalid_shared_ring_proof_stays_local_to_its_row(monkeypatch):
    from markush.substituents.review import joint_values

    data = dataset("N[C0-C2]C([*:4])([*:5])C#N", ["NC1(CCO1)C#N", "N[C@]1(CCO1)C#N"])
    original = joint_values.verified_closures

    def fail_one(group, parts, key, row):
        if key == "002":
            raise ValueError("missing proof")
        return original(group, parts, key, row)

    monkeypatch.setattr(joint_values, "verified_closures", fail_one)
    trial = catalog(data)
    assert "001" in trial["auto"]
    assert "002" not in trial["auto"]
    options = [option for family in trial["families"] for option in family["options"]
               if "002" in option["assignments"]]
    assert options
    for option in options:
        term, = [t for t in option["assignments"]["002"] if not t.startswith("R")]
        assert option["ring_variants"]["002"][term] is None

def test_fused_catalog_collapses_only_proven_exchangeable_directions():
    ordinary = dataset("c1c([*:6])c([*:7])ccc1", ["c1ccc2ccoc2c1"])
    named = dataset("c1c([Ra])c([Rb])ccc1", ["c1ccc2ccoc2c1"])
    plain = catalog(ordinary)
    assert list(plain["auto"]) == ["001"]
    assert rebuild(ordinary["formula"]["core"], plain["auto"]["001"]) == ordinary["records"][0]["key"]
    marked = catalog(named)
    assert not marked["auto"]
    family, = marked["families"]
    assert family["ids"] == ["001"] and len(family["options"]) == 2

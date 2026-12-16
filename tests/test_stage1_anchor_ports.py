"""Synthetic X-bearing drawings with variables between two scaffold atoms."""
import pytest

from markush.chemistry import normalize_markush_smiles, rebuild
from markush.stage1_candidates import concrete_variants, solve_rows, split_concrete
from markush.stage1_drawing import catalog_version
from markush.stage1_mutations import remap_ports
from markush.term_semantics import ChemicalExclusion, ReconstructionUncertain


def formula(smiles):
    return {"core": normalize_markush_smiles(smiles), "x_sites": 1, "atom_choices": {"X1": ["O", "S"]}}


def rows(*inputs):
    return [{"id": str(i), "key": normalize_markush_smiles(smiles), "problems": []}
            for i, smiles in enumerate(inputs)]


def build(group, parts):
    return rebuild(group["core"], parts, x_sites=1, atom_choices=group["atom_choices"])


def test_graph_endpoints_follow_reversed_traversal_and_keep_fragment_stereo():
    group = formula("CO[*:4]C[O:1]C")
    concrete, _, _ = next(concrete_variants(group, [("O",)]))
    # The methoxy end is first in the drawing and last after X1 is concretized.
    assert group["core"] == "CO[*:4]C[O:1]C" and concrete == "COC[*:4]OC"
    inputs = rows("COC(F)C(Cl)COC", "COC(Cl)C(F)COC", "COC(F)C(Cl)CSC", "CO[C@H](F)[C@@H](Cl)COC")
    auto, pending = solve_rows(group, inputs)
    assert not pending
    for row in inputs:
        parts = auto[row["id"]]
        assert build(group, parts) == row["key"]
        assert build(group, remap_ports(parts, {2: 3, 3: 2})) != row["key"]
    assert build(group, remap_ports(auto["0"], {2: 3, 3: 2})) == inputs[1]["key"]
    assert "@" in next(term for term in auto["3"] if term.startswith("R4="))


def test_external_port_is_unchanged_and_distinct_solutions_are_not_auto_selected():
    group = formula("NC[O:1]C[*:4]O[*:9]")
    inputs = rows("NCOCC(F)C(Cl)OC", "NCSCC(Br)C(F)OC", "NCSCC(O)C(Br)OC")
    auto, pending = solve_rows(group, inputs)
    assert set(auto) == {"0", "1"}
    for key, parts in auto.items():
        assert "C[*:9]" in parts and build(group, parts) == inputs[int(key)]["key"]
    assert pending["2"]["code"] == "ambiguous_assignment"
    assert len(pending["2"]["options"]) == 2
    for parts in pending["2"]["options"]:
        assert build(group, parts) == inputs[2]["key"]


def test_wrong_scaffold_stereo_or_projection_is_not_repaired_by_port_renumbering():
    group = formula("N[C@H](F)[O:1]C[*:4]O[*:9]")
    inputs = rows("N[C@H](F)OCC(F)C(Cl)OC", "N[C@@H](F)OCC(F)C(Cl)OC")
    auto, pending = solve_rows(group, inputs)
    assert set(auto) == {"0"} and build(group, auto["0"]) == inputs[0]["key"]
    assert pending["1"]["code"] == "template_mismatch" and not pending["1"]["options"]
    concrete, variables, absent = next(concrete_variants(group, [("O",)]))
    with pytest.raises(ReconstructionUncertain):
        split_concrete(group, inputs, concrete.replace("@H", "@@H"), variables, absent)
    with pytest.raises(ReconstructionUncertain):
        split_concrete(group, inputs, concrete, ["X1=S"], absent)


def test_x_and_chain_length_retain_limited_domain_and_new_catalog_only_when_needed():
    group = formula("NC[O:1]C[C1-C3]O[*:9]")
    inputs = rows("NCOCCOC", "NCOCCCOC", "NCSCCCCOC", "NCSCCCCCOC")
    auto, pending = solve_rows(group, inputs)
    assert set(auto) == {"0", "1", "2"}
    for key, parts in auto.items():
        assert build(group, parts) == inputs[int(key)]["key"]
    assert pending["3"]["code"] == "template_mismatch"
    assert catalog_version(group) != catalog_version({})
    assert catalog_version(formula("NC[O:1]C[*:9]")) == catalog_version({})
    assert catalog_version({"core": "NCOC[*:4]O[*:9]"}) == catalog_version({})


AROMATIC = {"core": normalize_markush_smiles("C[*:4]Cc1[c:1]([*:8])cccc1"), "x_sites": 1,
            "atom_choices": {"X1": ["N", "C"]}}


def test_linked_cut_uses_only_a_declared_n_vacancy_and_keeps_real_hydrogen():
    inputs = rows("CCCc1ncccc1", "CCCCc1ncccc1", "CCCc1ccccc1", "CCCc1c(F)cccc1")
    auto, pending = solve_rows(AROMATIC, inputs)
    assert not pending
    for row, expected in zip(inputs, ("[*:8]", "[*:8]", "[H][*:8]", "F[*:8]"), strict=True):
        parts = auto[row["id"]]
        assert expected in parts and build(AROMATIC, parts) == row["key"]
    with pytest.raises(ChemicalExclusion, match="芳香氮"):
        build(AROMATIC, ["X1=C", "[*:8]", "R4=C([*:2])[*:3]"])


@pytest.mark.parametrize("parts,error", [
    (["X1=C"], "缺少 R8"), (["X1=N"], "骨架连接"), (["X1=N", "[H][*:8]"], "骨架连接"),
    (["X1=N", "[*:8]", "[*:8]"], "重复声明"), (["X1=N", "[*:8]", "[H][*:8]"], "片段包含 R8"),
    (["X1=N", "[*:8]", "[*:2]"], "普通末端"), (["X1=N", "[*:8]", "[*:4]"], "普通末端"),
])
def test_linked_cut_does_not_infer_missing_terms_or_drop_a_generated_port(parts, error):
    with pytest.raises(ValueError, match=error):
        build(AROMATIC, [*parts, "R4=C([*:2])[*:3]"])

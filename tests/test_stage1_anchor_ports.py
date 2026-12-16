"""Synthetic X-bearing drawings with variables between two scaffold atoms."""
import pytest

from markush.chemistry import normalize_markush_smiles, rebuild
from markush.stage1_candidates import concrete_variants, solve_rows, split_concrete
from markush.stage1_drawing import catalog_version
from markush.stage1_mutations import remap_ports
from markush.term_semantics import ReconstructionUncertain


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

"""Classification precedence at the attachment, including custom-rule fallback."""

import pytest

from markush.claims.fragment_classification import classify_fragment
from markush.claims.generalization_rules import _compile_rule_set, default_rule_config


def test_port_left_isolated_after_removing_hydrogen_cannot_approve_a_disconnected_carbon():
    for smiles in ("[*:1][H].C", "CC.[H][*:7]"):
        result = classify_fragment(smiles)
        assert result["smiles"] == smiles
        assert result["kind"] == "invalid" and not result["is_h"]
        assert not result["covered"] and result["connection_mode"] == "other"
    assert classify_fragment("[*:1][H]")["kind"] == "hydrogen"
    assert classify_fragment("[*:1][2H]")["kind"] == "deuterium"
    assert classify_fragment("[*:1]C")["kind"] == "substituent"


@pytest.mark.parametrize(
    ("smiles", "mode", "special", "reason"),
    [
        ("[*:3]N=S(=O)(C)C", "N", "sulfoximine", "经N连接"),
        ("[*:3]S(=O)(=N)C", "S", "sulfoximine", "经S连接"),
        ("[*:3]NC(=O)c1ccccc1", "linker_ring", "amido", "酰氨基经N连接"),
        ("[*:3]C(=O)NC", "acyl", "acyl", "共 2 碳"),
        ("[*:3]S(=O)(=O)c1ccccc1", "linker_ring", "sulfonyl_other", "非烷基"),
    ],
)
def test_direction_takes_precedence_over_generic_chain_and_ring_rules(smiles, mode, special, reason):
    result = classify_fragment(smiles)
    assert result["connection_mode"] == mode
    assert result["special_group"] == special
    assert not result["covered"] and result["l3"] is None
    assert reason in result["reason"]


def test_fixed_group_requires_the_expected_bond_isotope_and_charge():
    assert classify_fragment("[*:1]O")["l3"] == "hydroxy"
    assert classify_fragment("[*:1]O[2H]")["l3"] is None
    assert classify_fragment("[*:1]C#N")["l3"] == "cyano"
    assert "非单键" in classify_fragment("[*:1]=C")["reason"]
    assert "形式电荷" in classify_fragment("[*:1][N+](=O)[O-]")["reason"]


@pytest.mark.parametrize(
    ("linker", "tail", "family", "rule"),
    [
        ("", "", "alkyl", "c1_6_alkyl"),
        ("O", "F", "alkoxy", "c1_6_haloalkoxy"),
        ("N", "", "alkylamino", "c1_6_alkylamino"),
        ("S(=O)(=O)", "", "alkylsulfonyl", "c1_6_alkylsulfonyl"),
    ],
)
def test_carbon_limit_keeps_the_family_and_exact_measure(linker, tail, family, rule):
    six = classify_fragment(f"[*:2]{linker}CCCCCC{tail}")
    seven = classify_fragment(f"[*:2]{linker}CCCCCCC{tail}")
    assert six["l2"] == seven["l2"] == family
    assert (six["measure"], six["l3"], six["reason"]) == (6, rule, "")
    assert (seven["measure"], seven["l3"], seven["covered"]) == (7, None, False)
    assert "7" in seven["reason"]


def test_amino_linker_requires_covered_ring_and_inherits_heteroatoms():
    assert not classify_fragment("[*:1]NC1CO1")["covered"]
    covered = classify_fragment("[*:1]NC1COC1")
    assert covered["l3"] == "c4_7_heterocyclylamino"
    assert covered["heteroatoms"] == {"count": 1, "elements": ["O"]}
    assert classify_fragment("[*:1]C1CCCCC1")["l3"] == "c3_6_cycloalkyl"
    assert classify_fragment("[*:1]C1CCCCCC1")["l3"] == "c3_12_cycloalkyl"


def test_custom_fallback_preserves_source_facts_and_never_overrides_a_covered_group():
    config = default_rule_config()
    config["custom_rules"] = [
        dict(
            id="small_ring",
            name="Small ring",
            smarts="[#7]",
            constraint={"max_ring": 3, "min_ring": 3},
        ),
        dict(id="other", name="Carbon fallback", smarts="[#6]"),
    ]
    rules = _compile_rule_set(config)
    assert classify_fragment("[*:1]C#N", rule_set=rules)["l3"] == "cyano"
    assert classify_fragment("[*:1]OC([2H])F", rule_set=rules)["l3"] == "c1_6_haloalkoxy"
    result = classify_fragment("[*:1]C1CN1", rule_set=rules)
    assert result["l3"] == "small_ring"
    assert result["heteroatoms"] == {"count": 1, "elements": ["N"]}
    assert (result["measure"], result["measure_unit"]) == (2, "carbons")
    assert result["connection_mode"] == "ring_C" and result["reason"] == ""
    assert classify_fragment("[*:1]C1CN1")["l3"] is None
    override = classify_fragment("[*:1]C(=O)NC[2H]", rule_set=rules)
    assert override["l3"] == "other" and override["deuterated"]
    assert override["special_group"] is None and override["connection_mode"] == "acyl"
    assert classify_fragment("[*:1]CC[*:2]", rule_set=rules)["divalent"]
    assert classify_fragment("[*:1]C([*:2])[*:3]", rule_set=rules)["kind"] == "divalent"

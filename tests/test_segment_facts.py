"""Self-contained synthetic cuts. No model answers or saved projects."""
import pytest

from markush.chemistry import rebuild
from markush.cut_rules import segment_facts


PAIR = "CC[*:8][*:9]"
CHAIN = PAIR+"[*:10]"


@pytest.mark.parametrize("head,group,nitrogen", [
    ("C(=O)", "羰基", "酰胺氮"),
    ("S(=O)(=O)", "磺酰基", "磺酰胺氮"),
])
def test_context_across_separate_sites_and_independence_from_input_order(head, group, nitrogen):
    parts = [f"R8=[*:8]{head}[*:1]", "R9=[*:1]N[*:2]", "R10=[*:2]c1ccccc1"]
    facts = segment_facts(CHAIN, parts)
    assert facts == segment_facts(CHAIN, parts[::-1])
    assert "仅"+group in facts["R8"]
    assert {"从"+nitrogen+"起", "仅氮", "仅"+nitrogen, "到"+nitrogen+"止"} <= facts["R9"]
    assert not {"含胺氮", "仅胺氮", "含"+group}.intersection(facts["R9"])
    assert {"仅苯基", "含苯环", "环及全部外侧取代基"} <= facts["R10"]


def test_same_molecule_loses_the_group_exclusivity_on_a_different_cut():
    left = ["R8=[*:8]CC(=O)[*:1]", "R9=[*:1]N(C)Cc1ccccc1"]
    right = ["R8=[*:8]C[*:1]", "R9=[*:1]C(=O)N(C)Cc1ccccc1"]
    assert rebuild(PAIR,left)==rebuild(PAIR,right)
    before, after = [segment_facts(PAIR,p) for p in (left, right)]
    assert {"含羰基","到羰基碳止"} <= before["R8"] and "仅羰基" not in before["R8"]
    assert {"含酰胺氮","从酰胺氮起","含氮及所连甲基","含支链"} <= before["R9"]
    assert {"含酰胺氮","从羰基碳起"} <= after["R9"] and "从酰胺氮起" not in after["R9"]
    assert "含羰基" not in after["R8"]


def test_position_does_not_change_with_custom_names_or_an_independent_substituent():
    parts = ["R8=[*:8]O[*:1]", "R9=[*:1]CC(C)[*:2]", "R10=[*:2]N1CCC(F)CC1", "Cl[*:21]"]
    core = "C([*:21])C[*:8][*:9][*:10]"
    facts = segment_facts(core + " |$;;;环B;环A;Ra$|", parts)
    assert facts==segment_facts(core, parts)
    assert set(facts)=={"R8","R9","R10"}
    assert "仅醚氧" in facts["R8"]
    assert {"含碳支链", "含支链", "饱和碳链", "碳数3"} <= facts["R9"]
    assert not {"含杂环", "含氮", "含氧", "直链亚烷基"} & facts["R9"]
    assert {"含杂环","含饱和含氮环","从环氮起","环及全部外侧取代基","含氟"} <= facts["R10"]
    assert all("含氯" not in value for value in facts.values())


def test_fork_has_distinct_directional_branches_and_no_inferred_main_exit():
    core = "CC[*:8]([*:9])[*:10]"
    parts = ["R8=[*:8]N([*:1])[*:2]", "R9=[*:1]CC", "R10=[*:2]Cc1ccc(Br)cc1"]
    facts = segment_facts(core, parts)
    assert {"仅氮","仅胺氮","重原子数1"} <= facts["R8"]
    assert "含支链" not in facts["R8"] and not any(f.startswith("到") for f in facts["R8"])
    assert "仅乙基" in facts["R9"] and "含苯环" not in facts["R9"]
    assert {"含苯环", "含溴", "从亚甲基起"} <= facts["R10"]
    assert "仅苯基" not in facts["R10"] and "环及全部外侧取代基" not in facts["R10"]


@pytest.mark.parametrize("ring,expected,excluded", [
    ("c1ccnc2ccccc12", {"含苯环","含杂环","含氮环","含芳环"}, {"仅苯基","含饱和环"}),
    ("C1CNCC12COC2", {"含饱和含氮环","含杂环","含氮环"}, {"含芳环"}),
    ("C1=CCNCC1", {"含氮环"}, {"含饱和环","含芳环","含饱和含氮环"}),
    ("c1ccc(F)cc1", {"含苯环","含氟"}, {"仅苯基"}),
])
def test_ring_type_and_whole_terminal_ownership(ring, expected, excluded):
    facts = segment_facts(PAIR, ["R8=[*:8]-[*:1]", "R9=[*:1]"+ring])
    assert facts["R8"]=={"单键直连"}
    assert expected | {"环及全部外侧取代基","从环碳起"} <= facts["R9"]
    assert not excluded.intersection(facts["R9"])


def test_separated_substituent_precludes_whole_ring_claim():
    facts = segment_facts(PAIR, ["R8=[*:8]c1ccc([*:1])cc1", "R9=[*:1]F"])
    assert "含苯环" in facts["R8"]
    assert not {"环及全部外侧取代基","仅苯基","含氟"} & facts["R8"]
    assert "仅氟" in facts["R9"]


@pytest.mark.parametrize("symbol,word", [("[H]","氢"), ("[2H]","氘"), ("[3H]","氚")])
def test_zero_atom_link_does_not_absorb_a_hydrogen_or_isotope(symbol, word):
    facts = segment_facts(CHAIN, ["R8=[*:8]C[*:1]", "R9=[*:1]-[*:2]", f"R10=[*:2]{symbol}"])
    assert facts["R10"]=={word} and facts["R9"]=={"单键直连"}
    assert "仅甲基" not in facts["R8"]


def test_consecutive_direct_links_refer_to_the_same_bond_without_duplicate_atoms():
    facts = segment_facts(CHAIN, ["R8=[*:8]-[*:1]", "R9=[*:1]-[*:2]", "R10=[*:2]Cl"])
    assert facts["R8"]==facts["R9"]=={"单键直连"}
    assert {"仅氯","从氯起","重原子数1"} <= facts["R10"]


@pytest.mark.parametrize("tail,branched", [("C(F)C",False),("CC(F)C",False),("CC(C)C",True)])
def test_a_halo_substituent_is_not_a_carbon_side_chain(tail,branched):
    facts = segment_facts(PAIR, ["R8=[*:8]O[*:1]", "R9=[*:1]"+tail])
    assert ("含碳支链" in facts["R9"]) == branched


def test_multi_anchor_site_never_infers_a_direction_and_bond_type_is_exact():
    core = "C[*:8]N"
    facts = segment_facts(core, ["R8=[*:1]OC[*:2]"])
    assert {"含醚氧", "含亚甲基"} <= facts["R8"]
    assert not any(t.startswith(("从","到")) for t in facts["R8"])
    assert segment_facts(core, ["R8=[*:1]=[*:2]"])["R8"] == {"双键直连"}


def test_x_core_three_links_and_direction_past_direct_bond():
    core = "[cH:1]1ccccc1[*:8][*:9][*:10][*:11]"
    parts = ["R8=[*:8]-[*:2]", "R9=[*:2]O[*:3]", "R10=[*:3]CC[*:4]",
             "R11=[*:4]N(C)C", "X1=N"]
    facts = segment_facts(core, parts, atom_choices={"X1":["CH", "N"]})
    assert "仅醚氧" in facts["R9"]
    assert {"仅亚乙基","直链亚烷基","到亚甲基止"} <= facts["R10"]
    assert "从胺氮起" in facts["R11"] and "仅胺氮" not in facts["R11"]
    assert "X1" not in facts
    with pytest.raises(ValueError):
        segment_facts(core, parts, atom_choices={"X1":["CH"]})


def test_carbonyl_oxygen_is_not_a_branch_and_an_ester_oxygen_is_not_an_ether():
    facts = segment_facts(PAIR, ["R8=[*:8]O[*:1]", "R9=[*:1]C(=O)C"])
    assert "仅氧" in facts["R8"] and "仅醚氧" not in facts["R8"]
    assert "含支链" not in facts["R9"]


@pytest.mark.parametrize("bad", [
    ["R8=[*:8]O[*:1]"], ["R8=[*:8]O[*:1]", "R9=[*:7]N"], ["[*:8]N"],
    ["R8=[*:8]O[*:1]", "R9=[*:1]N", "R9=[*:1]N"]
])
def test_malformed_or_incomplete_cuts_do_not_return_partial_facts(bad):
    with pytest.raises(ValueError):
        segment_facts(PAIR, bad)


@pytest.mark.parametrize("middle,kind", [
    ("c1ccccc1","邻亚苯基"), ("c1cccc([*:1])c1","间亚苯基"),
    ("c1ccc([*:1])cc1","对亚苯基"), ("C#C","碳碳三键"), ("C=C","碳碳双键"),
    ("N","NH"), ("[NH2+]",None), ("N(C)",None), ("CC#C",None), ("C#CC",None),
    ("c1ccncc1",None), ("c1cc(Cl)c([*:1])cc1",None), ("c1ccc2cccc([*:1])c2c1",None),
])
def test_two_attachments_require_a_complete_exact_fragment(middle,kind):
    term = middle if "[*:1]" in middle else middle+"[*:1]"
    facts = segment_facts(PAIR,["R8=[*:8]"+term, "R9=O[*:1]"])["R8"]
    check = {"仅"+s for s in ("邻亚苯基","间亚苯基","对亚苯基","碳碳三键","碳碳双键","NH")}
    assert facts & check == ({"仅"+kind} if kind else set())


@pytest.mark.parametrize("middle, name", [
    ("NC(=O)N", "脲桥"), ("S(=O)(=O)", "磺酰基"),
])
def test_named_bridge_must_include_both_ends(middle, name):
    facts = segment_facts(PAIR, [f"R8=[*:8]{middle}[*:1]", "R9=[*:1]C"])
    assert "仅"+name in facts["R8"]


@pytest.mark.parametrize("tail, expected", [
    ("C(F)(F)F", "三氟甲基"), ("C(Cl)Cl", "二氯甲基"), ("CBr", "溴甲基"),
    ("C#N", "氰基"), ("[N+](=O)[O-]", "硝基"),
])
def test_exact_terminal_units_have_identical_atom_sets_in_both_checkers(tail, expected):
    from markush.cut_preferences import check_preference

    parts = ["R8=[*:8]C[*:1]", "R9=[*:1]"+tail]
    facts = segment_facts(PAIR, parts)
    assert "仅"+expected in facts["R9"]
    assert check_preference("R9为"+expected,PAIR,dict(assignments={"a":parts},classes=[{}]))[0] is True
    assert check_preference("R8为"+expected,PAIR,dict(assignments={"a":parts},classes=[{}]))[0] is False


def test_splitting_one_halogen_does_not_match_the_intact_group():
    from markush.cut_preferences import check_preference

    parts = ["R8=[*:8]CC(F)(F)[*:1]", "R9=[*:1]F"]
    assert all("含三氟甲基" not in facts for facts in segment_facts(PAIR, parts).values())
    assert check_preference("R9为三氟甲基",PAIR,dict(assignments={"a":parts},classes=[{}]))[0] is False


@pytest.mark.parametrize("ring,designation", [
    ("C12CC(C1)C2", "双环[1.1.1]"),
    ("C1CC2CCC1C2", "双环[2.2.1]"),
    ("C1CCC2CCCCC2C1", "双环[4.4.0]"),
    ("C1CC2(C1)CCCC2", "螺[3.4]"),
    ("C1CC2(C1)CNCC2", None),
    ("C1CC2(C1)CC=C2", None),
    ("C1CC2(C1)CC(C)C2", None),
    ("C1CCC1C2CCCC2", None),
    ("C1C2CC3CC1CC(C2)C3", None),
])
def test_whole_bicyclic_groups_require_exact_paths_and_no_extraneous_atoms(ring, designation):
    parts = ["R8=[*:8]O[*:1]", "R9=[*:1]"+ring]
    facts = segment_facts(PAIR, parts)["R9"]
    assert {v[1:] for v in facts if v.startswith(("仅双环[","仅螺["))} == ({designation} if designation else set())


def test_example_boundaries_preserve_acyl_environment_and_reject_repeated_motifs():
    from markush.cut_rules import lesson_boundary

    def boundary(left,right):
        return lesson_boundary(PAIR,["R8=[*:8]"+left+"[*:1]","R9=[*:1]"+right])
    ester = boundary("CC","C(=O)OCC")
    assert ester and boundary("CCC","C(=O)OC")==ester
    assert boundary("CCC","C(=O)NCC")!=ester
    assert boundary("CC","C(=O)OCCC(=O)OC") is None
    assert boundary("CC","Oc1ccccc1COc1ccccc1") is None
    assert boundary("CC","c1ccccc1")!=boundary("CC","C1CCCCC1")
    assert boundary("C(=O)","C(C)=C")!=boundary("C(=O)","CC")

    # Orientation is defined by the scaffold, independent of SMILES order.
    entering = boundary("OCC","N(C)CC")
    assert entering and boundary("OCCC","N(C)CCC")==entering
    assert lesson_boundary(PAIR,["R9=CCN(C)[*:1]", "R8=[*:1]CCO[*:8]"])==entering
    assert boundary("OCC","N(C)CCN(C)CC") is None
    assert boundary("OCCN(C)","CC")!=entering

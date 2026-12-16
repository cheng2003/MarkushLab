"""Synthetic Stage 1 pure relabelings and ambiguous/non-equivalent counterexamples."""
from copy import deepcopy
from random import Random

import pytest
from rdkit import Chem

from markush.chemistry import import_csv, molecule, rebuild
from markush.contracts import Group, Revision
from markush.fragment_split import preview_fragment_split, prune_group_sub_definitions, trace_sub_definitions
from markush.site_mapping import migrate_definitions, remap_terms, site_map
from markush.stage1_mutations import combo_key
from markush.work import calculate


@pytest.mark.parametrize("before,after,mapping", [
    ("[*:4]c1ccnc([*:7])c1", "[*:7]c1ccnc([*:4])c1", {4:7, 7:4}),
    ("[*:4]c1ccc(C(=O)N[*:7])cc1", "[*:7]c1ccc(C(=O)N[*:4])cc1", {4:7, 7:4}),
    ("[*:1]CC.N[*:2]", "[*:7]N.CC[*:4]", {1:4, 2:7}),
    ("COc1ccc([*:6])cc1", "[*:8]c1ccc(OC)cc1", {6:8}),
    ("CC(=O)N[*:6]", "CC(=O)N[*:8]", {6:8}),
    ("Cl[C@H](F)[*:6]", "Cl[C@H](F)[*:8]", {6:8}),
    ("Cl[C@H](F)[*:6]", "Cl[C@@H](F)[*:8]", None),
    ("F/C=C/[*:6]", "F/C=C\\[*:8]", None),
    ("[*:1]c1ccc([*:2])cc1", "[*:8]c1ccc([*:9])cc1", None),
    ("[*:1]C[*:2]", "[*:2]C[*:1]", None),
    ("C([*:1])([*:2])O", "N([*:1])[*:2]", None),
    ("C=[*:1]", "C[*:9]", None),
    ("N[*:1][*:2]", "N[*:3][*:8]", None),
    ("N[*:1]", "N[*:3] |$;C1-C6$|", None),
    ("C([*:2])O[*:2]", "C([*:3])O[*:4]", None),
    ("N[*:1]", "N*", None),
])
def test_only_unique_site_relabelings(before, after, mapping):
    assert site_map({"core":before}, {"core":after}) == mapping


def test_input_atom_order_and_arbitrary_two_or_three_way_relabels():
    templates = [
        "[*:1]C(=O)NC([*:2])c1ccncc1", "[*:1]c1cc(O[*:2])cnc1F", "[*:1]C[C@H](O)CC[*:2]",
        "[*:1]c1ccc2cc([*:2])ncc2c1", "[*:1]CCOCC(=O)N[*:2]", "[*:1]CC1(CC[*:2])CCOCC1",
        "[*:1]CCN1CCN([*:2])CC1", "O=C(N[*:1])c1ccc([*:2])cc1Cl", "S(=O)(=O)(N[*:1])c1c([*:2])cccn1",
        "O=C1N([*:1])CC([*:2])CO1", "[*:1]C/C=C/C(O)[*:2]", "[*:1]c1ncc([*:2])c([*:3])n1",
        "[*:1]N(C)Cc1cc([*:3])c(C(=O)N[*:2])cc1", "N#Cc1cc([*:3])c(N[*:1])cc1O[*:2]",
    ]
    rng = Random(82191)
    for core in templates:
        old = molecule(core)
        ports = [a.GetAtomMapNum() for a in old.GetAtoms() if not a.GetAtomicNum()]
        terms = [f"{'C' * n}[*:{n}]" for n in ports]
        product = rebuild(core, terms)
        for _ in range(12):
            order = list(range(old.GetNumAtoms()))
            rng.shuffle(order)
            new = Chem.RenumberAtoms(old, order)
            mapping = dict(zip(ports, rng.sample(range(1, 30), len(ports))))
            for atom in new.GetAtoms():
                if not atom.GetAtomicNum():
                    atom.SetAtomMapNum(mapping[atom.GetAtomMapNum()])
            target = Chem.MolToSmiles(new, canonical=False)
            found = site_map({"core":core}, {"core":target})
            assert found == mapping
            assert rebuild(target, remap_terms(terms, found)) == product


def test_variable_atoms_preserve_position_and_options():
    group = dict(core="Fc1cc[c:1]([*:6])cc1", x_sites=1, atom_choices={"X1":["C","N"]})
    new = {**group, "core":"Fc1cc[c:1]([*:8])cc1"}
    assert site_map(group, new) == {6:8}
    assert site_map(group, {**new, "atom_choices":{"X1":["C"]}}) is None
    for values in (["X1=N", "[*:6]"], ["X1=C", "[H][*:6]"]):
        mapped = remap_terms(values, {6:8})
        assert mapped == [values[0], values[1].replace(":6", ":8")]
        assert rebuild(group["core"], values, x_sites=1, atom_choices=group["atom_choices"]) == rebuild(
            new["core"], mapped, x_sites=1, atom_choices=new["atom_choices"])


@pytest.mark.parametrize("values", [
    ["[H][*:4]", "[2H][*:7]"], ["[*:7]CCO[*:4]"], ["[*:7][*:4]"],
    ["[C@H](F)(Cl)[*:4]", "N[*:7]"], ["F/C=C/[*:4]", "Br[*:7]"],
])
def test_bridge_and_stereo_values_swap_simultaneously(values):
    old = "CC([*:4])CCN[*:7]"
    new = "CC([*:7])CCN[*:4]"
    before = deepcopy(values)
    mapped = remap_terms(values, site_map({"core":old}, {"core":new}))
    assert mapped and values == before
    assert rebuild(old, values) == rebuild(new, mapped)
    assert combo_key(remap_terms(mapped, {7:4,4:7})) == combo_key(values)


@pytest.mark.parametrize("values", [
    ["R6=C[*:1]"], ["C[*:9]"], ["C[*:6]", "C[*:6]"], ["C([*:6])[*:6]"], ["*C"], ["CC"],
    ["N[*:6].C"], ["X1=F"], ["X1=C","X1=N"], ["[*:6]","[H][*:6]"], ["C1[*:6]"],
])
def test_invalid_and_unknown_ports_do_not_silently_transfer(values):
    assert remap_terms(values, {6:8}) is None


def _reference(core="CC(=O)N[*:6]"):
    parts = {"A":["CC[*:6]"],"B":["CCC[*:6]"],"C":["C[*:6]"]}
    csv = "id,SMILES\n" + "".join(f"{k},{rebuild(core,combo)}\n" for k, combo in parts.items())
    rows = import_csv(csv.encode())
    draft = Revision(title="manual", stage=1, batch_id="sample", groups=[
        dict(name="G",core=core,assignments=parts,combinations=list(parts.values()))
    ]).model_dump()
    group = draft["groups"][0]
    group["sub_definitions"].append(preview_fragment_split(
        draft, "CC[*:6]", "[*:6]C[*:3]", replacement_format="smiles", group_name="G")["definition"])
    return draft, rows


def _renumber(old, number):
    group = deepcopy(old)
    mapping = {6:number}
    group["core"] = group["core"].replace("[*:6]", f"[*:{number}]")
    group["assignments"] = {k:remap_terms(parts,mapping) for k,parts in old["assignments"].items()}
    group["combinations"] = [remap_terms(parts,mapping) for parts in reversed(old["combinations"])]
    return group


@pytest.mark.parametrize("core", ["COc1ccc([*:6])cc1", "CC(=O)N[*:6]"])
def test_moved_site_keeps_all_options_figure_and_row_sources(core):
    draft, rows = _reference(core)
    group = draft["groups"][0]
    original = deepcopy(group)
    new = _renumber(group, 8)
    # A valid alternative traversal must attach to the exact term in the new assignments.
    new["assignments"]["A"] = ["[*:8]CC"]
    new["combinations"] = list(new["assignments"].values())
    source, = group["sub_definitions"]
    assert migrate_definitions(group,new,site_map(group,new)) == {source["id"]}
    assert group == original
    prune_group_sub_definitions(new)
    moved, = new["sub_definitions"]
    assert moved["id"] == source["id"] and moved["site"] == 8 and moved["variables"] == ["R8a"]
    assert "R8a" in moved["figure"] and moved["scaffold"] == source["scaffold"]
    assert len(moved["options"]) == len(source["options"])
    assert {f["smiles"]:f["input_ids"] for opt in moved["options"] for f in opt["fragments"]} == {
        parts[0]:[k] for k,parts in new["assignments"].items()}
    result = calculate(rows,{**draft, "groups":[new]},[],lambda _:None)
    assert result["validation"]["status"] == "verified"


def test_nested_manual_definitions_keep_custom_names_parent_ports_and_sources():
    fragments = {key:[f"[*:6]c1ccc({value})cc1"] for key, value in
                 (("A","OCCF"),("B","OCCCl"),("C","CCC"))}
    old = dict(name="G",core="c1ccccc1[*:6]",assignments=fragments,combinations=list(fragments.values()),
               sub_definitions=[])
    first = preview_fragment_split({"groups":[old]},fragments["A"][0],"[*:6]c1ccc([*:3])cc1",
                                   group_name="G", replacement_format="smiles", display_mode="paired")["definition"]
    first["custom_variables"] = ["Ra"]
    old["sub_definitions"].append(first)
    prune_group_sub_definitions(old)
    first, = old["sub_definitions"]
    original = next(option["value"] for option in first["options"] if "F" in (option["value"] or ""))
    child = preview_fragment_split({"groups":[old]},original,"[*:2]OC[*:3]",parent_id=first["id"],
                                   group_name="G",replacement_format="smiles")["definition"]
    old["sub_definitions"].append(child)
    new = _renumber(old,2)  # Root R2 and template port 2 live in distinct namespaces.
    assert migrate_definitions(old,new,site_map(old,new)) == {first["id"],child["id"]}
    prune_group_sub_definitions(new)
    root, nested = new["sub_definitions"]
    assert root["display_mode"] == nested["display_mode"] == "paired"
    assert root["variables"] == ["Ra"] and nested["variables"] == ["R2b"]
    assert nested["parent_id"] == first["id"] and nested["parent_index"] == 0
    assert nested["options"] == child["options"]
    for key,count in (("A",2),("B",2),("C",1)):
        trace = trace_sub_definitions(new,new["assignments"][key])
        assert len(trace) == count and all(item["status"] == "verified" for item in trace)


def test_full_form_defaults_and_legacy_custom_names_are_preserved():
    draft, _ = _reference()
    old = draft["groups"][0]
    definition, = old["sub_definitions"]
    definition["variables"] = ["Alkyl"]
    definition["figure"] = definition["figure"].replace("R6a", "Alkyl")
    assert not definition.get("custom_variables")
    new = Group.model_validate(_renumber(old, 9)).model_dump()
    assert new["sub_definitions"] != old["sub_definitions"]
    assert migrate_definitions(old, new, site_map(old, new)) == {definition["id"]}
    prune_group_sub_definitions(new)
    result, = new["sub_definitions"]
    assert result["variables"] == result["custom_variables"] == ["Alkyl"]
    assert result["site"] == 9 and "Alkyl" in result["figure"]


def test_unobserved_extra_value_retains_empty_source_after_relabeling():
    draft, _ = _reference()
    old = draft["groups"][0]
    old["assignments"].pop("B")
    prune_group_sub_definitions(old)
    new = _renumber(old, 9)
    assert migrate_definitions(old, new, site_map(old, new))
    moved, = new["sub_definitions"]
    assert [f["input_ids"] for o in moved["options"] for f in o["fragments"] if f["smiles"] == "CCC[*:9]"] == [[]]


def test_name_conflict_with_new_core_site_is_never_resolved_by_silent_renaming():
    draft, _ = _reference()
    old = draft["groups"][0]
    new = _renumber(old, 9)
    new["core"] = "CC(=O)N[*:9] |$;;;;R9a$|"
    mapping = site_map(old, new)
    assert mapping == {6:9}
    assert not migrate_definitions(old, new, mapping)
    assert new["sub_definitions"] == old["sub_definitions"]


@pytest.mark.parametrize("failure", ["stale_ids", "bad_template", "swapped_sources", "removed_limit",
                                      "edited_definition", "wrong_map", "wrong_core"])
def test_uncertain_migration_never_partially_rewrites_definition(failure):
    draft, _ = _reference()
    old = draft["groups"][0]
    source = old["sub_definitions"][0]
    if failure == "stale_ids":
        source["options"][0]["fragments"][0]["input_ids"] = ["unrelated"]
    elif failure == "bad_template":
        source["scaffold"] = "N([*:1])[*:2]"
    new = _renumber(old,8)
    mapping = {6:8}
    if failure == "swapped_sources":
        new["assignments"]["A"],new["assignments"]["B"] = new["assignments"]["B"],new["assignments"]["A"]
    elif failure == "removed_limit":
        new["combinations"].pop()
    elif failure == "edited_definition":
        new["sub_definitions"][0]["display_mode"] = "paired"
    elif failure == "wrong_map":
        mapping = {6:9}
    elif failure == "wrong_core":
        new["core"] = "CO[*:8]"
    untouched = deepcopy(new)
    assert migrate_definitions(old,new,mapping) == set()
    assert new == untouched

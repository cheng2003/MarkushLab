"""A name must not refer to two chemical positions in the same Stage 1 formula."""
from copy import deepcopy
from io import BytesIO
import json

from docx import Document
import pytest

from markush.chemistry import molecule, normalize_markush_smiles, serialize_draft_mol
from markush.contracts import Revision
from markush.fragment_split import named_sub_definition, preview_fragment_split, prune_group_sub_definitions
from markush.stage1_names import naming_issues
from markush.stage1_validation import RENDER_VERSION, clean_stage1
from markush.storage import encode
from tests.support.stage1_test_actions import confirm_change
from tests.support.stage_01 import project_client
from tests.support.stage1_assessments import raw_snapshot
from tests.support.workflow import good, wait_job

DATA = b"id,SMILES\nA,Fc1ccc(-c2cccc(F)n2)cc1\nB,Fc1nccc(-c2ccc(Cl)cc2)n1\n"
F = "[*:2]c1ccc(F)cc1"
CL = "[*:2]c1ccc(Cl)cc1"
TEMPLATE = "[*:2]c1ccc([*:3])cc1"


def draft(batch="test"):
    return Revision(batch_id=batch, title="子变量", stage=1, write_combination_limits=True, groups=[dict(
        name="G", core="Fc1nc([*:2])cc[cH:1]1", x_sites=1, atom_choices={"X1":["CH","N"]},
        assignments={"A":["X1=CH", F], "B":["X1=N", CL]},
    )]).model_dump()


def child(rules, name):
    definition = preview_fragment_split(rules, F, TEMPLATE, group_name="G", replacement_format="smiles")["definition"]
    return named_sub_definition("G", 2, definition["scaffold"], definition["options"],
                                custom_variables=[name], definition_id="child")


def upload(client, root):
    imported = good(client.post(root+"/imports?auto_draft=false",files={"file":("test.csv", DATA)}))
    wait_job(client, root, imported["job_id"])
    return draft(imported["batch_id"])


def save(client, root, rules):
    response = client.post(root+"/revisions", json=rules)
    if response.status_code == 409:
        response = confirm_change(client, response)
    saved = good(response)
    assert clean_stage1(wait_job(client, root, saved["job_id"]))
    return saved["revision_id"]


def test_preview_and_apply_reject_child_named_like_an_atom_site(project_client):
    client, root = project_client
    rules = upload(client, root)
    current = save(client, root, rules)
    path = root+"/revisions/"+current+"/fragment-split"
    body = dict(group="G", original=F, template="[*:2]c1ccc([X1])cc1", format="smiles")
    for suffix in ("/preview", ""):
        response = client.post(path+suffix, json=body)
        assert response.status_code==400 and "X1" in response.json()["detail"]
    assert good(client.get(root))["project"]["head_id"] == current
    body["template"] = "[*:2]c1ccc([Y1])cc1"
    assert good(client.post(path+"/preview", json=body))["variables"] == ["Y1"]


@pytest.mark.parametrize("changed", ["duplicate", "figure", "alias"])
def test_new_root_and_generic_edit_both_check_the_actual_template(project_client, changed):
    client, root = project_client
    rules = upload(client, root)
    bad = deepcopy(rules)
    definition = child(rules, "Y1" if changed == "alias" else "X1")
    if changed == "figure":  # Editing the name alone leaves an X1 label on the drawing.
        definition.update(variables=["Y1"], custom_variables=["Y1"])
    elif changed == "alias":
        definition["custom_variables"] = ["X1"]
    bad["groups"][0]["sub_definitions"] = [definition]
    expected = "X1" if changed == "duplicate" else "标注不一致"
    response = client.post(root+"/revisions", json=bad)
    assert response.status_code == 400 and expected in response.json()["detail"]
    assert good(client.get(root))["project"]["head_id"] is None
    current = save(client, root, rules)
    response = client.post(root+"/revisions", json=dict(bad,parent_id=current))
    assert response.status_code == 409 and expected in response.json()["detail"]
    assert good(client.get(root))["project"]["head_id"] == current


def test_core_rename_cannot_take_the_name_of_a_retained_child(project_client):
    client, root = project_client
    rules = upload(client, root)
    group, = rules["groups"]
    group["sub_definitions"] = [child(rules, "Y1")]
    current = save(client, root, rules)
    path = root+"/revisions/"+current+"/core"
    core = molecule(group["core"])
    next(a for a in core.GetAtoms() if not a.GetAtomicNum()).SetProp("atomLabel", "Y1")
    preview = good(client.post(path+"/preview", json={"group":"G", "replacement":serialize_draft_mol(core)}))
    assert "Y1" in " ".join(preview["strict"]["blocked_reasons"])
    response = client.post(path+"/apply", json={"preview_id":preview["preview_id"], "choice":"strict", "confirmed":True})
    assert response.status_code == 409 and "Y1" in response.json()["detail"]
    assert good(client.get(root))["project"]["head_id"] == current


def test_historical_conflict_requires_review_in_word_and_can_be_fixed_without_rewriting(project_client):
    client, root = project_client
    rules = upload(client, root)
    rules["groups"][0]["sub_definitions"] = [child(rules,"Y1")]
    current = save(client, root, rules)
    path = root+"/revisions/"+current
    store = client.app.state.store
    # Simulate a formerly accepted draft in this test's empty, isolated instance.
    raw_rules, raw_result = raw_snapshot(store,current)
    old = json.loads(raw_rules)
    old["groups"][0]["sub_definitions"] = [child(draft(),"X1")]
    previous = json.loads(raw_result)
    previous["validation"]["render_version"] = RENDER_VERSION - 1
    with store.connection(write=True) as db:
        db.execute("UPDATE revisions SET data=? WHERE id=?", (encode(old),current))
        db.execute("UPDATE jobs SET result=? WHERE target=? AND kind='coverage'", (encode(previous),current))
    snapshot = raw_snapshot(store,current)
    detail = good(client.get(path))
    result = detail["job"]["result"]
    assert detail["stage1_assessment"]["reassessed"]
    assert result["exact"] and not clean_stage1(result) and not result["draft_scope"]["complete"]
    assert not result["validation"]["checks"]["variables"]
    assert not detail["stage1_draft"]["text_audit"]["ok"]
    assert any(i["code"]=="variable_name_conflict" and i["sites"]==["X1"] for i in result["validation"]["issues"])
    word = client.get(path+"/word")
    assert word.status_code == 200
    paragraphs = [p.text for p in Document(BytesIO(word.content)).paragraphs]
    assert "待核对稿" in paragraphs and any("程序核验尚未通过" in line for line in paragraphs)
    assert not any("程序核验通过" in line for line in paragraphs)
    corrected = save(client, root, dict(rules,parent_id=current))
    assert corrected != current and raw_snapshot(store,current) == snapshot
    output = client.get(root+"/revisions/"+corrected+"/word")
    assert output.status_code == 200
    paragraphs = [p.text for p in Document(BytesIO(output.content)).paragraphs]
    assert any("程序核验通过" in p for p in paragraphs)
    assert any("X1为CH或N" in p for p in paragraphs) and any("Y1选自氯或氟" in p for p in paragraphs)


def test_names_are_scoped_to_one_formula_and_existing_atom_sites_only():
    rules = draft()
    group, = rules["groups"]
    group["sub_definitions"] = [child(rules,"X1")]
    group.update(core="Fc1nc([*:2])ccc1", x_sites=None, atom_choices=None,
                 assignments={"A":[F],"B":[CL]})
    other, = draft()["groups"]
    rules["groups"].append(dict(other, name="other"))
    assert not naming_issues(rules)  # X1 in another formula does not reserve the name here.
    group["x1"] = True
    assert naming_issues(rules)[0]["sites"] == ["X1"]
    assert not naming_issues(dict(rules,stage=2))
    group["x1"] = False
    group["core"] = normalize_markush_smiles("Fc1nc([*:2])cc([X1])c1")
    assert naming_issues(rules)[0]["sites"] == ["X1"]


def test_nested_split_observes_legacy_custom_names_and_actual_atom_sites():
    rules = draft()
    group, = rules["groups"]
    group["assignments"] = {"A":["X1=CH", F.replace("(F)", "(OCCF)")],
                            "B":["X1=N", CL.replace("(Cl)", "(OCCCl)")]}
    original = group["assignments"]["A"][1]
    parent = preview_fragment_split(rules, original, "[*:2]c1ccc([Y2])cc1",
                                    group_name="G", replacement_format="smiles")["definition"]
    del parent["custom_variables"]
    group["sub_definitions"] = [parent]
    fragment = next(opt["value"] for opt in parent["options"] if "F" in opt["value"])

    def split(alias):
        return preview_fragment_split(rules, fragment, f"[*:2]OC[{alias}]", group_name="G",
                                      replacement_format="smiles", parent_id=parent["id"])

    for reserved in ("Y2", "X1"):
        with pytest.raises(ValueError, match=reserved):
            split(reserved)
    preview = split("Y1")
    assert preview["site_label"] == "Y2"
    assert "custom_variables" not in parent
    group["sub_definitions"].append(preview["definition"])
    prune_group_sub_definitions(group)
    assert [d["variables"] for d in group["sub_definitions"]] == [["Y2"], ["Y1"]]
    assert not naming_issues(rules)


@pytest.mark.parametrize("site", [3, 8, 17])
def test_local_edit_requires_explicit_child_names_for_existing_positions(project_client, site):
    from markush.chemistry import draft_figure_molfile, rebuild
    client, root = project_client
    group = dict(name="G", core=f"[*:1]c1cc([*:2])ccc1[*:{site}]",
                 assignments={"A": ["C[*:1]", F, f"N[*:{site}]"], "B": ["C[*:1]", CL, f"N[*:{site}]"]})
    csv = "id,SMILES\n" + "".join(f"{key},{rebuild(group['core'], terms)}\n"
                                 for key, terms in group["assignments"].items())
    batch = good(client.post(root + "/imports?start=validate_only",
                             files={"file": ("names.csv", csv.encode(), "text/csv")}))["batch_id"]
    rev = save(client, root, dict(stage=1, title="测试", batch_id=batch, groups=[group]))
    path = f"{root}/revisions/{rev}/fragment"
    template = draft_figure_molfile(molecule(f"[*:2]c1ccc([*:{site}])cc1"), 0, substituent=True)
    request = dict(group="G", original=F, format="molfile")
    edit = client.post(path, json=dict(request, replacement=template))
    assert edit.status_code == 409 and edit.json()["detail"]["code"] == "fragment_name_conflict"
    path += "-split"
    body = dict(request, template=template)
    preview = good(client.post(path + "/preview", json=body))
    conflict, = preview["name_conflicts"]
    assert conflict["name"] == f"R{site}" and conflict["suggestion"] == "R2a"
    assert preview["matched_molecule_count"] == 2
    for key in ("previous", "proposed"):
        position = conflict[key]
        assert not molecule(position["figure"]).GetAtomWithIdx(position["atom"]).GetAtomicNum()
    for wrong in ({}, {f"R{site}": "R2b"}):
        blocked = client.post(path, json=dict(body, confirmed_names=wrong))
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "split_name_conflict"
    assert good(client.get(root))["project"]["head_id"] == rev
    response = client.post(path, json=dict(body, confirmed_names={f"R{site}": "R2a"}))
    if response.status_code == 409:
        response = confirm_change(client, response)
    saved = good(response)
    assert wait_job(client, root, saved["job_id"])["exact"]
    updated = good(client.get(root + "/revisions/" + saved["revision_id"]))["revision"]["data"]
    assert updated["groups"][0]["sub_definitions"][0]["variables"] == ["R2a"]
    assert not naming_issues(updated)


def test_split_allocation_avoids_existing_alias_and_does_not_reserve_other_formulas():
    rules = draft()
    group = rules["groups"][0]
    other = dict(group, name="other", core="[*:3]C")
    rules["groups"].append(other)
    assert not preview_fragment_split(rules, F, TEMPLATE, group_name="G", replacement_format="smiles")["name_conflicts"]
    group["core"] = normalize_markush_smiles("Fc1nc([*:2])cc([R2a])[cH:1]1")
    proposal = preview_fragment_split(rules, F, TEMPLATE, group_name="G", replacement_format="smiles")
    assert proposal["variables"] == ["R2b"]
    assert proposal["name_conflicts"][0]["name"] == "R2a"


@pytest.mark.parametrize("label", ["L1", "环A", "Yx1", "R2a"])
def test_editor_suggests_distinct_child_label_for_existing_alias(label):
    rules = draft()
    # Use the actual atom label encoding so names need not be SMILES tokens.
    def labeled(smiles):
        mol = molecule(smiles)
        site = next(atom for atom in mol.GetAtoms() if atom.GetAtomMapNum() == 3)
        site.SetProp("atomLabel", label)
        return serialize_draft_mol(mol)
    rules["groups"][0]["core"] = labeled("Fc1nc([*:2])cc([*:3])[cH:1]1")
    template = labeled(TEMPLATE)
    preview = preview_fragment_split(rules, F, template, group_name="G",
                                     replacement_format="smiles", suggest_names=True)
    conflict, = preview["name_conflicts"]
    assert conflict["name"] == label
    assert conflict["suggestion"] == ("R2b" if label == "R2a" else "R2a")
    assert conflict["previous"] and conflict["proposed"]["child"]
    assert not naming_issues(rules)


def test_multiple_names_in_one_template_are_reviewed_together():
    rules = draft()
    group = rules["groups"][0]
    group["core"] = normalize_markush_smiles("Fc1nc([*:2])cc([L2])[cH:1]1")
    two = "[*:2]c1cc(F)c(Cl)cc1"
    group["assignments"] = {"A": ["X1=CH", two]}
    preview = preview_fragment_split(rules, two, "[*:2]c1cc([L2])c([X1])cc1", group_name="G",
                                     replacement_format="smiles", suggest_names=True)
    conflicts = preview["name_conflicts"]
    assert {c["name"] for c in conflicts} == {"L2", "X1"}
    assert {c["suggestion"] for c in conflicts} == {"R2a", "R2b"}
    assert len({c["proposed"]["atom"] for c in conflicts}) == 2


def test_atom_alias_can_be_changed_only_after_specific_review(project_client):
    client, root = project_client
    rev = save(client, root, upload(client, root))
    base = f"{root}/revisions/{rev}"
    template = "[*:2]c1ccc([X1])cc1"
    edit = client.post(base + "/fragment", json=dict(group="G", original=F, format="smiles", replacement=template))
    assert edit.status_code == 409 and edit.json()["detail"]["conflicts"][0]["name"] == "X1"
    rename = client.post(base + "/workspace/variables/rename", json=dict(group="G", slot="R2", label="X1"))
    assert rename.status_code == 409 and rename.json()["detail"]["conflicts"][0]["original"] == "R2"
    split = base + "/fragment-split"
    body = dict(group="G", original=F, template=template, format="smiles", suggest_names=True)
    preview = good(client.post(split + "/preview", json=body))
    assert preview["variables"] == ["R2a"] and preview["matched_molecule_count"] == 2
    assert client.post(split, json=body).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == rev
    response = client.post(split, json=dict(body, confirmed_names={"X1": "R2a"}))
    if response.status_code == 409:
        response = confirm_change(client, response)
    assert clean_stage1(wait_job(client, root, good(response)["job_id"]))

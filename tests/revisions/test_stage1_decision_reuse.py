"""Continuous edits against synthetic pyridine and azetidine batches in temporary stores."""
from copy import deepcopy

import pytest

from markush.chemistry import (draft_attachment_atoms, import_csv, molecule, normalize_markush_smiles,
                               rebuild, serialize_draft_mol)
from markush.contracts import CoreEdit, Revision
from markush.core_edit import plan_edit
from markush.site_mapping import remap_terms, site_map
from markush.stage1_mutations import combo_key
from markush.stage1_decisions import check_plan_constraints
from markush.work import calculate
from tests.support.stage1_test_actions import confirm_change, restore_revision
from tests.support.stage_01 import project_client, save_rules
from tests.support.stage1_drawing import save, setup, start
from tests.support.workflow import good, wait_job


def batch(project_client, base="COc1ncc({})cc1F"):
    data = "id,SMILES\n" + "".join(f"{key},{base.format(tail)}\n" for key, tail in zip("ABC", ("CN","CO","CO")))
    client, root, _, path = setup(project_client, data.encode())
    return client, root, path, base.format("[*:31]"), base.format("[*:31][*:45][*:56]")


def view(client, root, revision):
    return good(client.get(root + "/revisions/" + revision))


def submit(client, root, revision, rules):
    response = client.post(root + "/revisions", json=dict(rules, parent_id=revision))
    if response.status_code == 409 and isinstance(response.json()["detail"], dict):
        response = confirm_change(client, response)
    result = good(response)
    wait_job(client, root, result["job_id"])
    return result["revision_id"]


def edit(client, root, revision, group, replacement):
    path = f"{root}/revisions/{revision}/core"
    preview = good(client.post(path + "/preview", json=dict(group=group, replacement=replacement)))
    assert not preview["strict"].get("blocked_reasons"), preview["strict"].get("blocked_reasons")
    assert not preview["strict"]["lost"]
    return good(client.post(path + "/apply", json=dict(preview_id=preview["preview_id"], choice="strict",
                                                      confirmed=True)))["revision_id"]


def selected(trial, key, *fragments):
    family, = [f for f in trial["families"] if key in f["ids"]]
    option, = [o for o in family["options"] if set(fragments) <= set(o["assignments"][key])]
    return dict(ids=[key], family=family["key"], option=option["key"])


def suggested(trial, key):
    chosen, = [o for f in trial["families"] for o in f["options"] if key in o["suggested_ids"]]
    return chosen["assignments"][key]


def test_excluded_unowned_row_follows_saved_relabeling_but_not_an_unrelated_drawing(project_client):
    client, root, path, one, other = batch(project_client)
    head = save(client, path, dict(start(client, root, path, core=one)[0], excluded_ids=["C"]))
    name = view(client, root, head)["revision"]["data"]["groups"][0]["name"]
    new = one.replace(":31]", ":2]")
    preview = good(client.post(f"{root}/revisions/{head}/core/preview", json=dict(group=name, replacement=new)))
    assert not preview["strict"]["unassigned_scan"]["eligible_ids"]
    assert "include_unassigned" not in preview
    changed = edit(client, root, head, name, new)
    body, trial = start(client, root, path, changed, new)
    assert trial["excluded_ids"] == ["C"]
    assert start(client, root, path, changed, one)[1]["excluded_ids"] == ["C"]
    assert not start(client, root, path, changed, other)[1]["excluded_ids"]
    released = save(client, path, dict(body, excluded_ids=[]))
    assert view(client, root, released)["job"]["result"]["verified_ids"] == ["A","B","C"]
    back = edit(client, root, released, name, one)
    assert not start(client, root, path, back, one)[1]["excluded_ids"]


@pytest.mark.parametrize("base", ["COc1ncc({})cc1F", "CN1CC({})C1"])
def test_relabel_linked_ports_lock_and_reopen_hydrogen_or_direct_cut_then_undo(project_client, base):
    client, root, path, one, core = batch(project_client, base)
    old = save(client, path, start(client, root, path, core=one)[0])
    body, trial = start(client, root, path, old, core)
    chosen = [selected(trial, "A", "R56=[H][*:2]"),
              selected(trial, "B", "R45=[*:1]-[*:2]", "R31=C([*:1])[*:31]")]
    first = save(client, path, dict(body, selections=chosen, excluded_ids=["C"], lock=True))
    rules = view(client, root, first)["revision"]["data"]
    name = next(g["name"] for g in rules["groups"] if "A" in g["assignments"])
    # R1 is currently the inner join of R31 and R45. Both internal ports must move.
    target = core.replace("[*:56]", "[*:1]")
    second = edit(client, root, first, name, target)
    state = view(client, root, second)
    assert state["assignment_decisions"] == view(client, root, first)["assignment_decisions"]
    assert sorted(state["job"]["result"]["verified_ids"]) == ["A","B","C"]
    form = state["revision"]["data"]
    for g in form["groups"]:
        g["name"] = "已教" if "A" in g["assignments"] else "原组改名"
    blocked = client.post(root + "/revisions", json=dict(form, parent_id=second))
    assert blocked.status_code == 409 and "锁定" in blocked.text
    url = f"{root}/revisions/{second}/assignment-decisions"
    cleared = good(client.post(url, json=dict(action="clear", lines=[2,3])))["revision_id"]
    renamed = submit(client, root, cleared, form)
    body, trial = start(client, root, path, renamed, target)
    assert set(trial["undoable_ids"]) == {"A","B"}
    assert trial["excluded_ids"] == ["C"]
    assert "R1=[H][*:3]" in suggested(trial, "A")
    assert "R45=[*:2]-[*:3]" in suggested(trial, "B")
    final = save(client, path, dict(body, undo_ids=["A","B"]))
    restored, = view(client, root, final)["revision"]["data"]["groups"]
    assert restored["name"] == "原组改名" and restored["core"] == normalize_markush_smiles(one)
    assert set(restored["assignments"]) == {"A","B","C"}
    assert not start(client, root, path, final, target)[1]["undoable_ids"]
    assert view(client, root, first)["revision"]["data"] == rules


def test_unchecking_only_exception_without_adopting_a_cut_is_persistent(project_client):
    client, root, path, _, core = batch(project_client)
    body, trial = start(client, root, path, core=core)
    first = save(client, path, dict(body, selections=[selected(trial, "A", "R56=[H][*:2]")], excluded_ids=["B"]))
    body, retry = start(client, root, path, first, core)
    assert retry["excluded_ids"] == ["B"]
    assert good(client.post(path + "/preview", json=body))["strict"]["excluded_ids"] == ["B"]
    request = dict(body, excluded_ids=[])
    summary = good(client.post(path + "/preview", json=request))["strict"]
    assert summary["released_ids"] == ["B"] and not summary["applied_ids"]
    current = save(client, path, request)
    _, reopened = start(client, root, path, current, core)
    assert not reopened["excluded_ids"] and reopened["undoable_ids"] == ["A"]
    assert view(client, root, current)["job"]["result"]["verified_ids"] == ["A"]


def test_switching_old_scheme_cannot_revive_withdrawn_teaching(project_client):
    client, root, path, one, core = batch(project_client)
    old = save(client, path, start(client, root, path, core=one)[0])
    body, trial = start(client, root, path, old, core)
    taught = save(client, path, dict(body, selections=[selected(trial, "A", "R56=[H][*:2]")]))
    body, _ = start(client, root, path, taught, core)
    restored = save(client, path, dict(body, undo_ids=["A"]))
    assert not start(client, root, path, restored, core)[1]["undoable_ids"]
    result = client.post(root + "/stage1-scheme/switch",
                         json=dict(scheme="grouped", expected_head=restored, expected_target=taught))
    assert result.status_code == 409 and "拆分示例" in result.text
    assert good(client.get(root))["project"]["head_id"] == restored
    recovered = good(restore_revision(client, root + "/revisions/" + taught + "/restore"))
    wait_job(client, root, recovered["job_id"])
    # A confirmed restore creates a new draft from the requested snapshot.
    # Switching in place must still reject the conflict above.
    assert recovered["revision_id"] not in {restored, taught}
    assert start(client, root, path, recovered["revision_id"], core)[1]["undoable_ids"] == ["A"]
    back = good(restore_revision(client, root + "/revisions/" + restored + "/restore"))
    wait_job(client, root, back["job_id"])
    assert not start(client, root, path, back["revision_id"], core)[1]["undoable_ids"]


def test_restoring_a_proven_equivalent_old_number_keeps_the_current_lock(project_client):
    client, root, path, one, _ = batch(project_client)
    original = save(client, path, start(client, root, path, core=one)[0])
    name = view(client, root, original)["revision"]["data"]["groups"][0]["name"]
    changed = edit(client, root, original, name, one.replace(":31]", ":5]"))
    locked = good(client.post(f"{root}/revisions/{changed}/assignment-decisions",
                              json=dict(action="lock", lines=[2])))["revision_id"]
    recovered = good(restore_revision(client, f"{root}/revisions/{original}/restore"))
    outcome = wait_job(client, root, recovered["job_id"])
    assert outcome["verified_ids"] == ["A","B","C"]
    assert view(client, root, recovered["revision_id"])["assignment_decisions"] == view(client, root, locked)["assignment_decisions"]


def test_group_rename_cannot_hide_a_moved_site_with_the_same_term(project_client):
    data = b"id,SMILES\nA,N#Cc1ccc(F)c(F)c1Cl\nB,N#Cc1ccc(F)c(F)c1Br\n"
    client, root, _, path = setup(project_client, data)
    before, after = "N#Cc1c([*:2])c([*:1])c(F)cc1", "N#Cc1c([*:2])c(F)c([*:1])cc1"
    original = save(client, path, start(client, root, path, core=before)[0])
    old = view(client, root, original)["revision"]["data"]
    form = deepcopy(old)
    group, = form["groups"]
    group.update(name="新名称", core=after)
    assert all(rebuild(before, terms)==rebuild(after, terms) for terms in group["assignments"].values())
    response = client.post(root + "/revisions", json=dict(form, parent_id=original))
    assert response.status_code == 409
    assert response.json()["detail"]["strict"]["anchor_moved_ids"] == ["A","B"]


@pytest.mark.parametrize("choice", ["direct", "terminal_h"])
def test_confirmed_scope_cut_reopens_and_undo_survives_both_display_and_number_changes(project_client, choice):
    base = "COc1ncc({})cc1F"
    csv = ("id,SMILES\nA,"+base.format("CC")+"\nB,"+base.format("NO")+"\n").encode()
    client, root, _, path = setup(project_client, csv)
    core = base.format("[*:31][*:45]")
    body, trial = start(client, root, path, core=core)
    assert len(trial["auto"]) == 2
    head = save(client, path, dict(body, scope_option=choice))
    original, = view(client, root, head)["revision"]["data"]["groups"]
    drawing = molecule(core)
    sites = draft_attachment_atoms(drawing)
    sites[31].SetProp("atomLabel","Linker")
    sites[45].SetProp("atomLabel","Het")
    named = serialize_draft_mol(drawing)
    renamed = edit(client, root, head, original["name"], named)
    sites[45].SetAtomMapNum(1)
    target = serialize_draft_mol(drawing)
    changed = edit(client, root, renamed, original["name"], target)
    body, reopened = start(client, root, path, changed, target)
    assert reopened["site_labels"] == {"R31":"Linker", "R1":"Het"}
    assert set(reopened["undoable_ids"]) == {"A","B"}
    mapping = site_map(dict(core=core), dict(core=target), allow_linked=True)
    for key in ("A","B"):
        assert combo_key(suggested(reopened,key)) == combo_key(remap_terms(original["assignments"][key], mapping))
    restored = save(client, path, dict(body, undo_ids=["A","B"]))
    outcome = view(client, root, restored)["job"]["result"]
    assert outcome["draft_scope"]["extra_count"] == 2
    assert set(outcome["verified_ids"]) == {"A","B"}
    _, retry = start(client, root, path, restored, target)
    assert not retry["undoable_ids"]
    assert set(retry["auto_ids"]) == {"A","B"}


def test_linked_mapping_proves_bridge_orientation_without_guessing_symmetric_or_changed_sites():
    before = dict(core="COc1ccc([*:12]Oc2ncccc2)cc1")
    after = dict(core="c1cccnc1O[*:6]c1ccc(OC)cc1")
    mapping = site_map(before, after, allow_linked=True)
    assert mapping.sites == {12:6} and mapping.ports == {1:2,2:1}
    parts = ["R12=[*:1]C(=O)N[*:2]"]
    moved = remap_terms(parts, mapping)
    assert combo_key(moved) == combo_key(["R6=[*:2]C(=O)N[*:1]"])
    assert rebuild(before["core"], parts) == rebuild(after["core"], moved)
    for old,new in (("CC[*:7]CC", "CC[*:4]CC"), ("C[*:7]([*:2])[*:6]", "C[*:4]([*:9])[*:8]"),
                    ("F/C=C/[*:1][*:2]", "F/C=C\\[*:5][*:6]"),
                    ("C[C@H](F)[*:1][*:2]", "C[C@@H](F)[*:5][*:6]"),
                    ("ClCC[*:1][*:2]","ClCC[*:4][*:8] |$;;;C1-C5;$|")):
        assert site_map(dict(core=old), dict(core=new), allow_linked=True) is None


def test_one_pending_row_does_not_erase_other_verified_locked_cuts_or_written_limits():
    rows = import_csv(b"id,SMILES\nA,COc1ncc(CN)cc1F\nB,COc1ncc(CO)cc1F\nC,CCCl\n")
    core = "COc1ncc([*:31][*:45][*:56])cc1F"
    first = ["R31=C([*:1])[*:31]", "R45=N([*:1])[*:2]", "R56=[H][*:2]"]
    second = ["R31=C([*:1])[*:31]", "R45=[*:1]-[*:2]", "R56=O[*:2]"]
    extra = ["R31=C([*:1])[*:31]", "R45=[*:1]-[*:2]", "R56=Cl[*:2]"]
    group = dict(name="G", core=core, assignments={"A":first, "B":second, "C":[]},
                 combinations=[first, second, extra])
    rules = Revision(batch_id="local", title="混合待核", stage=1, groups=[group]).model_dump()
    prior = calculate(rows, rules, [], lambda _:None)
    assert prior["verified_ids"] == ["A","B"]
    target = core.replace(":56]", ":1]")
    plan = plan_edit(rules, rows, CoreEdit(group="G", replacement=target), prior=prior)["strict"]
    check_plan_constraints(rules, plan, [dict(id="A",kind="lock"), dict(id="B",kind="lock")])
    assert not plan["summary"].get("blocked_reasons")
    assert not plan["summary"]["lost"] and plan["outcome"]["verified_ids"] == ["A","B"]
    after, = plan["rules"]["groups"]
    assert not after["assignments"]["C"]
    mapping = site_map(group, after, allow_linked=True)
    assert [combo_key(parts) for parts in after["combinations"]] == [
        combo_key(remap_terms(parts, mapping)) for parts in group["combinations"]]
    assert [rebuild(core, parts) for parts in group["combinations"]] == [
        rebuild(target, parts) for parts in after["combinations"]]


def test_switch_protects_exclusions_and_explicit_restore_recovers_each_snapshot(project_client):
    client, root, path, one, core = batch(project_client)
    first = save(client, path, start(client, root, path, core=one)[0])
    old = save(client, path, start(client, root, path, first, one)[0])
    body, trial = start(client, root, path, old, core)
    head = save(client, path, dict(body, selections=[selected(trial,"A","R56=[H][*:2]")], excluded_ids=["C"]))
    switched = client.post(root + "/stage1-scheme/switch", json=dict(scheme="unique",expected_head=head))
    assert switched.status_code == 409 and "排除" in switched.text
    assert good(client.get(root))["project"]["head_id"] == head
    restored = good(restore_revision(client, f"{root}/revisions/{old}/restore"))
    wait_job(client, root, restored["job_id"])
    _, trial = start(client, root, path, restored["revision_id"], core)
    assert trial["excluded_ids"] == [] and trial["undoable_ids"] == []
    back = good(restore_revision(client, f"{root}/revisions/{head}/restore"))
    wait_job(client, root, back["job_id"])
    _, reopened = start(client, root, path, back["revision_id"], core)
    assert reopened["excluded_ids"] == ["C"] and reopened["undoable_ids"] == ["A"]


def test_restoration_across_stages_keeps_parent_and_reads_target_teaching(project_client, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    client, root, path, _, core = batch(project_client)
    body, trial = start(client, root, path, core=core)
    chosen = selected(trial, "A", "R56=[H][*:2]")
    original = save(client, path, dict(body, selections=[chosen]))
    body, _ = start(client, root, path, original, core)
    head = save(client, path, dict(body, excluded_ids=["B"]))
    # A historical snapshot from a later stage. Exercise only the Stage 1 restore endpoint.
    with client.app.state.store.connection(write=True) as db:
        db.execute("""INSERT INTO revisions
                      SELECT 'intermediate',project_id,batch_id,id,2,'{}',author,created+1,NULL,NULL
                      FROM revisions WHERE id=?""", (head,))
        db.execute("UPDATE projects SET head_id='intermediate' WHERE head_id=?", (head,))
    restored = good(client.post(f"{root}/revisions/{original}/restore", params={"expected_head":"intermediate"}))
    wait_job(client, root, restored["job_id"])
    _, reopened = start(client, root, path, restored["revision_id"], core)
    assert view(client, root, restored["revision_id"])["revision"]["data"]["parent_id"] == "intermediate"
    assert reopened["excluded_ids"] == [] and reopened["undoable_ids"] == ["A"]
    back = good(client.post(f"{root}/revisions/{head}/restore", params={"expected_head": restored["revision_id"]}))
    wait_job(client, root, back["job_id"])
    _, latest = start(client, root, path, back["revision_id"], core)
    assert latest["excluded_ids"] == ["B"] and latest["undoable_ids"] == ["A"]


def test_switch_cannot_forget_a_lesson_on_the_same_drawing(project_client):
    client, root, path, _, core = batch(project_client)
    batch_id = good(client.get(root))["batch"]["id"]
    first = ["R31=C([*:1])[*:31]", "R45=[*:1]-[*:2]", "R56=N[*:2]"]
    group = dict(name="旧稿", core=core, assignments={"A":first})
    old, _ = save_rules(client, root, batch_id, [group])
    body, trial = start(client, root, path, old, core)
    chosen = selected(trial, "A", "R56=[H][*:2]")
    head = save(client, path, dict(body, selections=[chosen]))
    switched = client.post(root + "/stage1-scheme/switch",
                           json=dict(scheme="grouped", expected_head=head, expected_target=old))
    assert switched.status_code == 409 and "拆分示例" in switched.text
    assert good(client.get(root))["project"]["head_id"] == head


def test_terminal_replacement_respects_previously_excluded_unowned_row(project_client):
    client, root, path, core, _ = batch(project_client)
    head = save(client, path, dict(start(client,root,path,core=core)[0],excluded_ids=["C"]))
    name = view(client,root,head)["revision"]["data"]["groups"][0]["name"]
    target = core.replace("F","[*:7]")
    preview = good(client.post(f"{root}/revisions/{head}/core/preview",json=dict(group=name,replacement=target)))
    assert not preview["strict"]["unassigned_scan"]["eligible_ids"] and "include_unassigned" not in preview
    changed = edit(client,root,head,name,target)
    body, trial = start(client,root,path,changed,target)
    assert trial["excluded_ids"]==["C"]
    assert start(client,root,path,changed,core)[1]["excluded_ids"]==["C"]
    released = save(client,path,dict(body,excluded_ids=[]))
    for drawing in (target,core):
        assert not start(client,root,path,released,drawing)[1]["excluded_ids"]


@pytest.mark.parametrize("new_number",[1,7])
def test_add_remote_site_and_reopen_without_losing_verified_cuts(project_client,new_number):
    base = "OCc1ccc2nc({})c(C#N)cc2c1"
    data = "id,SMILES\n"+"".join(f"{k},{base.format(t)}\n" for k,t in
        zip("ABCD",("C(=O)NCCO","C(=O)N(C)CCCN","C(=O)Nc3ccccc3","C(=O)OCCC")))
    client, root, _, path = setup(project_client,data.encode())
    old = save(client,path,start(client,root,path,core=base.format("[*:8]"))[0])
    core = base.format("[*:8][*:9]")
    body, trial = start(client,root,path,old,core)
    chosen = [selected(trial,k,"R8=O=C([*:1])[*:8]") for k in "ABC"]
    head = save(client,path,dict(body,selections=chosen,excluded_ids=["D"]))
    name = next(g["name"] for g in view(client,root,head)["revision"]["data"]["groups"]
                if "A" in g["assignments"])
    target = core.replace("OCc",f"[*:{new_number}]Cc")
    preview = good(client.post(f"{root}/revisions/{head}/core/preview",json=dict(group=name,replacement=target)))
    assert preview["strict"]["requires_confirmation"] and not preview["strict"]["lost"]
    changed = edit(client,root,head,name,target)
    body, reopened = start(client,root,path,changed,target)
    assert set(reopened["undoable_ids"])==set("ABC") and reopened["excluded_ids"]==["D"]
    expected_port = 2 if new_number==1 else 1
    for key in "ABC":
        parts = suggested(reopened,key)
        assert f"O[*:{new_number}]" in parts and f"R8=O=C([*:{expected_port}])[*:8]" in parts
    restored = save(client,path,dict(body,undo_ids=["A","B","C"]))
    group, = view(client,root,restored)["revision"]["data"]["groups"]
    assert set(group["assignments"])==set("ABCD") and group["core"]==normalize_markush_smiles(base.format("[*:8]"))


@pytest.mark.parametrize("changed", [
    "Clc1cc([*:8][*:9])cnc1[*:7]",  # another fixed atom changed as well
    "COc1cc([*:8][*:9])c([*:7])nc1",
    "COc1cc([*:8][*:5])cnc1[*:7]",
    "COc1cc([*:8][*:9][*:7])cnc1F",
    "COc1cc([*:8][*:9])cnc1C[*:7]",
])
def test_terminal_expansion_proof_refuses_other_changes(changed):
    from markush.site_mapping import terminal_expansion
    assert terminal_expansion(dict(core="COc1cc([*:8][*:9])cnc1F"),dict(core=changed)) is None

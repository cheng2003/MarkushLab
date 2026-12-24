"""Subgraph pins, detached previews and immutable edits using synthetic molecules only."""
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from markush import structure_locks
from markush.chemistry import molecule, draft_figure_molfile
from markush.stage1_api.selection import CanvasSelection, preview_selection
from markush.stage1_changes import Stage1Conflict
from tests.support.stage_01 import project_client
from tests.support.stage1_change_guard import base, approve
from tests.support.workflow import HEADERS, PASSWORD, good, login, wait_job


def ring(core="CCOc1ccc([*:7])cc1"):
    mol = molecule(core)
    return dict(core=core, atoms=list(mol.GetRingInfo().AtomRings()[0]))


def reference(core, atoms=None, **properties):
    return dict(core=core, atoms=atoms or list(range(molecule(core).GetNumAtoms())), **properties)


def test_aromatic_ring_atom_order_and_induced_graph():
    pin = ring()
    structure_locks.validate(pin, {"core": "OCCc1ccccc1"})
    structure_locks.validate(pin, {"core": "Fc1ccc(Cl)cc1"})
    for core in ["CCOC1CCCCC1", "n1ccccc1", "c1ccccc1-c2ccccc2", "CCO", "c1cc[cH:1]cc1"]:
        with pytest.raises(Stage1Conflict):
            structure_locks.validate(pin, {"core": core})
    with pytest.raises(Stage1Conflict):
        structure_locks.validate(reference("CCC"), {"core":"C1CC1"})
    with pytest.raises(ValueError, match="扩大选区"):
        structure_locks.validate(reference("CCC", [0, 1]), {"core":"CCC"})


@pytest.mark.parametrize("source,alternative", [
    ("CC/C=C/C", "CC/C=C\\C"),
    ("C[C@H](F)Cl", "C[C@@H](F)Cl"),
    ("C[C@H](F)Cl", "CC(F)Cl"),
    ("[13CH3]CO", "CCO"),
    ("C[NH3+]", "CN"),
    ("C=CO", "CCO"),
    ("CC[*:1]", "CC[*:2]"),
    ("CC[*:1] |$;;L$|", "CC[*:1]"),
])
def test_graph_constraints_cannot_be_bypassed(source, alternative):
    pin = reference(source)
    structure_locks.validate(pin, {"core":source})
    with pytest.raises(Stage1Conflict):
        structure_locks.validate(pin, {"core":alternative})


def test_x_domains_and_permutations_are_checked_separately():
    ref = reference("c1cc[cH:1]cc1", x_sites=1, atom_choices={"X1":["CH","N"]})
    structure_locks.validate(ref, dict(ref, atom_choices={"X1":["N","CH"]}))
    with pytest.raises(Stage1Conflict):
        structure_locks.validate(ref, dict(ref, atom_choices={"X1":["CH"]}))
    with pytest.raises(ValueError, match="立体中心"):
        structure_locks.validate(reference("C[C@H](F)Cl", [0,1]), {"core":"CC(F)Cl"})


def test_lock_the_selected_ring_after_canonical_reordering():
    core = "Fc1ccc(OCC)cc1"
    mol = molecule(core)
    result = preview_selection(CanvasSelection(molfile=draft_figure_molfile(mol,0),
            atom_count=mol.GetNumAtoms(), atoms=ring(core)["atoms"], pin=True))
    pin = result["pin"]
    assert pin["core"] != core
    assert set(pin["atoms"]) == set(ring(pin["core"])["atoms"])
    structure_locks.validate(pin, {"core":"c1ccccc1Cl"})


def pin_group(base, pin=None):
    client, root, _, rules = base
    path = root+"/batches/"+rules["batch_id"]+"/drawing"
    saved = good(client.post(path+"/locks", json={"expected_head":rules["parent_id"],
                 "group":"G", "pins":[pin or ring()]}))
    revision = saved["revision_id"]
    current = good(client.get(root+"/revisions/"+revision))
    assert len(current["structure_locks"]) == 1
    assert current["structure_locks"][0]["ids"] == ["p","q"]
    assert current["job"]["result"]["verified_ids"] == ["p", "q"]
    return path, revision, current["structure_locks"][0]


def test_pin_follows_rows_after_rename_regrouping_and_rejects_disappearance():
    locked = [{"ids":["A","B"],"reference":ring()}]
    groups = [{"core":"Fc1ccccc1", "assignments":{"A":[]}}, {"core":"Oc1ccccc1","assignments":{"B":[]}}]
    assert not structure_locks.conflict(locked, groups)
    assert structure_locks.conflict(locked, groups[:1])
    assert structure_locks.conflict(locked, groups+groups[:1])
    assert structure_locks.conflict(locked, [groups[1], dict(groups[0],core="NC")])
    assert not structure_locks.conflict(locked, groups+[{"core":"NC","assignments":{"other":[]}}])


def test_recut_cannot_relocate_selected_ring_to_other_end_of_same_biphenyl():
    old = {"core":"Fc1ccc([*:1])cc1", "assignments":{"x":["Clc1ccc([*:1])cc1"]}}
    other_end = {"core":"Clc1ccc([*:1])cc1", "assignments":{"x":["Fc1ccc([*:1])cc1"]}}
    locks = [{"ids":["x"],"reference":ring(old["core"])}]
    assert not structure_locks.conflict(locks, [old], bind=True)
    assert "位置" in structure_locks.conflict(locks, [other_end])
    # A different source traversal or a cut outside the ring is still allowed.
    same = {"core":"[*:2]c1ccc([*:1])cc1","assignments":{"x":[*old["assignments"]["x"], "F[*:2]"]}}
    assert not structure_locks.conflict(locks, [same], bind=True)
    assert not structure_locks.conflict(locks, [dict(old, core="c1cc(F)ccc1[*:1]")])


def test_symmetry_cannot_exchange_a_selected_port_and_an_unselected_port():
    core = "[*:1]C[*:2]"
    locks = [{"ids":["x"],"reference":reference(core, [0, 1])}]
    assert not structure_locks.conflict(locks, [{"core":core, "assignments":{"x":["F[*:1]","Cl[*:2]"]}}], bind=True)
    assert not structure_locks.conflict(locks, [{"core":core, "assignments":{"x":["Cl[*:2]","[*:1]F"]}}])
    assert "取值" in structure_locks.conflict(locks, [{"core":core, "assignments":{"x":["F[*:2]","Cl[*:1]"]}}])


def test_project_shares_locks_only_with_authorized_members(base):
    client, root, _, _ = base
    path, head, lock = pin_group(base)
    assert set(lock) == {"ids", "reference", "id", "source_revision"}
    view = root + "/revisions/" + head
    store = client.app.state.store
    store.add_user("guest", PASSWORD)
    guest = TestClient(client.app, headers=HEADERS)
    try:
        login(guest,"guest")
        assert guest.get(view).status_code == 404
        payload = {"expected_head":head, "release":lock["id"]}
        assert guest.post(path + "/locks", json=payload).status_code == 404
        good(client.put(root + "/members", json={"username":"guest", "role":"editor"}))
        assert good(guest.get(view))["structure_locks"] == [lock]
        unlocked = good(guest.post(path + "/locks", json=payload))["revision_id"]
        assert not good(client.get(root + "/revisions/" + unlocked))["structure_locks"]
        assert good(client.get(view))["structure_locks"] == [lock]
    finally:
        guest.close()


def test_saved_pin_blocks_changes_and_stale_edit_and_requires_explicit_release(base):
    client, root, old_path, rules = base
    destructive = {"group":"G", "replacement":"CCO[*:1]"}
    old_preview = good(client.post(old_path+"/core/preview",json=destructive))
    path, head, lock = pin_group(base)
    view = root+"/revisions/"+head
    assert not good(client.get(old_path))["structure_locks"]
    assert client.post(old_path+"/core/apply",json=approve(old_preview)).status_code == 409
    trial = good(client.post(view+"/core/preview",json=destructive))
    assert "骨架锁" in trial["strict"]["blocked_reasons"][0]
    assert client.post(view+"/core/apply",json=approve(trial)).status_code == 409
    edited = deepcopy(rules)
    edited.update(parent_id=head)
    edited["groups"][0]["core"] = "CCO[*:7]"
    response = client.post(root+"/revisions", json=edited)
    assert response.status_code == 409 and "骨架锁" in response.json()["detail"]
    assert client.post(path+"/locks", json={"expected_head":head,"release":"bad"}).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == head
    unlocked = good(client.post(path+"/locks",json={"expected_head":head,"release":lock["id"]}))["revision_id"]
    assert client.post(path+"/locks",json={"expected_head":head,"release":lock["id"]}).status_code == 409
    assert not good(client.get(root+"/revisions/"+unlocked))["structure_locks"]
    assert good(client.get(view))["structure_locks"] == [lock]
    replacement = good(client.post(root+"/revisions/"+unlocked+"/core/preview",json=destructive))
    assert not replacement["strict"].get("blocked_reasons")


def test_restore_uses_current_branch_and_no_pointer_switch_bypass(base):
    client, root, old_path, rules = base
    path, head, lock = pin_group(base)
    restored = good(client.post(old_path+"/restore?expected_head="+head))["revision_id"]
    assert good(client.get(root+"/revisions/"+restored))["structure_locks"] == [lock]
    from markush.stage1_drawing import check_switch_history
    with client.app.state.store.connection() as db:
        with pytest.raises(Stage1Conflict, match="锁定"):
            check_switch_history(db,restored,rules["parent_id"])
        check_switch_history(db,restored,head)


def test_title_rebind_keeps_draft_selection_without_creating_a_lock(base):
    client, root, _, rules = base
    path = root+"/batches/"+rules["batch_id"]+"/drawing"
    raw = {"expected_head":rules["parent_id"], "core":"CCOc1ccc([*:7])cc1", "pins":[ring()]}
    job = good(client.post(path, json=raw))
    wait_job(client, root, job["job_id"])
    good(client.post(path+"/draft", json={"job_id":job["job_id"], "expected_head":rules["parent_id"],
                                         "instruction":"保护苯环"}))
    updated = good(client.post(root+"/revisions", json=dict(rules,title="修改标题")))
    head = updated["revision_id"]
    wait_job(client, root, updated["job_id"])
    assert not good(client.get(root+"/revisions/"+head))["structure_locks"]
    draft = good(client.get(path+"/draft"))["draft"]
    assert draft["job_id"] == good(client.post(path, json=dict(raw, expected_head=head)))["job_id"]
    preflight = good(client.post(path+"/preview", json={"job_id":draft["job_id"],"expected_head":head}))
    assert preflight["strict"]["pinned_count"] == 1


def test_first_trial_can_pin_selected_atoms_and_direct_recalculation_cannot_drop_them(project_client):
    client, root = project_client
    csv = b"id,SMILES\np,CCOc1ccc(Cl)cc1\nq,CCOc1ccc(F)cc1\n"
    batch = good(client.post(root+"/imports", files={"file": ("row.csv", csv, "text/csv")}))["batch_id"]
    path = root+"/batches/"+batch+"/drawing"
    raw = {"expected_head":None, "core":"CCOc1ccc([*:7])cc1", "pins":[ring()]}
    assert client.post(path, json=dict(raw,core="CCO[*:1]")).status_code == 409
    job = good(client.post(path, json=raw))
    wait_job(client, root, job["job_id"])
    preflight = good(client.post(path+"/preview", json={"expected_head":None, "job_id":job["job_id"]}))
    assert preflight["strict"]["pinned_count"] == 1
    head = good(client.post(path+"/apply", json={**approve(preflight), "expected_head":None}))["revision_id"]
    saved = good(client.get(root+"/revisions/"+head))
    assert saved["structure_locks"][0]["ids"] == ["p", "q"]
    alt = good(client.post(path, json={"expected_head":head,"core":"CCO[*:1]"}))["job_id"]
    wait_job(client, root, alt)
    raw = {"expected_head":head, "job_id":alt}
    result = good(client.post(path+"/preview",json=raw))
    assert "骨架锁" in result["strict"]["blocked_reasons"][0]
    assert client.post(path+"/apply", json={**approve(result),"expected_head":head}).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == head

"""Local regression tests for previewing and applying linked-R repairs."""
from stage1_test_actions import core_edit

import json

from markush import workbuddy_sdk
from markush.chemistry import molecule, rebuild
from markush.linked_r_batch import linked_r_chain
from test_stage_01 import project_client, save_rules
from test_workflow import good, wait_job


OLD_CORE = "Oc1ccc([*:3][*:8])cc1"
EXTENDED_CORE = "Oc1ccc([*:3][*:8][*:9])cc1"


def _optional_bond_case(client, project, ids=("private-A", "private-B")):
    edge, = linked_r_chain(molecule(OLD_CORE))
    parts = [f"R3=C([*:{edge.anchor}])[*:{edge.join}]", f"R8=F[*:{edge.join}]"]
    smiles = rebuild(OLD_CORE, parts)
    csv = "id,SMILES\n" + "\n".join(f"{identifier},{smiles}" for identifier in ids)
    batch = good(client.post(project + "/imports", files={"file": ("repair.csv", csv.encode())}))["batch_id"]
    revision, result = save_rules(client, project, batch, [{
        "name": "series", "core": OLD_CORE,
        "assignments": {identifier: parts for identifier in ids},
    }])
    assert result["exact"]
    edited = good(core_edit(client, f"{project}/revisions/{revision}/core", json={
        "group": "series", "replacement": EXTENDED_CORE,
    }))
    wait_job(client, project, edited["job_id"])
    return f"{project}/revisions/{edited['revision_id']}"


def _advisor(monkeypatch, response, prompts=None):
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)

    def complete(prompt, **kwargs):
        if prompts is not None:
            prompts.append(prompt)
        return json.dumps(response), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)


def _repair(**extra):
    return {"group": "series", "ai_assign": True, "review_exceptions": True, **extra}


def _current_group(client, path):
    return good(client.get(path))["revision"]["data"]["groups"][0]


def test_preview_redacts_structures_and_ids_and_does_not_change_draft(project_client, monkeypatch):
    client, project = project_client
    path = _optional_bond_case(client, project)
    before = _current_group(client, path)
    prompts = []
    _advisor(monkeypatch, {"choices": {"F1": 1}}, prompts)

    response = good(client.post(path + "/linked-r-splits", json=_repair()))

    prompt = prompts[0]
    assert '"batch_diagnostics"' in prompt and '"diagnostics"' in prompt
    assert OLD_CORE not in prompt and EXTENDED_CORE not in prompt
    assert "private-A" not in prompt and "private-B" not in prompt
    assert "Oc1ccc(CF)cc1" not in prompt
    preview = response["repair_preview"]
    assert {"before", "after", "total", "remaining", "protected", "selected", "can_apply",
            "reason", "status", "extra_count", "scope_complete"} <= preview.keys()
    assert _current_group(client, path) == before


def test_opted_in_prompt_includes_core_and_canonical_smiles_but_no_ids(project_client, monkeypatch):
    client, project = project_client
    path = _optional_bond_case(client, project)
    prompts = []
    _advisor(monkeypatch, {"choices": {"F1": 1}}, prompts)

    good(client.post(path + "/linked-r-splits", json=_repair(include_repair_structures=True)))

    assert EXTENDED_CORE in prompts[0]
    assert "Oc1ccc(CF)cc1" in prompts[0]
    assert "private-A" not in prompts[0] and "private-B" not in prompts[0]


def test_partial_request_checks_other_unsaved_rows_only_locally(project_client, monkeypatch):
    client, project = project_client
    path = _optional_bond_case(client, project)
    endpoint = path + "/linked-r-splits"
    saved = _current_group(client, path)
    prompts = []
    _advisor(monkeypatch, {"choices": {"F1": 1}}, prompts)
    complete = good(client.post(endpoint, json=_repair()))
    requested = {"private-A": saved["assignments"]["private-A"]}
    local = {"private-B": complete["assignments"]["private-B"]}

    def ask(other):
        return client.post(endpoint, json=_repair(assignments=requested, local_assignments=other))

    partial = good(ask(local))
    assert set(partial["assignments"]) == {"private-A"}
    assert partial["repair_preview"]["can_apply"] and partial["repair_preview"]["after"] == 2
    blocked = good(ask({"private-B": ["R3=private-local-only"]}))
    assert not blocked["repair_preview"]["can_apply"]
    assert prompts[-1] == prompts[-2] and "private-local-only" not in prompts[-1]
    assert ask(requested).status_code in {400, 409, 422}
    assert ask({"outside": local["private-B"]}).status_code in {400, 409, 422}
    assert len(prompts) == 3 and _current_group(client, path) == saved


def test_save_repair_persists_only_after_explicit_confirmation(project_client, monkeypatch):
    client, project = project_client
    path = _optional_bond_case(client, project)
    _advisor(monkeypatch, {"choices": {"F1": 1}})
    advised = good(client.post(path + "/linked-r-splits", json=_repair()))
    preview = advised["repair_preview"]
    assert preview["can_apply"] and preview["selected"] > 0
    original = _current_group(client, path)
    assert original["assignments"] != advised["assignments"]
    candidate = {**original, "assignments": {**original["assignments"], **advised["assignments"]}}

    saved = client.post(path + "/linked-r-splits/save-repair", json={
        "group": candidate, "repair_ids": list(advised["assignments"]),
    })

    assert saved.status_code == 202, saved.text
    outcome = wait_job(client, project, good(saved)["job_id"])
    assert outcome["exact"] and set(outcome["verified_ids"]) == {"private-A", "private-B"}
    assert client.post(path + "/linked-r-splits/save-repair", json={
        "group": candidate, "repair_ids": list(advised["assignments"]),
    }).status_code == 409


def test_save_repair_rejects_fake_id_and_wrong_cut_without_version_change(project_client, monkeypatch):
    client, project = project_client
    path = _optional_bond_case(client, project)
    _advisor(monkeypatch, {"choices": {"F1": 1}})
    advised = good(client.post(path + "/linked-r-splits", json=_repair()))
    original = _current_group(client, path)
    candidate = {**original, "assignments": {**original["assignments"], **advised["assignments"]}}
    head = good(client.get(project))["project"]["head_id"]

    fake = client.post(path + "/linked-r-splits/save-repair", json={
        "group": candidate, "repair_ids": ["invented-id"],
    })
    assert fake.status_code in {400, 409}
    wrong_group = {**candidate, "assignments": {**candidate["assignments"],
                                                   "private-A": ["R3=bad[*:1]"]}}
    wrong = client.post(path + "/linked-r-splits/save-repair", json={
        "group": wrong_group, "repair_ids": ["private-A"],
    })
    assert wrong.status_code in {400, 409, 422}
    assert good(client.get(project))["project"]["head_id"] == head
    assert _current_group(client, path) == original


def test_save_repair_rejects_changed_core_without_version_change(project_client, monkeypatch):
    client, project = project_client
    path = _optional_bond_case(client, project)
    _advisor(monkeypatch, {"choices": {"F1": 1}})
    advised = good(client.post(path + "/linked-r-splits", json=_repair()))
    original = _current_group(client, path)
    changed = {**original, "core": "Oc1ccccc1",
               "assignments": {**original["assignments"], **advised["assignments"]}}
    head = good(client.get(project))["project"]["head_id"]

    response = client.post(path + "/linked-r-splits/save-repair", json={
        "group": changed, "repair_ids": list(advised["assignments"]),
    })

    assert response.status_code in {400, 409, 422}
    assert good(client.get(project))["project"]["head_id"] == head
    assert _current_group(client, path) == original


def test_two_independently_ambiguous_segments_are_not_auto_completed(project_client, monkeypatch):
    client, project = project_client
    old = "Fc1nc([*:3])ccc1[*:8]"
    new = "Fc1nc([*:3][*:9])ccc1[*:8][*:12]"
    assignments = {"private-A": ["CCO[*:3]", "CCO[*:8]"]}
    smiles = rebuild(old, assignments["private-A"])
    batch = good(client.post(project + "/imports", files={"file": (
        "forest.csv", f"id,SMILES\nprivate-A,{smiles}\n".encode(),
    )}))["batch_id"]
    revision, _ = save_rules(client, project, batch, [{"name": "series", "core": old,
                                                       "assignments": assignments}])
    edited = good(core_edit(client, f"{project}/revisions/{revision}/core", json={
        "group": "series", "replacement": new,
    }))
    wait_job(client, project, edited["job_id"])
    path = f"{project}/revisions/{edited['revision_id']}"
    _advisor(monkeypatch, {"choices": {"F1": 1, "F2": 1}})

    response = good(client.post(path + "/linked-r-splits", json=_repair()))

    assert not response["repair_preview"]["can_apply"]
    assert response["repair_preview"]["remaining"] > 0
    assert not response["assignments"]
    assert _current_group(client, path)["assignments"] == assignments

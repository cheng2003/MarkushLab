"""Stage 1 editing: combined structural, scope and two-phase save checks."""
from stage1_test_actions import core_edit
import io

import pytest
from docx import Document

from markush.chemistry import rebuild
from markush.export import stage1_claim_body, stage1_draft
from test_stage_01 import project_client, save_rules
from test_workflow import good, wait_job


def start(project_client, group):
    client, project = project_client
    csv = "id,SMILES\n" + "".join(
        f"{key},{rebuild(group['core'], parts, x_sites=group.get('x_sites', 0), atom_choices=group.get('atom_choices'))}\n"
        for key, parts in group["assignments"].items())
    batch = good(client.post(project + "/imports", files={"file": ("fixture.csv", csv.encode(), "text/csv")}))["batch_id"]
    rev, outcome = save_rules(client, project, batch, [group])
    assert len(outcome['verified_ids']) == len(group['assignments'])
    return client, project, f"{project}/revisions/{rev}/core"


def bridge():
    return dict(name="G", core="CN(CC[*:2])C([*:11])[*:12]", assignments={
        "a": ["[*:2]NC[*:11]", "[H][*:12]"], "b": ["[*:2]OC[*:12]", "[H][*:11]"]})


def test_new_x_port_roundtrip_and_scope(project_client):
    group = dict(name="G", core="Fc1cc[cH:1]cc1", x_sites=1, atom_choices={"X1": ["C", "N"]},
                 assignments={"a": ["X1=N"], "b": ["X1=C"]})
    client, project, path = start(project_client, group)
    edit = {"group": "G", "replacement": "Fc1cc[c:1]([*:8])cc1"}
    plan = good(client.post(path + "/preview", json=edit))
    assert plan["strict"]["after"] == 2 and not plan["strict"]["lost"]
    assert plan["strict"]["scope_covered"] == 2
    saved = good(client.post(path + "/apply", json={"preview_id": plan["preview_id"], "choice": "strict"}))
    result = wait_job(client, project, saved["job_id"])
    assert result["draft_scope"]["covered_ids"] == ["a", "b"]
    assert result["draft_scope"]["complete"]
    detail = good(client.get(f"{project}/revisions/{saved['revision_id']}"))
    rows = detail["revision"]["data"]["groups"][0]["assignments"]
    assert "[*:8]" in rows["a"] and "[H][*:8]" in rows["b"]
    assert detail["stage1_draft"]["text_audit"]["ok"]


def test_all_removed_bridge_references_are_audited():
    group = dict(bridge(), core="CNCC[*:2]", combinations=None)
    group["assignments"] = {"a": ["[*:2]NC[*:11]"], "b": ["[*:2]OC[*:12]"]}
    rules = {"groups": [group], "claims": [{"id": "C1"}]}
    content = stage1_claim_body(rules, stage1_draft(rules))
    issues = " ".join(content["text_audit"]["issues"])
    assert "R11" in issues and "R12" in issues


def test_bridge_is_an_alternative_not_an_implicit_edit(project_client):
    client, project, path = start(project_client, bridge())
    edit = {"group": "G", "replacement": "CNCC[*:2]"}
    before = good(client.get(project))["project"]["head_id"]
    plan = good(client.post(path+"/preview", json=edit))
    assert plan["strict"]["after"] == 0 and plan["strict"]["before"] == 2
    assert plan["strict"]["requires_confirmation"]
    assert plan["alternative"]["after"] == 2
    assert plan["alternative"]["core"] != plan["strict"]["core"]
    action = {"preview_id": plan["preview_id"], "choice": "alternative"}
    assert client.post(path+"/apply", json=action).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == before
    action["confirmed"] = True
    saved = good(client.post(path+"/apply", json=action))
    assert good(client.post(path+"/apply", json=action)) == saved
    assert client.post(path+"/apply", json={**action, "choice":"strict"}).status_code == 409
    result = wait_job(client, project, saved["job_id"])
    assert len(result["verified_ids"]) == 2
    detail = good(client.get(f"{project}/revisions/{saved['revision_id']}"))
    assert detail["stage1_draft"]["text_audit"]["ok"]


def test_strict_removal_does_not_publish_stale_fragments(project_client):
    client, project, path = start(project_client, bridge())
    edit = {"group": "G", "replacement": "CNCC[*:2]"}
    plan = good(client.post(path+"/preview", json=edit))
    duplicate = good(client.post(path+"/preview", json=edit))
    saved = good(client.post(path+"/apply", json={"preview_id":plan["preview_id"],"choice":"strict","confirmed":True}))
    assert client.post(path+"/apply", json={"preview_id":duplicate["preview_id"],"choice":"strict","confirmed":True}).status_code == 409
    url = f"{project}/revisions/{saved['revision_id']}"
    detail = good(client.get(url))
    group = detail["revision"]["data"]["groups"][0]
    assert set(group["assignments"]) == {"a", "b"}
    assert not any(":11]" in term or ":12]" in term for parts in group["assignments"].values() for term in parts)
    assert not detail["stage1_draft"]["text_audit"]["ok"]
    assert set(group["partial_evidence"]) == {"a", "b"}
    assert len(detail["job"]["result"]["verified_ids"]) == 0
    body = str(detail["stage1_draft"]["body"])
    doc = Document(io.BytesIO(client.get(url+"/word?chemdraw=false").content))
    for site in ("R11", "R12"):
        assert site not in body
        assert not any("连接" in p.text and site in p.text for p in doc.paragraphs)


def test_same_site_set_reassigns_instead_of_reusing_old_numbering(project_client):
    group = dict(name="G",core="[*:1]CCO[*:2]", assignments={"a":["F[*:1]","C[*:2]"]})
    client, project, path = start(project_client, group)
    plan = good(client.post(path+"/preview", json={"group":"G","replacement":"[*:2]CCO[*:1]"}))
    assert plan["strict"]["after"] == 1
    assert plan["strict"]["changed"] == ["a"]


def test_legacy_core_requires_confirmation_and_links_to_preview(project_client):
    client, project, path = start(project_client, bridge())
    before = good(client.get(project))["project"]["head_id"]
    response = client.post(path, json={"group": "G", "replacement": "CNCC[*:2]"})
    assert response.status_code == 409
    plan = response.json()["detail"]
    assert plan["strict"]["lost"] == ["a", "b"]
    assert plan["alternative"]["port"] == 13
    assert good(client.get(project))["project"]["head_id"] == before
    assert client.post(path + "/apply", json={"preview_id": plan["preview_id"], "choice":"strict",
                                               "confirmed": "false"}).status_code == 422


def test_inherited_limits_with_removed_ends_are_not_printed(project_client):
    group = bridge()
    group["combinations"] = list(group["assignments"].values())
    client, project, path = start(project_client, group)
    edit = {"group": "G", "replacement": "CNCC[*:2]"}
    plan = good(client.post(path + "/preview", json=edit))
    saved = good(client.post(path + "/apply", json={"preview_id": plan["preview_id"],
                                                   "choice": "strict", "confirmed": True}))
    detail = good(client.get(project + "/revisions/" + saved["revision_id"]))
    assert detail["revision"]["data"]["groups"][0]["combinations"] == group["combinations"]
    draft = detail["stage1_draft"]
    assert not draft["text_audit"]["ok"]
    for site in ("R11", "R12"):
        assert site in str(draft["text_audit"]["issues"])
        assert site not in str(draft["body"])


def test_changed_x_positions_find_new_values(project_client):
    group = dict(name="G", core="F[c:1]1cc[cH:2]cc1", x_sites=2, atom_choices={"X1":["C","N"],"X2":["C","N"]},
                 assignments={"a":["X1=C", "X2=N"]})
    client, project, path = start(project_client, group)
    edit = {"group":"G", "replacement":"F[c:2]1cc[cH:1]cc1"}
    plan = good(client.post(path+"/preview", json=edit))
    assert plan["strict"]["after"] == 1
    assert plan["strict"]["changed"] == ["a"]


def test_saved_failed_edit_can_retry_prior_cut_or_manually_restore_port(project_client):
    client, project, path = start(project_client, bridge())
    body = {"group":"G", "replacement":"CNCC[*:2]"}
    saved = good(core_edit(client, path, json=body))
    path = f"{project}/revisions/{saved['revision_id']}/core"
    report = good(client.post(path + "/preview", json={**body, "retry_saved":True}))
    assert report["strict"]["history"] and report["strict"]["before"] == 0
    assert report["alternative"]["after"] == 2
    assert good(client.get(project))["project"]["head_id"] == saved["revision_id"]
    assert client.post(path + "/apply", json={"preview_id":report["preview_id"],
                                               "choice":"strict","confirmed":True}).status_code == 409
    manual = good(client.post(path + "/preview", json={**body, "replacement":report["alternative"]["core"]}))
    assert manual["strict"]["history"] and manual["strict"]["after"] == 2
    assert manual["strict"]["requires_confirmation"]


def test_invalid_absence_is_not_hydrogen_or_an_arbitrary_empty_site():
    choices = {"X1":["C","N"]}
    with pytest.raises(ValueError):
        rebuild("Fc1cc[c:1]([*:8])cc1", ["X1=C","[*:8]"], x_sites=1, atom_choices=choices)
    with pytest.raises(ValueError):
        rebuild("Fc1cc[c:1]([*:8])cc1", ["X1=N"], x_sites=1, atom_choices=choices)
    with pytest.raises(ValueError):
        rebuild("Fc1cc[c:1]([*:8])cc1", ["X1=N","[*:8]","[*:8]"], x_sites=1, atom_choices=choices)


def test_same_preview_submitted_concurrently_creates_one_version(project_client):
    from concurrent.futures import ThreadPoolExecutor

    client, project, path = start(project_client, bridge())
    body = {"group":"G", "replacement":"CNCC[*:2]"}
    report = good(client.post(path+"/preview", json=body))
    action = {"preview_id":report["preview_id"], "choice":"alternative", "confirmed":True}
    prior = good(client.get(project))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: good(client.post(path+"/apply", json=action)), range(2)))
    assert first == second
    after = good(client.get(project))
    assert after["project"]["head_id"] == first["revision_id"]
    assert len(after["versions"]) == len(prior["versions"]) + 1


def test_preview_expires_and_cannot_change_source(project_client, monkeypatch):
    from markush import routes

    client, project, path = start(project_client, bridge())
    before = good(client.get(project))["project"]["head_id"]
    plan = good(client.post(path+"/preview", json={"group":"G", "replacement":"CNCC[*:2]"}))
    action = {"preview_id":plan["preview_id"], "choice":"alternative", "confirmed":True}
    assert client.post(path+"/apply?assisted=true", json=action).status_code == 409
    elapsed = routes.monotonic() + 901
    monkeypatch.setattr(routes, "monotonic", lambda: elapsed)
    assert client.post(path+"/apply", json=action).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == before

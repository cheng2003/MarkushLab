"""Same row, same drawing and different ways of saving it. Synthetic temporary stores only."""
from copy import deepcopy

import pytest

from markush.chemistry import rebuild
from markush.site_mapping import site_map
from markush.stage1_changes import edit_alignment
from tests.support.stage1_drawing import setup, start, save
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import good, wait_job


@pytest.mark.parametrize("csv,before,after,ambiguous", [
    (b"A,Fc1cccc(Cl)c1F\nB,Fc1cccc(Br)c1F\n",
     "Fc1c([*:1])c([*:2])ccc1", "[*:1]c1c(F)c([*:2])ccc1", True),
    (b"A,N#Cc1ccc(F)c(F)c1Cl\nB,N#Cc1ccc(F)c(F)c1Br\n",
     "N#Cc1c([*:2])c([*:1])c(F)cc1", "N#Cc1c([*:2])c(F)c([*:1])cc1", False),
])
def test_moved_anchor_requires_consent_even_when_every_term_rebuilds(project_client, csv, before, after, ambiguous):
    client, root, _, path = setup(project_client, b"id,SMILES\n" + csv)
    body, first = start(client, root, path, core=before)
    assert first["auto_ids"] == ["A", "B"]
    parent = save(client, path, body)
    url = root + "/revisions/" + parent
    rules = good(client.get(url))["revision"]["data"]
    old, = rules["groups"]
    edit = {"group": old["name"], "replacement": after}
    _, drawing = start(client, root, path, parent, core=after)
    assert site_map(old, drawing) is None
    if ambiguous:
        assert not drawing["auto_ids"]
        assert {key: len(f["options"]) for f in drawing["families"] for key in f["ids"]} == {"A": 2, "B": 2}
    else:
        assert drawing["auto_ids"] == ["A", "B"]
    preview = good(client.post(url + "/core/preview", json=edit))
    strict = preview["strict"]
    assert strict["after"] == strict["before"] == 2
    assert strict["requires_confirmation"]
    assert strict["anchor_review_ids"] == ["A", "B"]
    assert strict["ambiguous_ids"] == (["A", "B"] if ambiguous else [])
    assert not strict["changed"]  # literal term changes and position changes are separate
    assert any("位置" in risk for risk in strict["risks"])
    if ambiguous:
        assert any("多种" in risk for risk in strict["risks"])
        assert {entry["id"] for entry in strict["anchor_examples"]} == {"A", "B"}
        for entry in strict["anchor_examples"]:
            assert entry["proposed"] == old["assignments"][entry["id"]]
            assert sorted(entry["proposed"]) != sorted(entry["alternative"])
            assert rebuild(after, entry["alternative"]) == rebuild(after, entry["proposed"])
    else:
        assert strict["anchor_moved_ids"] == ["A", "B"]
    token = dict(preview_id=preview["preview_id"], choice="strict")
    assert client.post(url + "/core/apply", json=token).status_code == 409
    assert client.post(url + "/core", json=edit).status_code == 409
    old["core"] = after
    form = client.post(root + "/revisions", json=dict(rules, parent_id=parent))
    assert form.status_code == 409
    for field in ("anchor_review_ids", "ambiguous_ids", "anchor_unverified_ids"):
        assert form.json()["detail"]["strict"][field] == strict[field]
    assert good(client.get(root))["project"]["head_id"] == parent
    saved = good(client.post(url + "/core/apply", json=dict(token, confirmed=True)))
    assert wait_job(client, root, saved["job_id"])["verified_ids"] == ["A", "B"]


def test_search_limit_and_hard_lock_cannot_be_silently_approved(project_client, monkeypatch):
    from markush import stage1_candidates

    client, root, _, path = setup(project_client, b"id,SMILES\nA,Fc1cccc(Cl)c1F\nB,Fc1cccc(Br)c1F\n")
    body, _ = start(client, root, path, core="Fc1c([*:1])c([*:2])ccc1")
    parent = save(client, path, body)
    url = root + "/revisions/" + parent
    group, = good(client.get(url))["revision"]["data"]["groups"]
    edit = dict(group=group["name"], replacement="[*:1]c1c(F)c([*:2])ccc1")
    # Tighten only the search budget to exercise the actual exhaustion path.
    monkeypatch.setattr(stage1_candidates, "MAX_ROW_CHOICES", 1)
    plan = good(client.post(url + "/core/preview", json=edit))
    assert plan["strict"]["anchor_unverified_ids"] == ["A", "B"]
    assert not plan["strict"]["anchor_examples"] and not plan["strict"]["ambiguous_ids"]
    assert client.post(url + "/core/apply", json=dict(preview_id=plan["preview_id"], choice="strict")).status_code == 409
    locked = good(client.post(url + "/assignment-decisions", json=dict(action="lock", lines=[2])))
    url = root + "/revisions/" + locked["revision_id"]
    plan = good(client.post(url + "/core/preview", json=edit))
    assert any("锁定" in reason and "A" in reason for reason in plan["strict"]["blocked_reasons"])
    assert client.post(url + "/core/apply", json=dict(
        preview_id=plan["preview_id"], choice="strict", confirmed=True)).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == locked["revision_id"]


def test_pure_port_renumbering_reproves_reference_in_both_directions(project_client):
    csv = (b"id,SMILES\nA,N#Cc1ccc(Oc2ccccn2)cc1\nB,N#Cc1ccc(COc2ccccn2)cc1\n"
           b"C,N#Cc1ccc(CCOc2ccccn2)cc1\n")
    client, root, batch, _ = setup(project_client, csv)
    rows = good(client.get(root + "/batches/" + batch))["records"]
    groups = [dict(name=r["id"], core=r["key"], assignments={r["id"]: []}) for r in rows]
    rev, _ = save_rules(client, root, batch, groups)
    route = f"{root}/revisions/{rev}/total-formula"
    wait_job(client, root, good(client.post(route))["job_id"])
    rev = good(client.post(route + "/save"))["revision_id"]
    url = root + "/revisions/" + rev
    view = good(client.get(url))
    original = view["revision"]["data"]
    group, = original["groups"]
    reference = view["job"]["result"]["alignment"]
    assert reference["status"] == "consistent"
    renamed = group["core"].replace("[*:1]", "[*:42]")
    assert renamed != group["core"]
    plan = good(client.post(url + "/core/preview", json={"group": group["name"], "replacement": renamed}))
    assert plan["strict"]["checks"]["reference"]
    assert not plan["strict"]["requires_confirmation"]
    saved = good(client.post(url + "/core/apply", json=dict(preview_id=plan["preview_id"], choice="strict")))
    result = wait_job(client, root, saved["job_id"])
    assert result["validation"]["status"] == "verified" and result["alignment"] == reference
    old = good(client.get(root + "/revisions/" + saved["revision_id"]))["revision"]["data"]
    assert site_map(group, old["groups"][0])[1] == 42
    changed = deepcopy(old)
    changed["groups"][0]["assignments"]["A"] = old["groups"][0]["assignments"]["B"]
    prior = view["job"]["result"]
    assert edit_alignment(original, changed, prior)["status"] == "unchecked"
    assert edit_alignment(original, dict(old, batch_id="other"), prior)["status"] == "unchecked"
    flagged = dict(prior, alignment=dict(reference, review_ids=["B"]))
    warning = edit_alignment(original, old, flagged)
    assert warning["status"] == "unchecked" and warning["review_ids"] == ["B"]
    old["groups"][0]["core"] = group["core"]
    restored = good(client.post(root + "/revisions", json=dict(old, parent_id=saved["revision_id"])))
    result = wait_job(client, root, restored["job_id"])
    assert result["alignment"] == reference and result["validation"]["status"] == "verified"
    assert good(client.get(root + "/revisions/" + restored["revision_id"]))["revision"]["data"]["groups"] == [group]

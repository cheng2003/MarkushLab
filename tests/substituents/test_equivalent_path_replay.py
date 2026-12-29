"""Synthetic provided-formula round trips across the equivalent-path cache boundary."""

from functools import partial

import pytest

from markush.api.formulas import drawing
from markush.chem.input_chirality import apply_centers
from markush.chemistry import identity, molecule, rebuild_molecule
from tests.support import workspace_v2
from tests.support.fragment_choices_api import commit
from tests.support.stage_01 import save_rules
from tests.support.workspace_v2 import post, upload, wait

lab = workspace_v2.lab
BRIDGE = "FC1[C1-C3]C(Br)CC1"
RING = "FC1CCC([*:9]C#N)CC1"


def _draw(client, root, path, core, head):
    job = post(client, path, json=dict(core=core, expected_head=head))["job_id"]
    return dict(job_id=job, expected_head=head), wait(client, root + "/jobs/" + job)


def _save(lab, core, target):
    client, root, _ = lab
    batch = upload(client, root, f"ID,SMILES\n007,{target}\n").json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"
    body, trial = _draw(client, root, path, core, None)
    assert trial["equivalent_path_ids"] == trial["auto_ids"] == ["007"]
    assert not trial["pending"] and not trial["families"]
    preview = post(client, path + "/preview", json=body)
    assert not preview["strict"].get("blocked_reasons")
    head = commit(client, path, None, preview)
    return path, head, trial


@pytest.mark.parametrize(
    "core,target",
    [
        (BRIDGE, "F[C@H]1CC[C@@H](Br)CC1"),
        (RING, "F[C@H]1CC[C@@H](OCC#N)CC1"),
    ],
)
def test_reopen_replays_centers_and_keeps_scope_guard(lab, core, target):
    client, root, _ = lab
    _, head, trial = _save(lab, core, target)
    base = root + "/revisions/" + head
    detail = client.get(base).json()
    (group,) = detail["revision"]["data"]["groups"]
    assert group["core"] == trial["core"]
    assert group["assignments"] == trial["auto"]
    outcome = detail["job"]["result"]
    scope = outcome["draft_scope"]
    assert outcome["verified_ids"] == scope["covered_ids"] == ["007"]
    assert not scope["complete"] and any("其他构型" in line for line in scope["review"])
    product = rebuild_molecule(group["core"], group["assignments"]["007"], trace=True)
    proof = outcome["input_chirality"]["007"]
    expected = identity(molecule(target))
    assert identity(product) == proof["base"] != expected
    assert len(proof["centers"]) == 2
    assert identity(apply_centers(product, proof["centers"])) == expected
    (row,) = client.get(base + "/workspace/variables").json()["rows"]
    assert row["rebuilt"]
    if core == RING:
        (cell,) = row["cells"]["0/R9"]
        assert cell["alignment"] == "unique" and set(cell["atoms"]) == {5, 6}, cell
    else:
        (cell,) = row["cells"]["0/R1"]
        assert cell["alignment"] == "unique" and set(cell["atoms"]) == {2, 3}
        assert set(cell["attachments"]) == {1, 4}


@pytest.mark.parametrize("legacy,initial", [(False, False), (True, False), (False, True), (True, True)])
def test_title_change_preserves_draft_algorithm_but_fresh_draw_uses_current(
    lab, monkeypatch, legacy, initial
):
    client, root, _ = lab
    target = "F[C@H]1CC[C@@H](Br)CC1"
    if initial:
        path, head, _ = _save(lab, BRIDGE, target)
    else:
        batch = upload(client, root, f"ID,SMILES\n007,{target}\n").json()["batch_id"]
        path = root + "/batches/" + batch + "/drawing"
        group = dict(name="起始结构", core=target, assignments={"007": []})
        head, _ = save_rules(client, root, batch, [group])
    with monkeypatch.context() as old:
        if legacy:
            old.setattr(drawing, "job_payload", partial(drawing.job_payload, equivalent_paths=False))
        body, trial = _draw(client, root, path, BRIDGE, head)
    draft = dict(body, instruction="保留原稿", individual=[], position="", excluded_ids=[], undo_ids=[])
    token = post(client, path + "/draft", json=draft)["token"]
    rules = client.get(root + "/revisions/" + head).json()["revision"]["data"]
    saved = post(client, root + "/revisions", json=dict(rules, parent_id=head, title="仅修改标题"))
    wait(client, root + "/jobs/" + saved["job_id"])
    new = saved["revision_id"]
    recovered = client.get(path + "/draft").json()
    assert recovered["token"] != token and recovered["draft"]
    rebound = recovered["draft"]["job_id"]
    assert rebound != body["job_id"]
    assert recovered["draft"] == dict(draft, job_id=rebound, expected_head=new)
    assert wait(client, root + "/jobs/" + rebound) == trial
    current, fresh = _draw(client, root, path, BRIDGE, new)
    assert (current["job_id"] != rebound) == legacy
    assert fresh["equivalent_path_ids"] == ["007"]
    if legacy:
        assert trial["pending"][0]["id"] == "007"
        if not initial:
            assert trial["pending"][0]["diagnosis"]["kind"] == "stereo_mapping"
    assert client.get(path + "/draft").json() == recovered


def test_real_scheme_change_does_not_inherit_scratch(lab):
    client, root, _ = lab
    path, head, _ = _save(lab, BRIDGE, "F[C@H]1CC[C@@H](Br)CC1")
    body, _ = _draw(client, root, path, BRIDGE, head)
    draft = dict(body, instruction="保留原稿", individual=[], position="", excluded_ids=[], undo_ids=[])
    post(client, path + "/draft", json=draft)
    rules = client.get(root + "/revisions/" + head).json()["revision"]["data"]
    assert rules.get("scheme") is None
    saved = post(
        client, root + "/revisions", json=dict(rules, parent_id=head, title="另用唯一通式", scheme="unique")
    )
    wait(client, root + "/jobs/" + saved["job_id"])
    assert client.get(path + "/draft").json()["draft"] is None


def test_deferred_cut_can_be_chosen_after_reopening_equivalent_ring(lab):
    from tests.support.workspace_review import apply

    client, root, _ = lab
    data = "ID,SMILES\np0,F[C@H]1CC[C@@H](OCCN)CC1\np1,F[C@H]1CC[C@@H](OCN)CC1\n"
    batch = upload(client, root, data).json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"
    body, trial = _draw(client, root, path, "FC1CCC([*:9]C[*:8])CC1", None)
    assert trial["auto_ids"] == ["p1"]
    (family,) = trial["families"]
    assert family["ids"] == ["p0"] and len(family["options"]) == 2
    head = commit(client, path, None, post(client, path + "/preview", json=body))
    base = root + "/revisions/" + head
    (group,) = client.get(base).json()["revision"]["data"]["groups"]
    assert set(group["assignments"]) == {"p1"}
    url = base + "/workspace/assignments"
    target = dict(line=2, group=group["name"])
    choices = post(client, url, json=target)["choices"]
    assert len(choices) == 2
    pick = dict(**target, action=choices[0]["id"], lines=[2])
    saved = apply(client, base, post(client, url + "/preview", json=pick))
    detail = client.get(root + "/revisions/" + saved).json()
    assert set(detail["job"]["result"]["verified_ids"]) == {"p0", "p1"}
    (after,) = detail["revision"]["data"]["groups"]
    assert after["assignments"]["p1"] == group["assignments"]["p1"]
    assert after["assignments"]["p0"] in [opt["assignments"]["p0"] for opt in family["options"]]

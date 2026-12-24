"""Synthetic offline regressions for group and cross-group cut transfer scopes."""
from tests.support.workspace_v2 import lab, post, upload, wait


def _save_revision(client, root, *, third=False):
    rows = [
        ("S1", "CCCOc1ccc(F)cc1"),
        ("S2", "CCCOc1ccc(Cl)cc1"),
        ("S3", "CCCOc1ccc(Br)cc1"),
        ("S4", "CCOc1ccc(F)cc1"),
    ]
    batch = upload(client, root, "ID,SMILES\n" + "".join(f"{i},{s}\n" for i, s in rows)).json()["batch_id"]
    groups = [
        {"name": "氟系列", "core": "[*:1]Oc1ccc(F)cc1", "assignments": {"S1": ["CCC[*:1]"], "S4": ["CC[*:1]"]}},
        {"name": "氯系列", "core": "[*:1]Oc1ccc(Cl)cc1", "assignments": {"S2": ["CCC[*:1]"]}},
    ]
    if third:
        groups.append({"name": "溴系列", "core": "[*:2]Oc1ccc(Br)cc1", "assignments": {"S3": ["CCC[*:2]"]}})
    saved = post(client, root + "/revisions", json={"batch_id": batch, "stage": 1, "scheme": "grouped",
                "title": "合成切口范围", "groups": groups})
    wait(client, root + "/jobs/" + saved["job_id"])
    base = root + "/revisions/" + saved["revision_id"]
    return base


def _preview(client, base, *, scope="group", line=2, group="氟系列", slot="R1"):
    catalog = post(client, base + "/workspace/cuts", json={"line": line, "group": group, "slot": slot})
    bond = catalog["choices"][0]["bond"]
    return post(client, base + "/workspace/cuts/preview", json={
        "line": line, "group": group, "slot": slot, "bond": bond, "scope": scope,
        "basis": catalog["basis"],
    })


def test_group_scope_only_changes_the_selected_group_and_cancel_is_read_only(lab):
    client, root, _ = lab
    base = _save_revision(client, root)
    before = client.get(base).json()["revision"]["data"]
    preview = _preview(client, base, scope="group")
    assert {item["id"] for item in preview["changes"]} == {"S1", "S4"}
    assert all(item["group"] == "氟系列" for item in preview["changes"])
    assert client.get(root).json()["project"]["head_id"] == base.rsplit("/", 1)[-1]
    assert client.post(root + "/previews/discard", json={"preview_id": preview["preview_id"]}).is_success
    assert client.get(base).json()["revision"]["data"] == before


def test_all_scope_checks_same_named_slots_across_groups_and_respects_locks_and_names(lab):
    client, root, _ = lab
    base = _save_revision(client, root, third=True)
    locked = post(client, base + "/assignment-decisions", json={"action": "lock", "lines": [3]})
    base = root + "/revisions/" + locked["revision_id"]
    preview = _preview(client, base, scope="all")
    changed = {(item["group"], item["id"]) for item in preview["changes"]}
    assert ("氟系列", "S1") in changed
    skipped = {(item.get("group"), item["id"]): item["reason"] for item in preview["skipped"]}
    assert ("氯系列", "S2") in skipped and "锁定" in skipped[("氯系列", "S2")]
    assert ("溴系列", "S3") in skipped and "同名变量" in skipped[("溴系列", "S3")]
    assert preview["applied"] and {item["name"] for item in preview["applied"]} == {"氟系列"}


def test_all_scope_skips_differently_named_slot_and_commit_expires_preview_then_restore(lab):
    client, root, _ = lab
    base = _save_revision(client, root, third=True)
    preview = _preview(client, base, scope="all")
    skipped = {(item["group"], item["id"]) for item in preview["skipped"]}
    assert ("溴系列", "S3") in skipped
    assert any("同名变量" in item["reason"] for item in preview["skipped"] if item["group"] == "溴系列")
    assert any(item.get("group") == "氯系列" and item["id"] == "S2" for item in preview["changes"])
    second = _preview(client, base, scope="all", line=5)
    committed = post(client, base + "/changes/apply", json={
        "preview_id": preview["preview_id"], "choice": "strict", "confirmed": True,
    })
    new_id = committed["revision_id"]
    assert new_id != base.rsplit("/", 1)[-1]
    assert client.post(base + "/changes/apply", json={
        "preview_id": second["preview_id"], "choice": "strict", "confirmed": True,
    }).status_code == 409
    restored = post(client, base + "/restore?expected_head=" + new_id, json={})
    wait(client, root + "/jobs/" + restored["job_id"])
    assert restored["revision_id"] not in {new_id, base.rsplit("/", 1)[-1]}

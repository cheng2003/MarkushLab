"""Regression checks for revision-bound manuscript exports; synthetic data only."""
from io import BytesIO

from docx import Document

from tests.support.workspace_review import apply, save_first
from tests.support.workspace_v2 import lab, post, wait


def _claim(view):
    return next(block for block in view["blocks"] if block["section"] == "definition")


def _word_text(response):
    assert response.status_code == 200, response.text[:200]
    return "\n".join(p.text for p in Document(BytesIO(response.content)).paragraphs)


def _restore_after_rename(client, root, v1):
    rename = post(client, v1 + "/workspace/variables/rename",
                  json=dict(group="手绘通式 1", slot="R1", label="Ra"))
    v2id = apply(client, v1, rename)
    v2 = root + "/revisions/" + v2id
    v2_url = v2 + "/workspace/manuscript"
    v2_view = client.get(v2_url).json()
    claim = _claim(v2_view)
    post(client, v2_url + "/edit", json=dict(
        digest=v2_view["digest"], key=claim["key"], action="write", text="乙稿" + claim["system"]))
    restored = post(client, root + "/revisions/" + v1.rsplit("/", 1)[-1] + "/restore?expected_head=" + v2id)
    wait(client, root + "/jobs/" + restored["job_id"])
    return root + "/revisions/" + restored["revision_id"]


def test_restore_recovers_v1_manuscript_and_empty_draft(lab):
    client, root, _ = lab
    text = "ID,SMILES\n001,COc1ccc(F)cc1\n002,CCOc1ccc(F)cc1\n"

    v1 = save_first(client, root, text)
    url = v1 + "/workspace/manuscript"
    view = client.get(url).json()
    claim = _claim(view)
    v1_saved = post(client, url + "/edit", json=dict(
        digest=view["digest"], key=claim["key"], action="write", text="甲稿" + claim["text"]))
    legacy = _word_text(client.get(v1 + "/word"))
    system_only = _word_text(client.get(v1 + "/word?system_only=true"))
    assert "甲稿" in legacy and "甲稿" not in system_only
    v1_view = client.get(url).json()
    manuscript_word = client.post(url + "/word", json=dict(
        digest=v1_view["digest"], sections=["definition"], variables=[]))
    assert "甲稿" in _word_text(manuscript_word)

    v3 = _restore_after_rename(client, root, v1)
    restored_claim = _claim(client.get(v3 + "/workspace/manuscript").json())
    assert restored_claim["text"].startswith("甲稿")

    root2 = "/api/projects/" + post(client, "/api/projects", json={"name": "Empty manuscript"})["id"]
    v1_empty = save_first(client, root2, text)
    v1_empty_url = v1_empty + "/workspace/manuscript"
    empty_view = client.get(v1_empty_url).json()
    original_system = _claim(empty_view)["system"]
    v3_empty = _restore_after_rename(client, root2, v1_empty)
    restored_empty_view = client.get(v3_empty + "/workspace/manuscript").json()
    restored_empty = _claim(restored_empty_view)
    assert restored_empty["text"] == original_system
    assert not restored_empty.get("manual")

    # Retain saved responses and digests in the test flow to exercise committed edits.
    assert v1_saved["digest"]


def test_manual_maximum_scope_and_audit_only_selection_are_checked(lab):
    client, root, _ = lab
    base = save_first(client, root, "ID,SMILES\n001,COc1ccc(F)cc1\n002,CCOc1ccc(F)cc1\n")
    url = base + "/workspace/manuscript"
    view = client.get(url).json()
    maximum = next(block for block in view["blocks"] if block["section"] == "maximum")
    changed = post(client, url + "/edit", json=dict(
        digest=view["digest"], key=maximum["key"], action="write", text="其中，R1仅为乙基。"))
    assert changed["check"]["final"]["confirmed"] == 0
    assert "甲基" in changed["rows"][0]["wording"] and "乙基" in changed["rows"][0]["wording"]
    assert changed["rows"][1]["wording"] == "正文需人工复核"
    response = client.post(url + "/word", json=dict(
        digest=changed["digest"], sections=["audit"], variables=[]))
    assert response.status_code >= 400


def test_word_export_rejects_forged_variable_matrix(lab):
    import pytest
    from markush.workspace_review import Selection, variable_word

    client, root, _ = lab
    base = save_first(client, root, "ID,SMILES\n001,COc1ccc(F)cc1\n002,CCOc1ccc(F)cc1\n")
    url = base + "/workspace/manuscript"
    view = client.get(url).json()
    column = view["variables"][0]
    forged = [
        {**column, "values": column["values"][:-1]},
        {**column, "values": [{**column["values"][0], "value": "CC", "text": "CC"}, *column["values"][1:]]},
        {**column, "values": [{**column["values"][0], "display": "甲基改写"}, *column["values"][1:]]},
        {**column, "values": [{**column["values"][0], "direction": "方向被改写"}, *column["values"][1:]]},
        {**column, "label": "Rb"},
    ]
    for altered in forged:
        with pytest.raises(ValueError):
            variable_word({**view, "variables": [altered]}, Selection(digest=view["digest"], variables=[column["key"]]))

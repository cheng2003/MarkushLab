"""Isolated, synthetic workspace tests. No model configuration is required."""
import secrets
import time

import pytest
from fastapi.testclient import TestClient

from markush.app import create_app
from tests.support import workspace_v2
from tests.support.workspace_v2 import HEADERS, TABLE, post, upload, wait


lab = workspace_v2.lab


def test_validate_preserves_input_without_queue_or_overwriting(lab):
    client, root, _ = lab
    assert client.get("/api/me").json()["workspace_v2"]
    assert upload(client, root, query="?start=validate_only&auto_draft=true").status_code == 409
    imported = upload(client, root, TABLE+"012,COc1ccc(F)cc1\n013,not_a_molecule\n").json()
    assert imported["job_id"] is None
    assert upload(client, root).status_code == 409
    state = client.get(root+"/workspace").json()
    assert state["batch"]["id"] == imported["batch_id"]
    assert (len(state["batch"]["records"]), state["batch"]["valid"], state["batch"]["unique"]) == (5, 4, 3)
    assert not client.get(root).json()["jobs"]
    assert not state["project"]["head_id"]


def test_recoverable_canvas_is_private_ordered_and_never_runs_a_trial(lab):
    from rdkit import Chem
    from uuid import uuid4

    client, root, key = lab
    batch = upload(client, root).json()["batch_id"]
    url = root+"/batches/"+batch+"/workspace/canvases"
    data = dict(expected_head=None, editor=str(uuid4()), sequence=2, choices={}, pins=[],
                molfile=Chem.MolToMolBlock(Chem.MolFromSmiles("[*:1]Oc1ccc(F)cc1"), forceV3000=True))
    assert client.put(url, json=data).is_success
    assert client.put(url, json={**data, "sequence": 1}).status_code == 409
    assert client.put(url, json={**data, "expected_head": "stale"}).status_code == 409
    assert client.put(url, json={**data, "sequence": 3, "molfile": "invalid"}).status_code == 400
    items = client.get(url).json()
    assert len(items) == 1 and items[0]["group"]["core"] and not items[0]["stale"]
    assert client.put(root+"/members", json=dict(username="peer", role="editor")).is_success
    post(client, "/api/login", json=dict(username="peer", password=key))
    assert client.get(url).json() == []
    for _ in range(6):
        assert client.put(url, json={**data, "editor": str(uuid4())}).is_success
    assert len(client.get(url).json()) == 5
    for mode in ("auto", "representative"):
        editor = str(uuid4())
        assert client.put(url, json={**data, "mode":mode, "editor":editor}).is_success
        assert client.put(url, json={**data, "editor":editor, "sequence":3}).status_code == 409
        assert [r["editor"] for r in client.get(url+"?mode="+mode).json()] == [editor]
    assert len(client.get(url+"?mode=provided").json()) == 5
    assert len(client.get(url).json()) == 7
    assert client.get(url+"?mode=other").status_code == 422
    post(client, "/api/login", json=dict(username="writer", password=key))
    assert client.get(url).json() == items
    assert not client.get(root).json()["jobs"] and not client.get(root).json()["versions"]


def test_cursor_is_personal_and_rejects_stale_writes(lab):
    client, root, key = lab
    batch = upload(client, root).json()["batch_id"]
    url = root+"/batches/"+batch+"/workspace/cursor"
    pos = dict(mode="representative", step="design", line=2, generation=0, expected_head=None)
    assert client.put(url, json={**pos, "line": 100}).status_code == 422
    assert client.put(url, json=pos).json()["generation"] == 1
    assert client.put(url, json=pos).status_code == 409
    assert client.get(root+"/workspace").json()["cursor"]["mode"] == "representative"
    post(client, "/api/login", json=dict(username="peer", password=key))
    assert client.get(root+"/workspace").status_code == 404
    assert client.put(url, json=pos).status_code == 404
    post(client, "/api/login", json=dict(username="writer", password=key))
    assert client.put(root+"/members", json=dict(username="peer", role="editor")).is_success
    post(client, "/api/login", json=dict(username="peer", password=key))
    assert client.get(root+"/workspace").json()["cursor"]["generation"] == 0
    assert client.put(url, json={**pos, "mode": "auto"}).is_success
    assert not client.get(root).json()["versions"]


def test_manual_first_real_match_and_saved_head_is_protected(lab):
    client, root, _ = lab
    base = root+"/batches/"+upload(client, root).json()["batch_id"]
    drawing = base+"/drawing"
    trial = post(client, drawing, json=dict(core="[*:1]Oc1ccc(F)cc1", expected_head=None))
    wait(client, root+"/jobs/"+trial["job_id"])
    plan = post(client, drawing+"/preview", json=dict(expected_head=None, job_id=trial["job_id"]))
    assert plan["strict"]["drawing_summary"]["verified"] == 3
    assert client.get(root+"/workspace").json()["project"]["head_id"] is None
    confirmation = dict(preview_id=plan["preview_id"], expected_head=None, confirmed=True)
    saved = post(client, drawing+"/apply", json=confirmation)
    assert post(client, drawing+"/apply", json=confirmation) == saved
    assert client.get(root+"/revisions/"+saved["revision_id"]).json()["total_formula_job"] is None
    job = post(client, base+"/design-runs")
    wait(client, root+"/jobs/"+job["job_id"])
    assert client.post(base+"/design-runs/adopt", json={**job, "confirmed": True}).status_code == 409
    assert client.get(root+"/workspace").json()["project"]["head_id"] == saved["revision_id"]


def test_auto_preview_is_explicit_and_untrusted_payloads_cannot_replace_the_draft(lab):
    client, root, _ = lab
    url = root+"/batches/"+upload(client, root).json()["batch_id"]+"/design-runs"
    job = post(client, url)
    assert post(client, url) == job
    wait(client, root+"/jobs/"+job["job_id"])
    state = client.get(root+"/workspace").json()
    assert not state["project"]["head_id"] and state["design"]["result"]["candidates"]
    assert not client.get(root).json()["versions"]
    assert [j["kind"] for j in client.get(root).json()["jobs"]] == ["scaffolds"]
    apply = url+"/adopt"
    assert client.post(apply, json={**job, "confirmed": False}).status_code == 409
    assert client.post(apply, json={**job, "confirmed": True, "groups": []}).status_code == 422
    saved = post(client, apply, json={**job, "confirmed": True})
    assert client.post(apply, json={**job, "confirmed": True}).status_code == 409
    coverage = wait(client, root+"/jobs/"+saved["job_id"])
    assert coverage["exact"] and coverage["generated_count"] > 1
    detail = client.get(root).json()
    assert len(detail["versions"]) == 1
    task, = [j for j in detail["jobs"] if j["kind"] == "total_formula"]
    route = root+"/revisions/"+saved["revision_id"]+"/total-formula"
    assert post(client, route)["job_id"] == task["id"]
    wait(client, root+"/jobs/"+task["id"])
    assert client.get(route).json()["job_id"] == task["id"]
    assert client.get(root+"/workspace").json()["project"]["head_id"] == saved["revision_id"]


def test_legacy_import_still_queues_and_old_batch_is_rejected(lab):
    client, root, _ = lab
    batch = upload(client, root).json()["batch_id"]
    old = upload(client, root, query="?auto_draft=true").json()
    wait(client, root+"/jobs/"+old["job_id"])
    assert client.get(root+"/workspace").json()["project"]["head_id"]
    assert client.post(root+"/batches/"+batch+"/design-runs").status_code == 409


def test_146_distinct_inputs_round_trip_without_automatic_generation(lab):
    client, root, _ = lab
    # Two independent alkyl chain lengths on opposite sides of an amide.
    # Each structure has a single phenoxy attachment. No external fixtures.
    text = "ID,SMILES\n" + "".join(
        f"S{i:03d},{'C' * (1+i//13)}C(=O)N{'C' * (1+i%13)}Oc1ccc(F)cc1\n"
        for i in range(146))
    started = time.monotonic()
    batch = upload(client, root, text).json()
    checked = client.get(root+"/workspace").json()
    assert checked["batch"]["unique"] == checked["batch"]["valid"] == 146
    assert not batch["job_id"] and not checked["design"]
    checked_at = time.monotonic()
    path = root+"/batches/"+batch["batch_id"]+"/drawing"
    trial = post(client, path, json={"expected_head": None, "core": "[*:1]Oc1ccc(F)cc1"})
    wait(client, root+"/jobs/"+trial["job_id"])
    matched_at = time.monotonic()
    plan = post(client, path+"/preview", json=dict(expected_head=None, job_id=trial["job_id"]))
    summary = plan["strict"]["drawing_summary"]
    assert summary["verified"] == summary["applied"] == 146 and summary["retained"] == 0
    assert len(summary["rows"]) == 146
    saved = post(client, path+"/apply", json=dict(expected_head=None, preview_id=plan["preview_id"], confirmed=True))
    version = client.get(root+"/revisions/"+saved["revision_id"]).json()
    assert set(version["job"]["result"]["verified_ids"]) == {f"S{i:03d}" for i in range(146)}
    assert not any(j["kind"] != "stage1_draw" and j["kind"] != "coverage" for j in client.get(root).json()["jobs"])
    end = time.monotonic()
    print(f"146 rows: import={checked_at-started:.2f}s match={matched_at-checked_at:.2f}s "
          f"preview+save+read={end-matched_at:.2f}s total={end-started:.2f}s")


@pytest.mark.parametrize("local", ["0", "1"])
def test_accounts_always_have_the_same_workspace(tmp_path, monkeypatch, local):
    monkeypatch.delenv("MARKUSH_WORKSPACE_V2", raising=False)
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", local)
    for name in ("REPRESENTATIVES", "ASSIGNMENTS", "MERGE", "EXAMPLES"):
        monkeypatch.setenv("MARKUSH_WORKSPACE_AGENT_" + name, "0")
    app = create_app(tmp_path / "account", run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        assert client.get("/api/projects/unknown/workspace").status_code == 401
        key = secrets.token_hex(20)
        app.state.store.add_user("writer", key)
        user = post(client, "/api/login", json=dict(username="writer", password=key))
        assert user["workspace_v2"] and user["local_only"] == (local == "1")
        assert user["workspace_agents"] == dict(representatives=False, assignments=False, merge=False, examples=False)
        root = "/api/projects/" + post(client, "/api/projects", json={"name": "one"})["id"]
        batch = upload(client, root).json()
        assert batch["job_id"] is None
        assert client.get(root+"/workspace").json()["batch"]["id"] == batch["batch_id"]


def test_integration_session_does_not_replace_an_existing_login(tmp_path):
    app = create_app(tmp_path / "account", run_worker=False, session_cookie="markush_integration_session")
    with TestClient(app, headers=HEADERS) as client:
        client.cookies.set("markush_session", "unrelated")
        key = secrets.token_hex(20)
        app.state.store.add_user("writer", key)
        post(client, "/api/login", json=dict(username="writer", password=key))
        assert client.cookies["markush_session"] == "unrelated"
        assert client.cookies["markush_integration_session"]
        assert client.get("/api/me").json()["username"] == "writer"
        assert client.post("/api/logout").is_success
        assert client.get("/api/me").status_code == 401
        assert "markush_integration_session" not in client.cookies
        assert client.cookies["markush_session"] == "unrelated"


def test_reviewed_copy_keeps_locks_and_project_access(lab):
    from tests.support.workspace_review import save_first

    client, root, key = lab
    initial = save_first(client, root)
    assert client.post(initial+"/editable-copy").status_code == 409
    locked = post(client, initial+"/assignment-decisions", json={"action": "lock", "lines": [2]})
    base = root+"/revisions/"+locked["revision_id"]
    post(client, base+"/review", json={"note": "Synthetic review", "acknowledge_differences": True})
    post(client, "/api/login", json=dict(username="peer", password=key))
    for path in [root+"/members", root+"/workspace", base]:
        assert client.get(path).status_code == 404
    assert client.post(base+"/editable-copy").status_code == 404
    post(client, "/api/login", json=dict(username="writer", password=key))
    assert client.put(root+"/members", json={"username": "peer", "role": "editor"}).is_success
    assert {m["username"] for m in client.get(root+"/members").json()} == {"writer", "peer"}
    post(client, "/api/login", json=dict(username="peer", password=key))
    assert client.get(root+"/workspace").json()["project"]["role"] == "editor"
    assert client.get(root+"/members").status_code == 403
    assert client.delete(root).status_code == 403
    copy = post(client, base+"/editable-copy")
    wait(client, root+"/jobs/"+copy["job_id"])
    assert client.post(base+"/editable-copy").status_code == 409
    latest = root+"/revisions/"+copy["revision_id"]
    rev = client.get(latest).json()["revision"]
    assert rev["parent_id"] == locked["revision_id"] and rev["reviewed_at"] is None
    assert client.get(base).json()["revision"]["reviewed_at"]
    assert client.get(latest+"/workspace/variables").json()["rows"][0]["locked"]
    assert client.post(latest+"/review", json={"note": "test"}).status_code == 409
    post(client, latest+"/review", json={"note": "test", "acknowledge_differences": True})
    confirmed = client.get(latest).json()["revision"]
    assert confirmed["reviewed_by"] == client.get("/api/me").json()["id"] and confirmed["reviewed_at"]
    assert confirmed["reviewed_by"] != client.get(base).json()["revision"]["reviewed_by"]
    assert client.post(latest+"/review", json={"acknowledge_differences": True}).status_code == 409


def test_drawing_advice_availability_agrees_across_workspaces(lab, monkeypatch):
    from markush.linked_r_batch import CHAIN_AI_SETTING

    client, root, _ = lab
    flag = client.app.state.store.root / CHAIN_AI_SETTING

    def check(expected):
        for url in (root, root+"/workspace"):
            assert client.get(url).json()["chain_ai_auto"] is expected

    check(False)
    flag.touch()
    check(False)  # Local-only even with the installation flag.
    monkeypatch.setattr("markush.workbuddy_sdk.available", lambda: True)
    check(True)
    flag.unlink()
    check(False)


@pytest.mark.parametrize(
    ("text", "column"),
    [
        ("id,SMILES,SMILES\n020,CC,CO\n", "SMILES"),
        ("id,SMILES,SMILES\n020,CO,CC\n", "SMILES"),
        ('id,SMILES," sMiLes "\n020,CC,CO\n', "SMILES"),
        ("id,SMILES,SMILES\n020,CC,\n", "SMILES"),
        ("id,id,SMILES\n020,021,CC\n", "编号"),
        ("编号,id,SMILES\n020,021,CC\n", "编号"),
        ("id,编号,SMILES\n020,021,CC\n", "编号"),
    ],
)
def test_ambiguous_csv_columns_reject_without_replacing_input_or_queuing(lab, text, column):
    client, root, _ = lab
    original = upload(client, root, '\ufeff" Id "," sMiLes ",备注,备注\n001,CC,示例,\n')
    assert original.status_code == 202, original.text
    workspace = client.get(root + "/workspace").json()
    assert workspace["batch"]["records"] == [
        {"id": "001", "line": 2, "raw": "CC", "key": "CC", "problems": []}
    ]
    project = client.get(root).json()
    for query in ("?start=validate_only", ""):
        response = upload(client, root, text, query=query)
        assert response.status_code == 400, response.text
        assert column in response.json()["detail"]
    after = client.get(root + "/workspace").json()
    assert after["batch"] == workspace["batch"]
    assert after["project"]["head_id"] == workspace["project"]["head_id"]
    assert client.get(root).json() == project

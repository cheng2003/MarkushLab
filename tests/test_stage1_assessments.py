"""Stage 1 re-evaluation must never revise the historical evidence it reads."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from markush.app import create_app
from markush.stage1_assessments import Stage1Assessments
from markush.stage1_validation import VERSION
from markush.storage import encode
from test_stage_01 import project_client, save_rules
from test_workflow import HEADERS, good, wait_job


def sample(client, project):
    data = b"id,SMILES\nA,N#Cc1ccc(F)cc1\nB,N#Cc1ccc(Cl)cc1\n"
    batch = good(client.post(project + "/imports", files={"file": ("audit.csv", data)}))["batch_id"]
    group = dict(name="G", core="N#Cc1ccc([*:12])cc1", combinations=None,
                 assignments={"A": ["F[*:12]"], "B": ["Cl[*:12]"]})
    revision, outcome = save_rules(client, project, batch, [group])
    assert outcome["validation"]["status"] == "verified"
    return revision, f"{project}/revisions/{revision}"


def raw_snapshot(store, revision):
    with store.connection() as db:
        return tuple(db.execute("""
            SELECT r.data, j.result FROM revisions r
            JOIN jobs j ON j.target=r.id AND j.kind='coverage' AND j.project_id=r.project_id
            WHERE r.id=?""", (revision,)).fetchone())


def simulate_legacy(store, revision, *, alignment=False, reviewed=False, renderer_only=False):
    rules, raw = raw_snapshot(store, revision)
    result = json.loads(raw)
    if not renderer_only:
        result["validation"]["version"] = VERSION - 1
    result["validation"].pop("render_version", None)
    result["validation"]["status"] = "partial"
    if alignment:
        result["alignment"] = {"status": "consistent", "review_ids": ["A"], "unassessed_ids": []}
    with store.connection(write=True) as db:
        db.execute("UPDATE jobs SET result=? WHERE target=? AND kind='coverage'", (encode(result), revision))
        if reviewed:
            db.execute("UPDATE revisions SET reviewed_by=author, reviewed_at=created WHERE id=?", (revision,))
    return rules, encode(result)


@pytest.mark.parametrize("reviewed,renderer_only", [(False, False), (True, False), (True, True)])
def test_get_and_trace_are_read_only_even_for_old_reviewed_drafts(project_client, reviewed, renderer_only):
    client, project = project_client
    store = client.app.state.store
    revision, url = sample(client, project)
    original = simulate_legacy(store, revision, reviewed=reviewed, renderer_only=renderer_only)
    assert good(client.get(project))["versions"][0]["validation_status"] is None
    for query in ("?preview_only=true", "", ""):
        detail = good(client.get(url + query))
        assert raw_snapshot(store, revision) == original
        assessment = detail["stage1_assessment"]
        assert assessment["reassessed"] and assessment["reviewed"] is None
        assert assessment["original"]["status"] == "partial"
        assert assessment["original"]["render_version"] is None
        current = assessment["current"]
        assert current["version"] == VERSION and current["render_version"]
        assert current["status"] == detail["job"]["result"]["validation"]["status"] == "verified"
        assert current["verified"] == 2 and current["scope_complete"] is True
        assert current["result_digest"] != assessment["original"]["result_digest"]
    assert good(client.get(url + "/input-traces/2"))["draft_coverage"] == "covered"
    assert raw_snapshot(store, revision) == original
    with store.connection() as db:
        assert not db.execute("SELECT * FROM stage1_review_assessments").fetchall()


def test_review_binds_exact_reassessment_and_survives_restart(project_client, monkeypatch):
    client, project = project_client
    store = client.app.state.store
    revision, url = sample(client, project)
    original = simulate_legacy(store, revision, alignment=True)
    detail = good(client.get(url))
    result = detail["stage1_assessment"]["current"]
    assert result["status"] == "needs_correction"
    assert client.post(url + "/review", json={}).status_code == 409
    assert client.post(url + "/review", json={"acknowledge_differences": True}).status_code == 409
    assert client.post(url + "/review", json={"acknowledge_differences": True,
                                              "expected_result_digest": "0" * 64}).status_code == 409
    assert not good(client.get(url))["revision"]["reviewed_at"]
    good(client.post(url + "/review", json={"acknowledge_differences": True,
                                            "expected_result_digest": result["result_digest"]}))
    assert good(client.get(url))["revision"]["reviewed_with_differences"] is True
    listed = next(v for v in good(client.get(project))["versions"] if v["id"] == revision)
    assert listed["reviewed_with_differences"] is True
    assert raw_snapshot(store, revision) == original
    with store.connection() as db:
        row, = db.execute("SELECT * FROM stage1_review_assessments WHERE revision_id=?", (revision,)).fetchall()
        assert row["acknowledged"] == 1
        assert json.loads(row["reassessment"])["validation"]["checks"]["reference"] is False
    # A fresh app cache must prefer the exact assessment archived for this engine.
    other = create_app(store.root, run_worker=False)
    monkeypatch.setattr(Stage1Assessments, "_reassess", lambda *a, **kw: pytest.fail("unexpected re-evaluation"))
    # The existing client owns the real instance lock. No second lifespan should run.
    other_client = TestClient(other, headers=HEADERS)
    try:
        other_client.cookies.update(client.cookies)
        snapshot = good(other_client.get(url))["stage1_assessment"]
        assert snapshot["reviewed"] == snapshot["current"] == result
        assert other_client.get(url + "/word").status_code == 200
        assert raw_snapshot(store, revision) == original
    finally:
        other_client.close()


def test_clean_reassessment_requires_digest_even_without_differences(project_client):
    client, project = project_client
    revision, url = sample(client, project)
    original = simulate_legacy(client.app.state.store, revision)
    current = good(client.get(url))["stage1_assessment"]["current"]
    assert current["status"] == "verified"
    assert client.post(url+"/review", json={}).status_code == 409
    good(client.post(url+"/review",json={"expected_result_digest": current["result_digest"]}))
    assert good(client.get(url))["revision"]["reviewed_with_differences"] is False
    assert raw_snapshot(client.app.state.store, revision) == original


def test_first_review_is_atomic_and_rejects_stale_or_unrelated_consent(project_client):
    client, project = project_client
    store = client.app.state.store
    revision, url = sample(client, project)
    original = raw_snapshot(store, revision)
    assessment = good(client.get(url))["stage1_assessment"]
    assert not assessment["reassessed"] and assessment["original"] == assessment["current"]
    current = assessment["current"]
    other = "/api/projects/" + good(client.post("/api/projects", json={"name": "第二组合成输入"}))["id"]
    _, other_url = sample(client, other)
    json_body = {"expected_result_digest": current["result_digest"]}
    assert client.post(other_url + "/review", json=json_body).status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: client.post(url + "/review", json=json_body).status_code, range(2))) == [200, 409]
    assert raw_snapshot(store, revision) == original
    assert good(client.get(url))["stage1_assessment"]["reviewed"] == current
    with store.connection() as db:
        row, = db.execute("SELECT * FROM stage1_review_assessments").fetchall()
        assert row["acknowledged"] == 0 and row["reassessment"] is None


def test_review_rechecks_snapshot_after_compute_without_write_lock(project_client, monkeypatch):
    client, project = project_client
    store = client.app.state.store
    revision, url = sample(client, project)
    simulate_legacy(store, revision)
    # Import candidates also call work.calculate on another thread. Only the
    # revision reassessment belongs to this request.
    real = Stage1Assessments._reassess
    changed = []

    def interfere(*args, **kwargs):
        result = real(*args, **kwargs)
        # Simulate a change between the input snapshot and the final review transaction.
        with store.connection() as db:
            db.execute("PRAGMA busy_timeout=50")
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE revisions SET data=json_set(data,'$.title','已更新') WHERE id=?", (revision,))
            db.commit()
        changed.append(True)
        return result

    monkeypatch.setattr(Stage1Assessments, "_reassess", interfere)
    response = client.post(url + "/review", json={})
    assert response.status_code == 409
    assert "草稿或核验结果已更新" in response.json()["detail"]
    assert changed == [True]
    with store.connection() as db:
        assert db.execute("SELECT reviewed_at FROM revisions WHERE id=?", (revision,)).fetchone()[0] is None
        assert not db.execute("SELECT * FROM stage1_review_assessments").fetchall()


def test_reference_warning_survives_equivalent_text_relabel_and_restore(project_client):
    client, project = project_client
    revision, url = sample(client, project)
    simulate_legacy(client.app.state.store, revision, alignment=True)
    rules = good(client.get(url))["revision"]["data"]
    rules["parent_id"] = revision
    rules["groups"][0]["core"] = "[*:12]c1ccc(C#N)cc1"
    edited = good(client.post(project+"/revisions", json=rules))
    result = wait_job(client, project, edited["job_id"])
    assert result["alignment"]["review_ids"] == ["A"]
    path = project+"/revisions/"+edited["revision_id"]
    assert client.post(path+"/review", json={}).status_code == 409
    plan = good(client.post(path+"/core/preview", json={"group":"G","replacement":"N#Cc1ccc([*:13])cc1"}))
    assert not plan["strict"]["checks"]["reference"]
    renamed = good(client.post(path+"/core/apply",json={"preview_id":plan["preview_id"],
                                                       "choice":"strict","confirmed":True}))
    assert wait_job(client,project,renamed["job_id"])["alignment"]["status"] == "unchecked"
    restored = good(client.post(url+"/restore", params={"expected_head":renamed["revision_id"]}))
    outcome = wait_job(client,project,restored["job_id"])
    assert outcome["alignment"]["review_ids"] == ["A"]
    assert not outcome["validation"]["checks"]["reference"]


def test_unmigrated_store_can_show_old_review_without_creating_tables(project_client):
    client, project = project_client
    store = client.app.state.store
    revision, url = sample(client, project)
    original = simulate_legacy(store, revision, reviewed=True)
    with store.connection(write=True) as db:
        db.execute("DROP TABLE stage1_review_assessments")
    detail = good(client.get(url))
    assert detail["stage1_assessment"]["reviewed"] is None
    assert detail["stage1_assessment"]["current"]["status"] == "verified"
    assert raw_snapshot(store, revision) == original
    with store.connection() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='stage1_review_assessments'").fetchall()

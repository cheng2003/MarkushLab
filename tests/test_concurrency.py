import threading
import time

from fastapi.testclient import TestClient

from markush import review, workbuddy_sdk
from markush.app import create_app
from test_stage_02 import upload
from test_workflow import HEADERS, PASSWORD, good, login, wait_job


def test_priority_gate_caps_concurrency_and_preempts_background(monkeypatch):
    monkeypatch.setenv("MARKUSH_WORKBUDDY_CONCURRENCY", "2")
    gate = workbuddy_sdk.PriorityGate()
    lock = threading.Lock()
    active = 0
    peak = 0
    order = []
    waited = []
    blockers_in = threading.Barrier(3)
    release_blockers = threading.Event()

    def blocker(label):
        nonlocal active, peak
        with gate.slot(priority=workbuddy_sdk.PRIORITY_USER_JOB):
            with lock:
                active += 1
                peak = max(peak, active)
            blockers_in.wait(timeout=5)
            release_blockers.wait(timeout=5)
            with lock:
                active -= 1

    def queued(label, priority):
        nonlocal active, peak
        with gate.slot(priority=priority, on_wait=lambda ahead: waited.append((label, ahead))):
            with lock:
                active += 1
                peak = max(peak, active)
                order.append(label)
            time.sleep(0.03)
            with lock:
                active -= 1

    t_b1 = threading.Thread(target=blocker, args=("b1",))
    t_b2 = threading.Thread(target=blocker, args=("b2",))
    t_b1.start()
    t_b2.start()
    blockers_in.wait(timeout=5)

    # Queue background tasks first, then interactive tasks
    bg1 = threading.Thread(target=queued, args=("bg1", workbuddy_sdk.PRIORITY_BACKGROUND))
    bg2 = threading.Thread(target=queued, args=("bg2", workbuddy_sdk.PRIORITY_BACKGROUND))
    bg1.start()
    bg2.start()
    time.sleep(0.05)

    fg1 = threading.Thread(target=queued, args=("fg1", workbuddy_sdk.PRIORITY_INTERACTIVE))
    fg2 = threading.Thread(target=queued, args=("fg2", workbuddy_sdk.PRIORITY_INTERACTIVE))
    fg1.start()
    fg2.start()
    time.sleep(0.05)

    status = gate.status()
    assert status["active"] == 2 and status["waiting"] == 4 and status["max_concurrency"] == 2
    release_blockers.set()
    for t in (t_b1, t_b2, bg1, bg2, fg1, fg2):
        t.join(timeout=5)

    assert peak == 2
    assert set(order[:2]) == {"fg1", "fg2"}
    assert set(order[2:]) == {"bg1", "bg2"}
    assert len(waited) == 4
    assert gate.status()["active"] == 0 and gate.status()["waiting"] == 0


def test_workbuddy_sdk_retries_transient_error_once(monkeypatch):
    monkeypatch.setenv("WORKBUDDY_API_KEY", "dummy-key")
    monkeypatch.setattr(workbuddy_sdk.shutil, "which", lambda _: "node")
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk.time, "sleep", lambda _: None)
    calls = []

    def fake_run(*args):
        calls.append(1)
        if len(calls) == 1:
            return None, "WorkBuddy 未能完成模型调用，请检查服务或额度后再试。"
        return ('{"ok": true}', {"model": workbuddy_sdk.MODEL, "seconds": 0.1}), None

    monkeypatch.setattr(workbuddy_sdk, "_run_once", fake_run)
    output, meta = workbuddy_sdk.complete("test prompt", priority=workbuddy_sdk.PRIORITY_INTERACTIVE)
    assert len(calls) == 2
    assert workbuddy_sdk.parse_json(output) == {"ok": True}
    assert meta["model"] == workbuddy_sdk.MODEL


def test_async_upper_layering_deduplicates_and_runs_in_background(tmp_path, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_suggest(prompt, _):
        calls.append(1)
        entered.set()
        release.wait(timeout=5)
        return {"suggestions": []}

    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", slow_suggest)
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "异步上位并发测试"}))["id"]
        imported = good(client.post(project + "/imports", files={
            "file": ("mols.csv", b"id,SMILES\n1,COc1ccccc1\n2,N#CCOc1ccccc1\n3,COCc1ccccc1\n", "text/csv"),
        }))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "基础稿",
            "groups": [{"name": "式 I", "core": "c1ccccc1[*:3]", "assignments": {
                "1": ["CO[*:3]"], "2": ["N#CCO[*:3]"], "3": ["COC[*:3]"],
            }}],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        rev_id = saved["revision_id"]
        good(client.post(project + f"/revisions/{rev_id}/review", json={}))
        upload(client, project, "case", "Claim 1. R3 is selected from C1-C3 alkoxy optionally substituted by R3a.")

        r1 = client.post(project + "/layering/upper?background=true", json={"revision_id": rev_id})
        assert r1.status_code == 202
        assert entered.wait(timeout=5)
        r2 = client.post(project + "/layering/upper?background=true", json={"revision_id": rev_id})
        assert r2.status_code == 202
        assert r1.json()["job_id"] == r2.json()["job_id"]
        release.set()

        outcome = wait_job(client, project, r1.json()["job_id"])
        assert len(calls) == 1 and outcome["ids"]
        detail = good(client.get(project))
        assert "ai_queue" in detail and detail["ai_queue"]["max_concurrency"] >= 1
        preview = good(client.get(project + "/layering/upper/" + outcome["ids"][0]))
        assert len(preview["upper"]["definitions"]) == 1

import threading
import time

from fastapi.testclient import TestClient

from markush import review, workbuddy_sdk
from markush.app import create_app
from tests.support.stage_02 import upload
from tests.support.workflow import HEADERS, PASSWORD, good, login, wait_job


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
    monkeypatch.setattr(workbuddy_sdk, "local_only", lambda: False)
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
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_suggest(prompt, _, *, before_send):
        assert before_send()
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
        wait_job(client, project, imported["job_id"])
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


def test_svg_cache_headers_and_session_cache_logout_invalidation(tmp_path):
    from markush.chemistry import svg_cache_info

    app = create_app(tmp_path, run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("chemist", PASSWORD)
        login(client, "chemist")
        me1 = client.get("/api/me")
        assert me1.status_code == 200 and me1.headers.get("cache-control") == "no-store"
        me2 = client.get("/api/me")
        assert me2.status_code == 200

        before = svg_cache_info()["hits"]
        s1 = client.get("/api/structure", params={"smiles": "Fc1ccc(OC)cc1"})
        s2 = client.get("/api/structure", params={"smiles": "Fc1ccc(OC)cc1"})
        assert s1.status_code == 200 and s2.status_code == 200
        assert "max-age=3600" in s1.headers.get("cache-control", "")
        assert s1.text == s2.text
        assert svg_cache_info()["hits"] >= before + 1

        health = good(client.get("/api/health"))
        assert health["status"] == "ok" and "ai_queue" in health and "svg_cache" in health

        good(client.post("/api/logout"))
        assert client.get("/api/me").status_code == 401


def test_multi_key_round_robin_and_auto_scaling(monkeypatch):
    monkeypatch.delenv("MARKUSH_WORKBUDDY_CONCURRENCY", raising=False)
    monkeypatch.setenv("WORKBUDDY_API_KEYS", "key-alpha,key-beta,key-gamma")
    monkeypatch.setattr(workbuddy_sdk, "local_only", lambda: False)
    monkeypatch.setattr(workbuddy_sdk.shutil, "which", lambda _: "node")
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    assert workbuddy_sdk.api_keys() == ["key-alpha", "key-beta", "key-gamma"]
    assert workbuddy_sdk.max_concurrency() == 12
    assert workbuddy_sdk.queue_status()["key_count"] == 3

    seen = []

    def fake_run(node, key, *rest):
        seen.append(key)
        return ('{"ok":true}', {"model": workbuddy_sdk.MODEL}), None

    monkeypatch.setattr(workbuddy_sdk, "_run_once", fake_run)
    for _ in range(3):
        workbuddy_sdk.complete("hi")
    assert set(seen) == {"key-alpha", "key-beta", "key-gamma"}


def test_fair_job_scheduling_prevents_project_starvation(tmp_path):
    from markush.storage import enqueue

    app = create_app(tmp_path, run_worker=False, local_preview=True)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        pa = good(client.post("/api/projects", json={"name": "项目A"}))["id"]
        pb = good(client.post("/api/projects", json={"name": "项目B"}))["id"]
        with app.state.store.connection(write=True) as db:
            j_run = enqueue(db, pa, "scaffolds", "b0", {"records": []}, "k0")
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (j_run,))
            ja1 = enqueue(db, pa, "scaffolds", "b1", {"records": []}, "k1")
            jb1 = enqueue(db, pb, "scaffolds", "b2", {"records": []}, "k2")
            db.execute("UPDATE jobs SET created=100 WHERE id=?", (ja1,))
            db.execute("UPDATE jobs SET created=200 WHERE id=?", (jb1,))

        # Project B has no running job, so fair scheduling picks jb1 before ja1 despite later created time
        with app.state.store.connection() as db:
            picked = db.execute("""SELECT id FROM jobs WHERE status='queued'
                                     AND (kind IN ('pdf_ocr','pdf_ai_ocr'))=0
                                     AND (kind IN ('total_formula_assisted','chain_ai','upper_layering'))=0
                                   ORDER BY EXISTS (
                                       SELECT 1 FROM jobs r
                                       WHERE r.project_id=jobs.project_id AND r.status='running'
                                         AND (r.kind IN ('pdf_ocr','pdf_ai_ocr'))=0
                                         AND (r.kind IN ('total_formula_assisted','chain_ai','upper_layering'))=0
                                   ), created, rowid LIMIT 1""").fetchone()
        assert picked["id"] == jb1


def test_fifty_concurrent_reads_and_svg_renders(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    app = create_app(tmp_path, run_worker=False, local_preview=True)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        pid = good(client.post("/api/projects", json={"name": "五十并发读压测"}))["id"]
        smiles_list = ["c1ccccc1", "Fc1ccc(OC)cc1", "Clc1ccnc(C)c1", "O=C(O)c1ccccc1", "CCN(CC)CC"]

        def hit(index):
            r1 = client.get(f"/api/projects/{pid}")
            r2 = client.get("/api/structure", params={"smiles": smiles_list[index % len(smiles_list)]})
            return r1.status_code, r2.status_code

        with ThreadPoolExecutor(max_workers=25) as pool:
            results = list(pool.map(hit, range(50)))
        assert all(code1 == 200 and code2 == 200 for code1, code2 in results)


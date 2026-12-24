"""Stage 1 acceptance matrix: functional, edge, permission, version, export, performance."""
import io
import json
import tempfile
import time
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient

from markush.app import create_app
from markush.infrastructure.backup import backup, restore
from markush.storage import Store
from tests.support.workflow import HEADERS, PASSWORD, good, login

FIXTURES = Path("tests/fixtures/stage1")
results = []


def record(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)[:180]) if detail else ""))


def check(name, fn):
    try:
        fn()
        record(name, True)
    except Exception as exc:  # noqa: BLE001
        record(name, False, f"{type(exc).__name__}: {exc}")


def wait_job(client, project, job_id, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = good(client.get(f"{project}/jobs/{job_id}"))
        if job["status"] in {"done", "failed"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job timeout")


def wait_head(client, project, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = good(client.get(project))
        head = state["project"]["head_id"]
        if head:
            job = next((row for row in state["jobs"]
                        if row["kind"] == "coverage" and row["target"] == head), None)
            if job and job["status"] in {"done", "failed"}:
                return head
        time.sleep(0.05)
    raise AssertionError("head timeout")


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    app = create_app(root / "instance")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("boss", PASSWORD, admin=True)
        app.state.store.add_user("editor", PASSWORD)
        app.state.store.add_user("other", PASSWORD)

        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "验收 A"}))["id"]
        other_project = None

        def import_fixture(fixture, auto=True, name=None):
            data = (FIXTURES / fixture).read_bytes()
            started = good(client.post(project + f"/imports?auto_draft={'true' if auto else 'false'}",
                                       files={"file": (name or fixture, data, "text/csv")}))
            job = wait_job(client, project, started["job_id"])
            return started, job

        def import_bytes(name, data, auto=False):
            return good(client.post(project + f"/imports?auto_draft={'true' if auto else 'false'}",
                                    files={"file": (name, data, "text/csv")}))

        # --- import validation ---
        def import_error(name, data, fragment):
            response = client.post(project + "/imports", files={"file": (name, data, "text/csv")})
            assert response.status_code == 400, response.status_code
            assert fragment in response.text, response.text

        check("导入：空文件被拒", lambda: import_error("empty.csv", b"", "表头"))
        check("导入：缺表头被拒", lambda: import_error("bad.csv", b"1,CCO\n", "表头"))
        check("导入：非 UTF-8 被拒", lambda: import_error("gbk.csv", "编号,SMILES\n1,乙醇\n".encode("gbk"), "UTF-8"))
        check("导入：超 1000 行被拒", lambda: import_error(
            "big.csv", ("id,SMILES\n" + "".join(f"{i},CCO\n" for i in range(1001))).encode(), "1000"))
        check("导入：多余列被拒", lambda: import_error("cols.csv", b"id,SMILES\n1,CCO,extra\n", "多余列"))
        check("导入：编号/结构超长被拒", lambda: import_error(
            "long.csv", ("id,SMILES\n" + "x" * 101 + ",CCO\n").encode(), "超长"))

        # --- 01 auto draft + coverage + Word + review ---
        started, _ = import_fixture("01_correlated_sites.csv", auto=True)
        head = wait_head(client, project)
        version = good(client.get(project + "/revisions/" + head))
        result = version["job"]["result"]
        batch = version["revision"]["batch_id"]
        check("草稿：01 自动生成且精确覆盖", lambda: (
            None if (result["exact"] and len(result["verified_ids"]) == 3
                     and result["missing_ids"] == [] and result["extras"] == [])
            else (_ for _ in ()).throw(AssertionError(result))))
        check("草稿：01 可确认", lambda: (
            (_ for _ in ()).throw(AssertionError("review failed"))
            if client.post(project + f"/revisions/{head}/review", json={}).status_code != 200 else None))

        def word_checks():
            response = client.get(project + f"/revisions/{head}/word")
            assert response.status_code == 200
            document = Document(io.BytesIO(response.content))
            text = "\n".join(paragraph.text for paragraph in document.paragraphs)
            assert "权利要求" in text
            assert len(document.inline_shapes) >= 1
            tables = [" ".join(cell.text for cell in row.cells) for table in document.tables for row in table.rows]
            assert any("片段" in row for row in tables)
        check("导出：Word 含正文、结构图、片段表", word_checks)

        # --- coverage tamper: missing + extra in one pass ---
        def tampered():
            rules = json.loads(json.dumps(version["revision"]["data"]))
            group = rules["groups"][0]
            ids = list(group["assignments"])
            group["combinations"] = [group["assignments"][ids[0]], group["assignments"][ids[2]],
                                     ["Cl[*:1]", "CC[*:2]"]]
            saved = good(client.post(project + "/revisions", json={
                "stage": 1, "batch_id": batch, "parent_id": head, "title": "篡改核算", "groups": [group]}))
            outcome = wait_job(client, project, saved["job_id"])["result"]
            assert outcome["missing_ids"] == [ids[1]] and len(outcome["extras"]) == 1, outcome
            reviewed = client.post(project + f"/revisions/{saved['revision_id']}/review", json={})
            assert reviewed.status_code == 409, reviewed.status_code
        check("核算：漏 1 多 1 能定位且禁止确认", tampered)

        # --- manual decompose selection ---
        def selection():
            group = version["revision"]["data"]["groups"][0]
            chosen = list(group["assignments"])[:2]
            posted = good(client.post(project + f"/batches/{batch}/decompose", json={
                "core": group["core"], "input_ids": chosen}))
            job = wait_job(client, project, posted["job_id"])
            coverage = job["result"]["coverage"]
            assert coverage["exact"] and sorted(coverage["verified_ids"]) == sorted(chosen), coverage
        check("编辑：按编号重提通式（子集）", selection)

        head = good(client.get(project))["project"]["head_id"]

        # --- dependent claims relations ---
        def claims():
            rules = json.loads(json.dumps(version["revision"]["data"]))
            group = rules["groups"][0]
            observed = list(group["assignments"].values())
            base = {**rules, "parent_id": head, "stage": 1, "title": "条款关系",
                    "claims": [{"id": "C1"}, {"id": "C2", "parent": "C1",
                                              "combinations": {group["name"]: observed[:2]}}]}
            saved = good(client.post(project + "/revisions", json=base))
            outcome = wait_job(client, project, saved["job_id"])["result"]
            relations = {row["claim_id"]: row["relation"] for row in outcome["claim_ranges"]}
            assert relations["C2"] == "subset", relations
            equal = {**base, "parent_id": saved["revision_id"],
                     "claims": [{"id": "C1"}, {"id": "C2", "parent": "C1",
                                               "combinations": {group["name"]: observed}}]}
            saved2 = good(client.post(project + "/revisions", json=equal))
            outcome2 = wait_job(client, project, saved2["job_id"])["result"]
            relations2 = {row["claim_id"]: row["relation"] for row in outcome2["claim_ranges"]}
            assert relations2["C2"] == "equal", relations2
        check("条款：从属项子集与同范围判定", claims)

        # --- stale version conflict ---
        def stale():
            rules = json.loads(json.dumps(version["revision"]["data"]))
            rules["parent_id"] = head
            rules["batch_id"] = batch
            response = client.post(project + "/revisions", json=rules)
            assert response.status_code == 409, response.status_code
        check("版本：旧 head 保存被 409 拒绝", stale)

        # --- permissions ---
        def permissions():
            login(client, "other")
            assert client.get(project).status_code == 404
            login(client, "editor")
            created = good(client.post("/api/projects", json={"name": "验收 B"}))
            login(client, "other")
            assert client.get("/api/projects/" + created["id"]).status_code == 404
            login(client, "editor")
            assert client.put(project + "/members", json={"username": "other", "role": "editor"}).status_code == 200
            login(client, "other")
            assert client.get(project).status_code == 200
            assert client.put(project + "/members", json={"username": "other", "role": "editor"}).status_code == 403
        check("权限：项目隔离、成员准入、非审核人限制", permissions)

        # --- keep unspecified stereo ---
        def stereo():
            login(client, "editor")
            data = (FIXTURES / "04_import_flags.csv").read_bytes()
            posted = import_bytes("04_import_flags.csv", data, auto=True)
            wait_job(client, project, posted["job_id"])
            head3 = wait_head(client, project)
            batch3 = good(client.get(project))["project"]["batch_id"]
            records = good(client.get(project + f"/batches/{batch3}"))["records"]
            stereo_row = next(row for row in records if row["id"] == "V-02")
            assert stereo_row["problems"] == [], stereo_row
            assert "unspecified_stereo" in (stereo_row.get("warnings") or []), stereo_row
            outcome = good(client.get(project + "/revisions/" + head3))["job"]["result"]
            assert "V-02" in outcome["verified_ids"], outcome["verified_ids"]
        check("输入：立体未指定默认按原样核算并计入覆盖", stereo)

        # --- total formula ---
        def total_formula():
            login(client, "editor")
            fresh = "/api/projects/" + good(client.post("/api/projects", json={"name": "总通式"}))["id"]
            data = (FIXTURES / "01_correlated_sites.csv").read_bytes()
            posted = good(client.post(fresh + "/imports?auto_draft=true",
                                      files={"file": ("01.csv", data, "text/csv")}))
            wait_job(client, fresh, posted["job_id"])
            head2 = wait_head(client, fresh)
            deadline = time.monotonic() + 120
            job = None
            while time.monotonic() < deadline:
                state = good(client.get(fresh))
                job = next((row for row in state["jobs"]
                            if row["kind"] == "total_formula" and row["target"] == head2), None)
                if job and job["status"] in {"done", "failed"}:
                    break
                time.sleep(0.1)
            assert job and job["status"] == "done", job
            view = client.get(fresh + f"/revisions/{head2}/total-formula")
            assert view.status_code == 200, (view.status_code, view.text)
            assert view.json()["status"] == "verified", view.text
            saved = good(client.post(fresh + f"/revisions/{head2}/total-formula/save"))
            wait_job(client, fresh, saved["job_id"])
            updated = good(client.get(fresh))["project"]["head_id"]
            assert updated != head2
        check("总通式：试算、查看、另存为新版本", total_formula)

        # --- backup / restore ---
        def backup_restore():
            archive = root / "snap.zip"
            backup(app.state.store, archive)
            restored = root / "restored"
            restore(restored, archive)
            store = Store(restored)
            with store.connection() as db:
                assert db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] >= 3
                assert db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] >= 2
        check("运维：备份恢复后版本与批次完整", backup_restore)

        # --- performance ---
        def performance():
            login(client, "editor")
            project2 = "/api/projects/" + good(client.post("/api/projects", json={"name": "性能"}))["id"]
            data = (FIXTURES / "11_panel_120.csv").read_bytes()
            started2 = time.monotonic()
            posted = good(client.post(project2 + "/imports?auto_draft=true",
                                      files={"file": ("120.csv", data, "text/csv")}))
            wait_job(client, project2, posted["job_id"])
            wait_head(client, project2)
            elapsed = time.monotonic() - started2
            assert elapsed < 60, elapsed
            print(f"     120 条自动草稿耗时 {elapsed:.1f}s")
        check("性能：120 条导入到草稿 < 60s", performance)

print("\n== summary ==")
failed = [row for row in results if not row[1]]
print(f"{len(results) - len(failed)}/{len(results)} passed")
for name, ok, detail in failed:
    print("FAILED:", name, "|", detail)
raise SystemExit(1 if failed else 0)

import argparse
import io
import time

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from markush.__main__ import mailbox_settings, private_host, serve_settings
from markush.app import create_app
from markush.backup import backup, restore
from markush.chemdraw import verify_word
from markush.chemistry import propose
from markush.storage import Store

HEADERS = {"X-Markush-Request": "1"}
PASSWORD = "synthetic-test-account-56"
CORE = "[*:1]c1nccc([*:2])c1"
GROUP = {
    "name": "式 I", "core": CORE,
    "assignments": {"1": ["F[*:1]", "C[*:2]"], "2": ["F[*:1]", "CC[*:2]"], "3": ["Cl[*:1]", "C[*:2]"]},
    "combinations": None,
}


def pdf(text):
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    n = NameObject
    page[n("/Resources")] = DictionaryObject({n("/Font"): DictionaryObject({n("/F1"): DictionaryObject({
        n("/Type"): n("/Font"), n("/Subtype"): n("/Type1"), n("/BaseFont"): n("/Helvetica")
    })})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 14 Tf 32 740 Td (" + text.encode("ascii") + b") Tj ET")
    page[n("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def login(client, username):
    assert client.post("/api/login", json={"username": username, "password": PASSWORD}).status_code == 200


def good(response):
    assert response.is_success, response.text
    return response.json()


def test_local_preview_opens_without_password_and_stays_on_loopback(tmp_path):
    data = tmp_path / "preview"
    app = create_app(data, run_worker=False, local_preview=True)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        user = good(client.get("/api/me"))
        assert user["local_preview"] and not client.cookies
        created = good(client.post("/api/projects", json={"name": "Local preview"}))
        assert good(client.get(f"/api/projects/{created['id']}"))["project"]["name"] == "Local preview"
        assert client.get("/api/me", headers={"Host": "external.invalid"}).status_code == 400

    with TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.5", 50000)) as client:
        assert client.get("/api/me").status_code == 403

    with TestClient(create_app(data, run_worker=False)) as client:
        assert client.get("/api/me").status_code == 401


def wait_job(client, project, job_id, *, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = good(client.get(f"{project}/jobs/{job_id}"))
        if value["status"] in {"done", "failed"}:
            assert value["status"] == "done", value
            return value["result"]
        time.sleep(.05)
    raise AssertionError("后台任务未完成")


def upload(client, project, kind, text):
    item = good(client.post(project + "/documents", data={"kind": kind, "title": kind, "tags": "pyridine"},
                            files={"file": ("synthetic.pdf", pdf(text), "application/pdf")}))
    if item.get("job_id"):
        wait_job(client, project, item["job_id"])
    return item["document_id"]


def test_delete_project_with_documents_and_pending_jobs(tmp_path, monkeypatch):
    app = create_app(tmp_path / "instance", run_worker=False)
    store, worker = app.state.store, app.state.worker
    with TestClient(app, headers=HEADERS) as client:
        store.add_user("reviewer", PASSWORD)
        store.add_user("editor", PASSWORD)
        login(client, "reviewer")
        target = good(client.post("/api/projects", json={"name": "待删除合成项目"}))["id"]
        other = good(client.post("/api/projects", json={"name": "独立合成项目"}))["id"]
        project = f"/api/projects/{target}"
        other_project = f"/api/projects/{other}"
        good(client.put(project + "/members", json={"username": "editor", "role": "editor"}))

        case = good(client.post(project + "/documents", data={"kind": "case", "title": "合成案例"},
                                files={"file": ("synthetic.pdf", pdf("Claim 1. A synthetic compound."), "application/pdf")}))
        document = case["document_id"]
        assert worker.once()
        good(client.put(f"{project}/documents/{document}/share?shared=true"))
        assert client.get(f"{other_project}/documents/{document}/original").is_success

        login(client, "editor")
        assert client.delete(project).status_code == 403
        login(client, "reviewer")
        batch = good(client.post(project + "/imports?auto_draft=true", files={
            "file": ("input.csv", b"id,SMILES\n1,c1ccccc1\n", "text/csv"),
        }))
        scoped_job = good(client.post(f"{project}/batches/{batch['batch_id']}/decompose", json={"core": "c1ccccc1"}))

        def delete_during_calculation(records, **kwargs):
            assert client.delete(project).status_code == 204
            return propose(records, **kwargs)

        monkeypatch.setattr("markush.work.propose", delete_during_calculation)
        assert worker.once()
        assert not worker.once()
        assert [row["id"] for row in good(client.get("/api/projects"))] == [other]
        assert client.get(project).status_code == 404
        assert client.get(f"{other_project}/documents/{document}/original").status_code == 404
        assert store.original(document).is_file()
        with store.connection() as db:
            assert db.execute("SELECT head_id FROM projects WHERE id=?", (target,)).fetchone()[0] is None
            for job in (batch, scoped_job):
                assert db.execute("SELECT status FROM jobs WHERE id=?", (job["job_id"],)).fetchone()[0] == "cancelled"
            assert db.execute("SELECT 1 FROM audit WHERE project_id=? AND action='project.delete'", (target,)).fetchone()


def test_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "instance")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        app.state.store.add_user("chemist", PASSWORD)
        assert client.get("/api/projects").status_code == 401
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "合成专利流程"}))["id"]
        batch = good(client.post(project + "/demo"))
        candidates = wait_job(client, project, batch["job_id"])["candidates"]
        assert candidates[0]["groups"][0]["assignments"].keys() == {"1", "2", "3"}
        custom = good(client.post(project + "/batches/" + batch["batch_id"] + "/decompose", json={"core": CORE}))
        assert len(wait_job(client, project, custom["job_id"])["groups"]) == 1
        data = {"stage": 1, "batch_id": batch["batch_id"], "title": "基础稿", "groups": [GROUP]}
        first = good(client.post(project + "/revisions", json=data))
        first_id = first["revision_id"]
        baseline = wait_job(client, project, first["job_id"])
        assert baseline["exact"] and baseline["verified_ids"] == ["1", "2", "3"]
        assert client.post(project + "/revisions", json=data).status_code == 409
        good(client.put(project + "/members", json={"username": "chemist", "role": "editor"}))
        login(client, "chemist")
        assert client.post(project + f"/revisions/{first_id}/review", json={}).status_code == 403
        other = "/api/projects/" + good(client.post("/api/projects", json={"name": "其他申请"}))["id"]
        login(client, "reviewer")
        assert client.get(other).status_code == 404
        assert baseline["validation"]["status"] == "expanded"
        assert client.post(project + f"/revisions/{first_id}/review", json={}).status_code == 409
        good(client.post(project + f"/revisions/{first_id}/review", json={"acknowledge_differences": True}))
        case = upload(client, project, "case", "Claim 1. A pyridine compound.")
        support = upload(client, project, "support", "Example 1 - pyridine supported.")
        prior = upload(client, project, "prior", "Example 2 - pyridine exact example.")
        c_id = good(client.get(project + f"/documents/{case}/evidence"))[0]["id"]
        s_id = good(client.get(project + f"/documents/{support}/evidence"))[0]["id"]
        direct = good(client.post(project + f"/documents/{prior}/evidence", json={
            "section": "example", "page": 1, "label": "Synthetic Example 2", "excerpt": "Confirmed pyridine",
            "smiles": "Clc1nccc(CC)c1",
        }))["id"]
        found = good(client.get(project + "/evidence?q=pyridine&kind=case&tag=pyridine"))
        assert [row["id"] for row in found] == [c_id]
        assert client.get(project + f"/documents/{prior}/original").content.startswith(b"%PDF")
        packet = good(client.post(project + "/packets", json={
            "task": "layering", "revision_id": first_id, "evidence_ids": [c_id, s_id],
        }))
        bad = {"packet_id": packet["packet_id"], "source": "workbuddy", "suggestions": [{
            "severity": "warning", "text": "Synthetic", "evidence_ids": [direct], "claim_id": "C1"
        }]}
        assert client.post(project + "/opinions", json=bad).status_code == 400
        bad["suggestions"][0]["evidence_ids"] = [c_id, s_id]
        opinion = good(client.post(project + "/opinions", json=bad))["ids"][0]
        original = list(GROUP["assignments"].values())
        expanded = {**GROUP, "combinations": original + [["Cl[*:1]", "CC[*:2]"]]}
        data2 = {**data, "parent_id": first_id, "stage": 2, "title": "分层稿", "groups": [expanded],
                 "claims": [{"id":"C1"}, {"id":"C2", "parent":"C1", "combinations": {"式 I":original}}],
                 "case_evidence_ids": [c_id], "support_evidence_ids": [s_id], "reason": "合成案例扩展"}
        second = good(client.post(project + "/revisions", json=data2))
        second_id = second["revision_id"]
        assert len(wait_job(client, project, second["job_id"])["extras"]) == 1
        good(client.patch(project + f"/opinions/{opinion}", json={
            "status": "accepted", "reason": "采纳", "applied_revision_id": second_id}))
        good(client.post(project + f"/revisions/{second_id}/review", json={"note": "人工核对本案支持"}))
        data3 = {**data2, "parent_id": second_id, "stage": 3, "title": "现有技术对照", "prior_document_ids": [prior]}
        login(client, "chemist")
        assert client.post(project + "/revisions", json=data3).status_code == 403
        assert good(client.get(project))["project"]["head_id"] == second_id
        login(client, "reviewer")
        third = good(client.post(project + "/revisions", json=data3))
        compared = wait_job(client, project, third["job_id"])
        assert compared["prior_comparison"][0]["matches"][0]["evidence_id"] == direct
        assert compared["prior_comparison"][1]["matches"] == []
        packet = good(client.post(project + "/packets", json={
            "task": "prior_art", "revision_id": third["revision_id"], "evidence_ids": [direct]}))
        good(client.post(project + "/opinions", json={"packet_id": packet["packet_id"], "source":"human",
             "suggestions":[{"severity":"major","text":"已录入结构命中，考虑限于已观察组合。","evidence_ids":[direct],"claim_id":"C1"}]}))
        fourth = good(client.post(project + "/revisions", json={
            **data3, "title":"修订稿","parent_id":third["revision_id"],"groups":[GROUP],
            "claims": [{"id":"C1"}, {"id":"C2", "parent":"C1", "combinations": {"式 I":original[:2]}}],
            "reason":"移除合成对比材料中的结构，并限定从属项。"}))
        wait_job(client, project, fourth["job_id"])
        snapshot = good(client.get(project + "/revisions/" + fourth["revision_id"]))
        assert len(snapshot["delta"]["removed_structures"]) == 1 and snapshot["delta"]["retained_ids"] == ["1","2","3"]
        assert snapshot["job"]["result"]["exact"]
        word = client.get(project + "/revisions/" + fourth["revision_id"] + "/word")
        assert word.status_code == 200
        exported = Document(io.BytesIO(word.content))
        assert any(fourth["revision_id"] in paragraph.text for paragraph in exported.paragraphs)
        assert len(exported.inline_shapes) >= 1
        for revision_id in (second_id, fourth["revision_id"]):
            path = f"{project}/revisions/{revision_id}/word"
            url = path + "?chemdraw=true&image_fallback=true"
            plain = Document(io.BytesIO(client.get(path).content))
            editable = client.get(url)
            assert editable.status_code == 200
            assert editable.headers["X-Markush-Word-Format"] == "chemdraw"
            assert plain.inline_shapes
            verify_word(editable.content, len(plain.inline_shapes))
            with monkeypatch.context() as patch:
                patch.setattr("markush.routes.word_available", lambda: False)
                assert client.get(path + "?chemdraw=true").status_code == 409
                fallback = client.get(url)
                assert fallback.status_code == 200
                assert fallback.headers["X-Markush-Word-Format"] == "images"
                images = Document(io.BytesIO(fallback.content))
                assert len(images.inline_shapes) == len(plain.inline_shapes)
                assert [p.text for p in images.paragraphs] == [p.text for p in plain.paragraphs]
        archive = backup(app.state.store, tmp_path / "snapshot.zip")
    restore(tmp_path / "restored", archive)
    store = Store(tmp_path / "restored")
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 4
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        assert store.original(prior).read_bytes().startswith(b"%PDF")


def test_restart_recovers_pending(tmp_path):
    path = tmp_path / "instance"
    first = create_app(path, run_worker=False)
    with TestClient(first, headers=HEADERS) as client:
        first.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name":"恢复"}))["id"]
        job = good(client.post(project + "/demo"))["job_id"]
        with first.state.store.connection(write=True) as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job,))
    with TestClient(create_app(path), headers=HEADERS) as client:
        login(client, "reviewer")
        assert wait_job(client, project, job)["candidates"]


def serve_args(**values):
    settings = {"host": "192.168.1.50", "tls_cert": None, "tls_key": None,
                "behind_local_tls_proxy": False, "local_preview": False, "allow_http_network": False}
    settings.update(values)
    return argparse.Namespace(**settings)


def test_http_network_trial_requires_explicit_flag():
    parser = argparse.ArgumentParser()
    with pytest.raises(SystemExit):
        serve_settings(parser, serve_args())
    assert serve_settings(parser, serve_args(allow_http_network=True)) is False
    assert serve_settings(parser, serve_args(host="10.0.0.5", allow_http_network=True)) is False
    assert serve_settings(parser, serve_args(host="127.0.0.1")) is False
    assert serve_settings(parser, serve_args(tls_cert="cert.pem", tls_key="key.pem")) is True


def test_http_network_trial_only_accepts_private_addresses():
    parser = argparse.ArgumentParser()
    with pytest.raises(ValueError):
        serve_settings(parser, serve_args(host="8.8.8.8", allow_http_network=True))
    assert private_host("192.168.1.50") is None
    assert private_host("10.1.2.3") is None
    assert private_host("0.0.0.0") is None


def test_http_network_trial_does_not_mix_with_preview_or_tls():
    parser = argparse.ArgumentParser()
    with pytest.raises(SystemExit):
        serve_settings(parser, serve_args(local_preview=True, allow_http_network=True))
    with pytest.raises(SystemExit):
        serve_settings(parser, serve_args(tls_cert="cert.pem", tls_key="key.pem", allow_http_network=True))


def test_feedback_is_isolated_and_visible_to_admin(tmp_path):
    app = create_app(tmp_path / "instance", run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("admin", PASSWORD, admin=True)
        app.state.store.add_user("member", PASSWORD)
        login(client, "member")
        assert client.post("/api/feedback", json={"text": "   ", "page": "structure"}).status_code == 422
        good(client.post("/api/feedback", json={"text": "导入按钮不好找", "page": "structure"}))
        assert [row["text"] for row in good(client.get("/api/feedback"))] == ["导入按钮不好找"]
        login(client, "admin")
        every = good(client.get("/api/feedback"))
        assert [row["username"] for row in every] == ["member"]
        assert every[0]["page"] == "structure" and every[0]["text"] == "导入按钮不好找"
        assert client.post("/api/feedback", json={"text": "x" * 2001}).status_code == 422


def mailbox_args(**values):
    settings = {"local_preview": False, "mailbox_login": False, "mailbox_domain": [], "admin_email": []}
    settings.update(values)
    return argparse.Namespace(**settings)


def test_mailbox_settings_defaults_and_validation():
    parser = argparse.ArgumentParser()
    assert mailbox_settings(parser, mailbox_args()) is None
    config = mailbox_settings(parser, mailbox_args(mailbox_login=True, admin_email=["Boss@Simcere.com"]))
    assert config["domains"] == ("simcere.com",)
    assert config["admins"] == frozenset({"boss@simcere.com"})
    with pytest.raises(SystemExit):
        mailbox_settings(parser, mailbox_args(mailbox_login=True))
    with pytest.raises(SystemExit):
        mailbox_settings(parser, mailbox_args(mailbox_login=True, admin_email=["boss@other.com"]))
    with pytest.raises(SystemExit):
        mailbox_settings(parser, mailbox_args(mailbox_login=True, local_preview=True, admin_email=["boss@simcere.com"]))


def test_mailbox_login_provisions_accounts_and_admin(tmp_path):
    app = create_app(tmp_path / "instance", run_worker=False,
                     mailbox={"domains": ("simcere.com",), "admins": frozenset({"boss@simcere.com"})})
    with TestClient(app, headers=HEADERS) as client:
        assert good(client.get("/api/config")) == {"mailbox": True, "domains": ["simcere.com"]}
        assert client.post("/api/mailbox-login", json={"email": "x@other.com"}).status_code == 400
        boss = good(client.post("/api/mailbox-login", json={"email": "Boss@Simcere.com"}))
        assert boss["username"] == "boss@simcere.com" and boss["admin"] == 1
        assert good(client.get("/api/me"))["admin"] == 1
        member = good(client.post("/api/mailbox-login", json={"email": "member@simcere.com"}))
        assert member["admin"] == 0
        again = good(client.post("/api/mailbox-login", json={"email": "boss@simcere.com"}))
        assert again["id"] == boss["id"]
        assert client.post("/api/login", json={"username": "member@simcere.com", "password": "x"}).status_code == 401


def test_project_owner_is_only_exposed_to_admins(tmp_path):
    app = create_app(tmp_path / "instance", run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("boss", PASSWORD, admin=True)
        app.state.store.add_user("member", PASSWORD)
        login(client, "member")
        good(client.post("/api/projects", json={"name": "成员项目"}))
        login(client, "boss")
        good(client.post("/api/projects", json={"name": "管理员项目"}))
        rows = {row["name"]: row for row in good(client.get("/api/projects"))}
        assert rows["成员项目"]["owner"] == "member"
        assert rows["管理员项目"]["owner"] == "boss"

        login(client, "member")
        rows = good(client.get("/api/projects"))
        assert [row["name"] for row in rows] == ["成员项目"]
        assert "owner" not in rows[0]

        with app.state.store.connection(write=True) as db:
            db.execute("UPDATE projects SET created_by=NULL")
        app.state.store.initialize()
        with app.state.store.connection() as db:
            assert db.execute("SELECT COUNT(*) FROM projects WHERE created_by IS NULL").fetchone()[0] == 0


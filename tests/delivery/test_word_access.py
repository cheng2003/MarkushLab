"""Word downloads must still be authorized when recording a successful export."""

from contextlib import closing, contextmanager
from io import BytesIO
import json
from types import SimpleNamespace
from zipfile import is_zipfile

from docx import Document
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from markush import routes
from markush.api import delivery
from markush.app import create_app
from markush.claims import layer_review, layering
from markush.exports import manuscript
from markush.exports.chemdraw import verify_word
from markush.storage import add_evidence
from tests.support.workflow import HEADERS, PASSWORD, good, login, pdf


@pytest.fixture
def drafts(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    monkeypatch.setattr(layer_review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(layer_review, "request_suggestions", lambda *_: {"suggestions": []})
    app = create_app(tmp_path, run_worker=False)
    store = app.state.store
    with TestClient(app, headers=HEADERS) as owner, closing(TestClient(app, headers=HEADERS)) as reader:
        store.add_user("owner", PASSWORD)
        actor = store.add_user("reader", PASSWORD)
        login(owner, "owner")
        project, source = [
            good(owner.post("/api/projects", json={"name": name}))["id"]
            for name in ("Synthetic draft", "Synthetic source")
        ]
        root = "/api/projects/" + project
        good(owner.put(root + "/members", json={"username": "reader", "role": "editor"}))
        rows = b"id,SMILES\n1,COc1ccccc1\n2,N#CCOc1ccccc1\n3,COCc1ccccc1\n"
        batch = good(owner.post(root + "/imports?start=validate_only", files={"file": ("test.csv", rows)}))
        rules = dict(
            batch_id=batch["batch_id"],
            title="Synthetic",
            groups=[
                {
                    "name": "式 I",
                    "core": "c1ccccc1[*:3]",
                    "assignments": {"1": ["CO[*:3]"], "2": ["N#CCO[*:3]"], "3": ["COC[*:3]"]},
                }
            ],
        )

        def save(**changes):
            saved = good(owner.post(root + "/revisions", json={**rules, **changes}))
            assert app.state.worker.once()
            assert good(owner.get(root + "/jobs/" + saved["job_id"]))["status"] == "done"
            return saved["revision_id"]

        base = save(stage=1)
        good(owner.post(root + "/revisions/" + base + "/review", json={}))
        docs = "/api/projects/" + source + "/documents"
        sample = pdf("Claim 1. R3 is selected from C1-C3 alkoxy, optionally substituted by cyano.")
        doc = good(
            owner.post(
                docs,
                data={"kind": "case", "title": "SHARED-CASE"},
                files={"file": ("test.pdf", sample, "application/pdf")},
            )
        )["document_id"]
        assert app.state.worker.once()
        share = docs + "/" + doc + "/share"
        good(owner.put(share + "?shared=true"))
        upper = good(owner.post(root + "/layering/upper", json={"revision_id": base}))
        (opinion,) = upper["ids"]
        assert upper["evidence_ids"]

        def advance():
            return save(stage=2, parent_id=base, case_evidence_ids=upper["evidence_ids"], reason="分层")

        def exports():
            with store.connection() as db:
                return [
                    tuple(row)
                    for row in db.execute(
                        "SELECT project_id,user_id,action,target FROM audit WHERE action LIKE '%.export' ORDER BY id"
                    )
                ]

        yield SimpleNamespace(
            store=store,
            owner=owner,
            reader=reader,
            actor=actor,
            root=root,
            project=project,
            base=base,
            opinion=opinion,
            advance=advance,
            exports=exports,
            share=share,
            shared_doc=doc,
            shared_page=upper["evidence_ids"][0],
            ordinary=root + "/revisions/" + base + "/word",
            upper=root + "/layering/upper/" + opinion + "/word",
        )


def after_render(monkeypatch, module, change):
    name = "render" if module is manuscript else "render_word"
    original = getattr(module, name)
    completed = []

    def render(*args, **kwargs):
        data, mode = original(*args, **kwargs)
        assert is_zipfile(BytesIO(data))
        completed.append(mode)
        change()
        return data, mode

    monkeypatch.setattr(module, name, render)
    return completed


def assert_denied(response, status, drafts):
    assert (
        response.status_code,
        response.headers.get("content-disposition"),
        response.headers.get("x-markush-word-format"),
        is_zipfile(BytesIO(response.content)),
        drafts.exports(),
    ) == (status, None, None, False, [])


@pytest.mark.parametrize("kind", ["ordinary", "upper"])
@pytest.mark.parametrize("mode", ["images", "chemdraw"])
@pytest.mark.parametrize("loss", ["delete", "membership", "admin"])
def test_revocation_after_render_is_not_a_download(drafts, monkeypatch, kind, mode, loss):
    x = drafts
    if loss == "admin":
        with x.store.connection(write=True) as db:
            db.execute("DELETE FROM members WHERE user_id=?", (x.actor,))
            db.execute("UPDATE users SET admin=1 WHERE id=?", (x.actor,))
    login(x.reader, "reader")

    def revoke():
        if loss == "delete":
            assert x.owner.delete(x.root).status_code == 204
            assert x.owner.get(x.root).status_code == 404
        else:
            with x.store.connection(write=True) as db:
                statement = (
                    "DELETE FROM members WHERE user_id=?"
                    if loss == "membership"
                    else "UPDATE users SET admin=0 WHERE id=?"
                )
                assert db.execute(statement, (x.actor,)).rowcount == 1

    completed = after_render(monkeypatch, layering if kind == "upper" else routes, revoke)
    response = x.reader.get(getattr(x, kind), params={"chemdraw": mode == "chemdraw"})
    assert completed == [mode]
    assert_denied(response, 404, x)


@pytest.mark.parametrize("loss", ["admin", "switch"])
def test_upper_view_permission_is_separate_from_membership(drafts, monkeypatch, loss):
    x = drafts
    if loss == "admin":
        monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
        with x.store.connection(write=True) as db:
            db.execute("UPDATE users SET admin=1 WHERE id=?", (x.actor,))
    login(x.reader, "reader")

    def restrict():
        if loss == "switch":
            monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "off")
        else:
            with x.store.connection(write=True) as db:
                db.execute("UPDATE users SET admin=0 WHERE id=?", (x.actor,))

    completed = after_render(monkeypatch, layering, restrict)
    response = x.reader.get(x.upper)
    assert completed == ["images"]
    assert_denied(response, 403, x)
    assert x.reader.get(x.ordinary).status_code == 200


def read_word(response, mode, count=None):
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["x-markush-word-format"] == mode
    doc = Document(BytesIO(response.content))
    if mode == "images":
        assert doc.inline_shapes
    else:
        verify_word(response.content, count)
    return [p.text for p in doc.paragraphs], len(doc.inline_shapes)


@pytest.mark.parametrize("kind", ["ordinary", "upper"])
def test_review_role_can_change_without_losing_view_access(drafts, monkeypatch, kind):
    x = drafts
    login(x.reader, "reader")

    def role(value):
        good(x.owner.put(x.root + "/members", json={"username": "reader", "role": value}))

    role("reviewer")
    module = layering if kind == "upper" else routes
    completed = after_render(monkeypatch, module, lambda: role("editor"))
    read_word(x.reader.get(getattr(x, kind)), "images")
    assert completed == ["images"]
    assert x.exports() == [
        (x.project, x.actor, "upper_layering.export", x.opinion)
        if kind == "upper"
        else (x.project, x.actor, "revision.export", x.base)
    ]


def test_editor_can_download_reviewed_history_upper_and_pending_draft(drafts, monkeypatch):
    x = drafts
    login(x.reader, "reader")
    second = x.advance()
    pending = x.root + "/revisions/" + second + "/word"
    with x.store.connection(write=True) as db:
        db.execute("UPDATE opinions SET status='rejected' WHERE id=?", (x.opinion,))
    transactions = []
    connect = x.store.connection

    @contextmanager
    def trace(write=False):
        with connect(write=write) as db:
            if write:
                assert db.in_transaction
                statements = []
                db.set_trace_callback(statements.append)
                transactions.append(statements)
            yield db

    monkeypatch.setattr(x.store, "connection", trace)
    expected = []
    for path, target, marker in (
        (x.ordinary, x.base, "人工已确认本次核验结果。"),
        (x.upper, x.opinion, "基础稿版本 " + x.base),
        (pending, second, "待确认版本"),
    ):
        action = "upper_layering.export" if path == x.upper else "revision.export"
        text, count = read_word(x.reader.get(path), "images")
        assert any(marker in p for p in text)
        if path == pending:
            assert any("本稿供 IP 同事审阅。" in p for p in text)
            assert not any("已确认此版本" in p for p in text)
        if path == x.upper:
            assert any("供 IP 审阅" in p for p in text)
        editable, _ = read_word(x.reader.get(path + "?chemdraw=true"), "chemdraw", count)
        assert text == editable
        expected.extend([(x.project, x.actor, action, target)] * 2)
    assert x.exports() == expected
    audited = [tx for tx in transactions if any("INSERT INTO audit" in sql for sql in tx)]
    assert len(audited) == len(expected)
    for tx in audited:
        before = " ".join(tx).split("INSERT INTO audit", 1)[0].lower()
        assert "from users" in before and "from projects" in before


@pytest.mark.parametrize("kind", ["ordinary", "upper"])
def test_shared_reference_revoked_after_render_and_historical_placeholder(drafts, monkeypatch, kind):
    x = drafts
    login(x.reader, "reader")
    path = x.upper if kind == "upper" else x.root + "/revisions/" + x.advance() + "/word"
    with monkeypatch.context() as patch:
        completed = after_render(
            patch,
            layering if kind == "upper" else routes,
            lambda: good(x.owner.put(x.share + "?shared=false")),
        )
        response = x.reader.get(path)
    assert completed == ["images"]
    assert_denied(response, 409, x)
    text, _ = read_word(x.reader.get(path), "images")
    assert "证据共享已撤回" in "".join(text) and "SHARED-CASE" not in "".join(text)
    assert len(x.exports()) == 1


@pytest.mark.parametrize("withdraw", ["cited", "unused", "guidance", "pair"])
def test_upper_checks_the_shared_pages_printed_in_word(drafts, monkeypatch, withdraw):
    x = drafts
    login(x.reader, "reader")
    docs = x.share.split("/documents/")[0] + "/documents"
    sample = pdf("Claim 1. R3 is selected from C1-C4 alkoxy, optionally substituted by cyano.")
    doc = good(
        x.owner.post(
            docs,
            data={"kind": "case", "title": "CITED-CASE"},
            files={"file": ("cited.pdf", sample, "application/pdf")},
        )
    )["document_id"]
    assert x.owner.app.state.worker.once()
    share = docs + "/" + doc + "/share"
    good(x.owner.put(share + "?shared=true"))
    cited = good(x.owner.get(docs + "/" + doc + "/evidence"))[0]["id"]
    if withdraw == "pair":
        with x.store.connection(write=True) as db:
            add_evidence(
                db,
                x.shared_doc,
                1,
                "claim",
                "权利要求 2",
                "2. A compound of claim 1, wherein R3 is methoxy.",
                text_source="pdf",
            )

    def choose_one(prompt, _):
        request = json.loads(prompt.split("\n", 1)[1])
        assert {x.shared_page, cited} <= {p["id"] for p in request["case_pages"]}
        notes = [{"note": "其他案例的写法", "case_ids": [x.shared_page]}] if withdraw == "guidance" else []
        return {
            "patent_guidance": {"style_notes": notes},
            "suggestions": [
                {
                    "candidate_id": request["candidates"][0]["id"],
                    "case_ids": [cited],
                    "reason": "只引用一份案例",
                }
            ],
        }

    monkeypatch.setattr(layer_review, "request_suggestions", choose_one)
    upper = good(x.owner.post(x.root + "/layering/upper", json={"revision_id": x.base}))
    assert {x.shared_page, cited} <= set(upper["evidence_ids"])
    (opinion,) = upper["ids"]
    url = x.root + "/layering/upper/" + opinion
    draft = good(x.reader.get(url))["upper"]
    (definition,) = draft["definitions"]
    assert definition["case_ids"] == [cited]
    assert bool(draft["case_claim_links"]) == (withdraw == "pair")
    assert bool(draft["patent_guidance"]["style_notes"]) == (withdraw == "guidance")
    revoke = share if withdraw == "cited" else x.share
    completed = after_render(monkeypatch, layering, lambda: good(x.owner.put(revoke + "?shared=false")))
    response = x.reader.get(url + "/word")
    assert completed == ["images"]
    if withdraw != "unused":
        assert_denied(response, 409, x)
    else:
        text, _ = read_word(response, "images")
        assert "CITED-CASE" in "".join(text) and "SHARED-CASE" not in "".join(text)
        assert x.exports() == [(x.project, x.actor, "upper_layering.export", opinion)]


def test_upper_switch_is_checked_after_the_last_database_read(drafts, monkeypatch):
    x = drafts
    login(x.reader, "reader")
    connect = x.store.connection
    restrictions = []

    def restrict(sql):
        if "FROM EVIDENCE" in sql.upper():
            restrictions.append(True)
            monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "off")

    @contextmanager
    def trace(write=False):
        with connect(write=write) as db:
            if write:
                db.set_trace_callback(restrict)
            yield db

    monkeypatch.setattr(x.store, "connection", trace)
    response = x.reader.get(x.upper)
    assert restrictions
    assert_denied(response, 403, x)


@pytest.mark.parametrize("kind", ["ordinary", "upper"])
def test_export_audit_failure_rolls_back_before_download(drafts, monkeypatch, kind):
    x = drafts
    login(x.reader, "reader")
    module = layering if kind == "upper" else delivery
    original = module.audit

    def fail(*args):
        original(*args)
        raise HTTPException(409, "synthetic failure")

    monkeypatch.setattr(module, "audit", fail)
    assert_denied(x.reader.get(getattr(x, kind)), 409, x)


@pytest.mark.parametrize("kind", ["ordinary", "upper"])
def test_failed_attachment_does_not_leave_a_success_audit(drafts, monkeypatch, kind):
    x = drafts
    login(x.reader, "reader")

    def fail(*args):
        raise HTTPException(409, "synthetic failure")

    monkeypatch.setattr(layering if kind == "upper" else delivery, "word_attachment", fail)
    assert_denied(x.reader.get(getattr(x, kind)), 409, x)


def test_ordinary_download_of_manual_text_rechecks_current_admin(drafts, monkeypatch):
    x = drafts
    # Use a new editable copy so the normal download enters the working-copy branch.
    editable = good(x.owner.post(x.ordinary.removesuffix("/word") + "/editable-copy"))
    assert x.owner.app.state.worker.once()
    path = x.root + "/revisions/" + editable["revision_id"]
    url = path + "/workspace/manuscript"
    view = good(x.owner.get(url))
    block = view["blocks"][0]
    good(
        x.owner.post(
            url + "/edit",
            json={
                "digest": view["digest"],
                "action": "write",
                "key": block["key"],
                "text": "修订" + block["text"],
            },
        )
    )
    with x.store.connection(write=True) as db:
        db.execute("DELETE FROM members WHERE user_id=?", (x.actor,))
        db.execute("UPDATE users SET admin=1 WHERE id=?", (x.actor,))
    login(x.reader, "reader")

    def demote():
        with x.store.connection(write=True) as db:
            db.execute("UPDATE users SET admin=0 WHERE id=?", (x.actor,))

    completed = after_render(monkeypatch, manuscript, demote)
    response = x.reader.get(path + "/word")
    assert completed == ["images"]
    assert_denied(response, 404, x)


def test_two_readers_download_only_the_upper_version_they_saw(drafts):
    x = drafts
    login(x.reader, "reader")
    url = x.upper.removesuffix("/word")
    original = good(x.reader.get(url))["upper"]["opinion_token"]
    assert x.reader.get(x.upper, params={"opinion_token": original}).status_code == 200
    update = good(x.owner.post(url + "/regeneralize", json={"apply": True, "opinion_token": original}))
    current = update["upper"]["opinion_token"]
    assert current != original
    before = x.exports()
    for token in ("", original):
        expired = x.reader.get(x.upper, params={"opinion_token": token})
        assert expired.status_code == 409 and "content-disposition" not in expired.headers
    assert x.exports() == before
    assert good(x.reader.get(url))["upper"]["opinion_token"] == current
    assert x.reader.get(x.upper, params={"opinion_token": current, "chemdraw": True}).status_code == 200
    assert len(x.exports()) == len(before) + 1


def _legacy_opinion(x):
    with x.store.connection(write=True) as db:
        row = db.execute("SELECT body FROM opinions WHERE id=?", (x.opinion,)).fetchone()
        body = json.loads(row[0])
        body["upper_draft"] = {"definitions": [], "notice": ""}
        db.execute("UPDATE opinions SET body=? WHERE id=?", (json.dumps(body), x.opinion))


def _publish_alkoxy(x):
    with x.store.connection(write=True) as db:
        db.execute("UPDATE users SET admin=1 WHERE id=?", (x.actor,))
    login(x.reader, "reader")
    path = x.root + "/layering/rules"
    current = good(x.reader.get(path))
    rule = next(item for item in current["rules"]["l3_rules"] if item["id"] == "c1_6_alkoxy")
    rule["constraint"]["max_carbons"] = 8
    rule["name"] = "C1-C8烷氧基"
    good(x.reader.put(path, json={"rules": current["rules"], "rules_token": current["rules_token"]}))


def _preview_and_list(x):
    preview = good(x.owner.get(x.upper.removesuffix("/word")))
    row = next(item for item in good(x.owner.get(x.root))["opinions"] if item["id"] == x.opinion)
    assert row["opinion_token"] == preview["upper"]["opinion_token"]
    return preview["upper"]["opinion_token"], [item.get("text", "") for item in preview["draft"]["body"]]


@pytest.mark.parametrize("operation", ["no-token", "download", "regenerate", "trial", "preview", "frozen"])
def test_upper_token_tracks_only_rules_that_materialize_the_opinion(drafts, operation):
    x = drafts
    if operation != "frozen":
        _legacy_opinion(x)
    old, text = _preview_and_list(x)
    assert any("C1-C6烷氧基" in p for p in text)
    _publish_alkoxy(x)
    current, changed = _preview_and_list(x)
    path = x.upper.removesuffix("/word") + "/regeneralize"
    if operation == "frozen":
        assert (old, text) == (current, changed)
        assert x.owner.get(x.upper).status_code == 200
    elif operation in ("regenerate", "trial"):
        for args in ({"opinion_token": old}, {}):
            response = x.owner.post(path, json={**args, "apply": operation == "regenerate"})
            assert response.status_code == 409 and "刷新" in response.json()["detail"]
        result = good(x.owner.post(path, json={"opinion_token": current, "apply": True}))
        current = result["upper"]["opinion_token"]
        assert _preview_and_list(x)[0] == current
        assert x.owner.post(path, json={"apply": True}).status_code == 409
        rules = x.root + "/layering/rules"
        reset = {"reset": True, "rules_token": good(x.reader.get(rules))["rules_token"]}
        good(x.reader.put(rules, json=reset))
        assert _preview_and_list(x)[0] == current
    elif operation == "preview":
        assert any("C1-C8烷氧基" in p for p in changed)
        assert old != current
    else:
        params = {} if operation == "no-token" else {"opinion_token": old}
        assert_denied(x.owner.get(x.upper, params=params), 409, x)
    expected = "C1-C6烷氧基" if operation == "frozen" else "C1-C8烷氧基"
    for edit in (False, True):
        word = x.owner.get(x.upper, params={"opinion_token": current, "chemdraw": edit})
        assert word.status_code == 200
        assert any(expected in p.text for p in Document(BytesIO(word.content)).paragraphs)


@pytest.mark.parametrize("operation", ["images", "chemdraw", "regenerate"])
def test_legacy_rules_rechecked_in_delivery_transaction(drafts, monkeypatch, operation):
    x = drafts
    _legacy_opinion(x)
    old, _ = _preview_and_list(x)
    if operation == "regenerate":
        original = layering.generalize_rules

        def change_rules(*args, **kwargs):
            result = original(*args, **kwargs)
            _publish_alkoxy(x)
            return result

        monkeypatch.setattr(layering, "generalize_rules", change_rules)
        path = x.upper.removesuffix("/word") + "/regeneralize"
        assert x.owner.post(path, json={"opinion_token": old, "apply": True}).status_code == 409
        with x.store.connection() as db:
            assert not db.execute("SELECT 1 FROM audit WHERE action='upper_layering.regeneralize'").fetchone()
    else:
        rendered = after_render(monkeypatch, layering, lambda: _publish_alkoxy(x))
        params = {"opinion_token": old, "chemdraw": operation == "chemdraw"}
        assert_denied(x.owner.get(x.upper, params=params), 409, x)
        assert rendered == [operation]
    with x.store.connection() as db:
        body = json.loads(db.execute("SELECT body FROM opinions WHERE id=?", (x.opinion,)).fetchone()[0])
        assert "generalization" not in body["upper_draft"]

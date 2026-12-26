"""Project-wide history changes and per-version confirmations, using only synthetic inputs."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from io import BytesIO

import pytest
from docx import Document
from fastapi.testclient import TestClient

from markush.app import create_app
from tests.support import stage_01
from tests.support.revision_history import _finish, _finish_import, _member, _path, _reference, _state
from tests.support.stage_02 import EXTRA, EXTRA_SMILES, create_reviewed_base, layered_rule
from tests.support.stage1_assessments import sample
from tests.support.workflow import HEADERS, good, login

project_client = stage_01.project_client


def _restore(client, root, source, head, **params):
    return client.post(_path(root, source) + "/restore", params={"expected_head": head, **params})


def _word(client, url):
    response = client.get(url)
    assert response.status_code == 200, response.text[:200]
    return "\n".join(p.text for p in Document(BytesIO(response.content)).paragraphs)


@pytest.fixture
def layered(project_client, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    client, root = project_client
    data, base = create_reviewed_base(client, root)
    case = _reference(client, root, "case")[1]
    support = _reference(client, root, "support")[1]
    rules = layered_rule(data, base, case, support)
    layer = _finish(client, root, client.post(root + "/revisions", json=rules))
    _finish_import(client, root)
    return client, root, base, layer


@pytest.mark.parametrize("role,mode", [("editor", "admin"), ("reviewer", "admin"), ("admin", "off")])
def test_history_read_only_and_both_directions_require_layer_access(layered, role, mode, monkeypatch):
    client, root, base, layer = layered
    _member(client, root, role, admin=role == "admin")
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", mode)
    before = _state(client, root)
    for version in (base, layer):
        assert good(client.get(_path(root, version)))["revision"]["id"] == version
    assert _state(client, root) == before
    assert client.post(_path(root, layer) + "/review", json={}).status_code == 403
    assert _restore(client, root, base, layer).status_code == 403
    assert _state(client, root) == before
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    head = _finish(client, root, _restore(client, root, base, layer))
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", mode)
    before = _state(client, root)
    assert _restore(client, root, layer, head).status_code == 403
    assert _state(client, root) == before


def test_disabled_layer_target_cannot_replace_an_open_base(layered, monkeypatch):
    client, root, base, layer = layered
    head = _finish(client, root, _restore(client, root, base, layer))
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    before = _state(client, root)
    assert _restore(client, root, layer, head).status_code == 403
    assert _state(client, root) == before


def test_cached_admin_cannot_confirm_or_exit_layer_after_demotion(layered, monkeypatch):
    client, root, base, layer = layered
    actor = _member(client, root, "admin", admin=True)
    assert good(client.get("/api/me"))["admin"]
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE users SET admin=0 WHERE id=?", (actor,))
        db.execute("INSERT INTO members VALUES(?,?,?)", (root.split("/")[-1], actor, "reviewer"))
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    before = _state(client, root)
    assert client.post(_path(root, layer) + "/review", json={}).status_code == 403
    assert _restore(client, root, base, layer).status_code == 403
    assert _state(client, root) == before


def test_restore_is_atomic_single_winner_and_rechecks_membership(project_client, monkeypatch):
    client, root = project_client
    source, path = sample(client, root)
    good(client.post(path + "/review", json={}))
    head = _finish(client, root, client.post(path + "/editable-copy"))
    _finish_import(client, root)
    original = _state(client, root)
    assert client.post(path + "/restore").status_code == 409
    assert _restore(client, root, head, head).status_code == 409
    assert _restore(client, root, source, source).status_code == 409
    assert _state(client, root) == original
    # Force a failure after the revision and coverage job were written.
    with monkeypatch.context() as patch:

        def fail(*args):
            raise RuntimeError("synthetic manuscript failure")

        patch.setattr("markush.api.delivery.saved_manuscript", fail)
        with pytest.raises(RuntimeError, match="synthetic manuscript failure"):
            _restore(client, root, source, head)
    assert _state(client, root) == original
    actor = _member(client, root, "editor")
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: _restore(client, root, source, head), range(2)))
    assert sorted(response.status_code for response in responses) == [202, 409]
    winner = next(response for response in responses if response.is_success)
    new = _finish(client, root, winner)
    current, versions, jobs, manuscripts, events, _ = _state(client, root)
    assert current == new and versions[:-1] == original[1]
    assert len(jobs) == len(original[2]) + 1 and jobs[-1]["target"] == new
    assert len(manuscripts) == len(original[3]) + 1
    assert [e["target"] for e in events if e["action"] == "revision.restore"] == [new]
    assert versions[-1]["parent_id"] == head and versions[-1]["author"] == actor
    assert versions[-1]["reviewed_by"] is None and versions[-1]["reviewed_at"] is None
    assert good(client.get(_path(root, new)))["revision"]["restored_from"] == source
    with client.app.state.store.connection(write=True) as db:
        db.execute("DELETE FROM members WHERE user_id=?", (actor,))
    before = _state(client, root)
    assert _restore(client, root, source, new).status_code == 404
    assert client.post(_path(root, new) + "/review", json={}).status_code == 404
    assert _state(client, root) == before


def _assert_confirmation(client, root, version, actor, username, scope, *, system=False):
    path = _path(root, version)
    detail = good(client.get(path))["revision"]
    listed = next(item for item in good(client.get(root))["versions"] if item["id"] == version)
    for item in (detail, listed):
        assert item["reviewed_by"] == actor and item["reviewed_by_name"] == username
        assert item["review_scope"] == scope
        assert item["reviewed_at"] and item["reviewed_at"] == detail["reviewed_at"]
    text = _word(client, path + ("/word?system_only=true" if system else "/word"))
    who = (
        "本机预览已确认此版本（未记录个人身份）"
        if detail["reviewed_locally"]
        else f"账号「{username}」已确认此版本"
    )
    assert who in text and scope in text and version in text
    assert datetime.fromtimestamp(detail["reviewed_at"], UTC).strftime("%Y-%m-%d %H:%M:%S UTC") in text
    assert "IP 已确认" not in text and "IP 复核记录" not in text
    return text


def test_manual_text_does_not_gain_the_system_confirmation(project_client):
    client, root = project_client
    version, path = sample(client, root)
    url = path + "/workspace/manuscript"
    view = good(client.get(url))
    block = view["blocks"][0]
    edited = good(
        client.post(
            url + "/edit",
            json={
                "digest": view["digest"],
                "key": block["key"],
                "action": "write",
                "text": "人工补写" + block["text"],
            },
        )
    )
    actor = _member(client, root, "editor")
    body = {"acknowledge_differences": True, "manuscript_serial": edited["serial"]}
    assert client.post(path + "/review", json={**body, "manuscript_serial": 0}).status_code == 409
    assert client.post(path + "/review", json={"manuscript_serial": edited["serial"]}).status_code == 409
    good(client.post(path + "/review", json=body))
    assert client.post(path + "/review", json=body).status_code == 409
    login(client, "reviewer")
    with client.app.state.store.connection(write=True) as db:
        db.execute("DELETE FROM members WHERE user_id=?", (actor,))
    system = _assert_confirmation(
        client, root, version, actor, "peer", "系统基础稿（不含人工正文）", system=True
    )
    assert "人工补写" not in system and "未能对应" not in system
    manual = _word(client, path + "/word")
    assert "人工补写" in manual and "已确认此版本" not in manual
    copy = _finish(client, root, client.post(path + "/editable-copy"))
    latest = good(client.get(_path(root, copy)))["revision"]
    assert latest["reviewed_by_name"] is None and latest["review_scope"] is None
    assert client.get(path + "/word").status_code == 409


def test_preview_confirmation_has_no_named_ip_signer(tmp_path):
    app = create_app(tmp_path / "local", local_preview=True)
    with TestClient(app, headers=HEADERS, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        root = "/api/projects/" + good(client.post("/api/projects", json={"name": "本地合成稿"}))["id"]
        version, path = sample(client, root)
        good(client.post(path + "/review", json={}))
        actor = good(client.get("/api/me"))["id"]
        _assert_confirmation(client, root, version, actor, "本机预览", "系统基础稿（不含人工正文）")


def test_layered_word_and_confirmation_are_version_specific(layered):
    client, root, base, layer = layered
    actor = _member(client, root, "reviewer")
    path = _path(root, layer)
    good(client.post(path + "/review", json={}))
    assert "IP 已确认版本" not in _word(client, path + "/word")
    _assert_confirmation(client, root, layer, actor, "peer", "分层稿")
    head = _finish(client, root, _restore(client, root, base, layer))
    new = _finish(client, root, _restore(client, root, layer, head))
    unconfirmed = _word(client, _path(root, new) + "/word")
    assert "待确认版本" in unconfirmed and "已确认此版本" not in unconfirmed
    assert layer in unconfirmed and head in unconfirmed
    assert good(client.get(path))["revision"]["reviewed_by"] == actor


def test_restore_distinguishes_original_prior_hits_from_actual_parent(layered, monkeypatch):
    client, root, base, layer = layered
    good(client.post(_path(root, layer) + "/review", json={}))
    prior = _reference(client, root, "prior")[0]
    good(
        client.post(
            f"{root}/documents/{prior}/evidence",
            json={
                "page": 1,
                "label": "原命中",
                "section": "example",
                "excerpt": "合成结构",
                "smiles": EXTRA_SMILES,
            },
        )
    )
    plan = {"base_revision_id": layer, "document_ids": [prior], "excluded_structures": [EXTRA_SMILES]}
    trial = good(
        client.post(root + "/prior-art/preview", json={"base_revision_id": layer, "document_ids": [prior]})
    )
    plan["dependent_structures"] = {"C2": trial["before_ranges"][1]["structures"][:1]}
    trial = good(client.post(root + "/prior-art/preview", json=plan))
    assert not trial["blocked"] and trial["comparison"]["removed"] == [EXTRA_SMILES]
    historical = _finish(
        client,
        root,
        client.post(
            root + "/prior-art/revisions",
            json={"plan": plan, "preview_token": trial["preview_token"], "reason": "排除合成命中"},
        ),
    )
    old = _path(root, historical)
    good(client.post(old + "/review", json={"note": "历史稿已核对"}))
    actor = _member(client, root, "editor")
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "off")
    parent = _finish(client, root, _restore(client, root, base, historical))
    source = historical
    for _ in range(2):
        new = _finish(client, root, _restore(client, root, source, parent))
        path = _path(root, new)
        detail = good(client.get(path))
        rev = detail["revision"]
        assert rev["parent_id"] == parent and rev["restored_from"] == source
        assert rev["prior_before_id"] == layer and rev["reviewed_at"] is None and not detail["review_note"]
        assert rev["data"]["prior_review"]["before"][0]["matches"][0]["smiles"] == EXTRA_SMILES
        assert not detail["prior_comparison"]["removed"]
        assert "待确认版本" in _word(client, path + "/word")
        assert client.post(path + "/review", json={"note": "  "}).status_code == 400
        good(client.post(path + "/review", json={"note": "本次版本已核对"}))
        text = _assert_confirmation(client, root, new, actor, "peer", "现有技术修订稿")
        assert f"历史对照依据版本 {layer}" in text and f"改前版本 {parent}" in text
        assert "历史依据命中 · 原命中" in text and "改前命中 · 原命中" not in text
        assert "版本确认说明" in text and "本次版本已核对" in text and "历史稿已核对" not in text
        parent = _finish(client, root, _restore(client, root, base, new))
        source = new
    assert good(client.get(old))["review_note"] == "历史稿已核对"
    with client.app.state.store.connection(write=True) as db:
        db.execute(
            "UPDATE jobs SET status='failed', result=NULL WHERE kind='coverage' AND target=?", (parent,)
        )
    pending = _finish(client, root, _restore(client, root, historical, parent))
    text = _word(client, _path(root, pending) + "/word")
    assert "改前版本的结构对照待核对" in text and "见上方与改前版本的对照" not in text
    assert f"历史对照依据版本 {layer}" in text


@pytest.mark.parametrize("legacy", ["signature", "old_snapshot", "missing_snapshot"])
def test_direct_prior_restore_requires_the_saved_evidence_and_is_independent_of_layering(
    project_client, monkeypatch, legacy
):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "off")
    client, root = project_client
    _, base = create_reviewed_base(client, root)
    prior = _reference(client, root, "prior")[0]
    plan = {"base_revision_id": base, "document_ids": [prior]}
    token = good(client.post(root + "/prior-art/preview", json=plan))["preview_token"]
    saved = _finish(
        client,
        root,
        client.post(
            root + "/prior-art/revisions",
            json={"plan": plan, "preview_token": token, "reason": "从基础稿直接对照"},
        ),
    )
    head = _finish(client, root, _restore(client, root, base, saved))
    _finish_import(client, root)
    if legacy != "signature":
        with client.app.state.store.connection(write=True) as db:
            db.execute(
                "UPDATE revisions SET data=json_remove(data,'$.prior_review.evidence_signature') WHERE id=?",
                (saved,),
            )
            if legacy == "missing_snapshot":
                db.execute("UPDATE jobs SET payload=json_remove(payload,'$.prior') WHERE target=?", (saved,))
        if legacy == "missing_snapshot":
            before = _state(client, root)
            assert _restore(client, root, saved, head).status_code == 409
            assert _state(client, root) == before
            return
    new = _finish(client, root, _restore(client, root, saved, head))
    good(client.post(_path(root, new) + "/review", json={"note": "直接对照"}))
    head = _finish(client, root, _restore(client, root, base, new))
    good(
        client.post(
            f"{root}/documents/{prior}/evidence",
            json={
                "page": 1,
                "label": "新增依据",
                "section": "example",
                "excerpt": "合成核对",
                "smiles": EXTRA_SMILES,
            },
        )
    )
    before = _state(client, root)
    assert _restore(client, root, saved, head).status_code == 409
    assert _state(client, root) == before


def test_legacy_restore_cannot_invent_prior_basis_or_compare_to_a_failed_job(project_client):
    client, root = project_client
    _, base = create_reviewed_base(client, root)
    prior = _reference(client, root, "prior")[0]
    plan = {"base_revision_id": base, "document_ids": [prior]}
    token = good(client.post(root + "/prior-art/preview", json=plan))["preview_token"]
    source = _finish(
        client,
        root,
        client.post(
            root + "/prior-art/revisions", json={"plan": plan, "preview_token": token, "reason": "历史对照"}
        ),
    )
    parent = _finish(client, root, _restore(client, root, base, source))
    old = _finish(client, root, _restore(client, root, source, parent))
    with client.app.state.store.connection(write=True) as db:
        db.execute(
            "DELETE FROM audit WHERE action='revision.restore_source' AND json_extract(target,'$.revision_id')=?",
            (old,),
        )
        db.execute(
            "UPDATE jobs SET status='failed',result=NULL WHERE kind='coverage' AND target=?", (parent,)
        )
    detail = good(client.get(_path(root, old)))
    assert detail["revision"]["restored_from"] is None and detail["revision"]["prior_before_id"] is None
    assert detail["prior_comparison"] is None
    text = _word(client, _path(root, old) + "/word")
    assert "历史对照依据版本 待核对" in text and "改前版本的结构对照待核对" in text
    assert "见上方与改前版本的对照" not in text


def test_changed_prior_or_withdrawn_reference_blocks_new_writes(layered):
    client, root, base, layer = layered
    good(client.post(_path(root, layer) + "/review", json={}))
    prior = _reference(client, root, "prior")[0]
    plan = {"base_revision_id": layer, "document_ids": [prior]}
    trial = good(client.post(root + "/prior-art/preview", json=plan))
    source = _finish(
        client,
        root,
        client.post(
            root + "/prior-art/revisions",
            json={"plan": plan, "preview_token": trial["preview_token"], "reason": "仅核查原件"},
        ),
    )
    path = _path(root, source)
    support = good(client.get(path))["revision"]["data"]["support_evidence_ids"][0]
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE evidence SET superseded=1 WHERE id=?", (support,))
    before = _state(client, root)
    assert client.post(path + "/review", json={"note": "支持已失效"}).status_code == 409
    assert _state(client, root) == before
    head = _finish(client, root, _restore(client, root, base, source))
    before = _state(client, root)
    for target in (source, layer):
        assert _restore(client, root, target, head).status_code == 409
    assert _state(client, root) == before
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE evidence SET superseded=0 WHERE id=?", (support,))
    good(
        client.post(
            f"{root}/documents/{prior}/evidence",
            json={
                "page": 1,
                "label": "新增命中",
                "section": "example",
                "excerpt": "新证据",
                "smiles": EXTRA_SMILES,
            },
        )
    )
    before = _state(client, root)
    assert _restore(client, root, source, head).status_code == 409
    assert _state(client, root) == before


def test_restored_layer_keeps_original_adoption_and_withdrawn_case_is_read_only(project_client, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    client, root = project_client
    _, base = create_reviewed_base(client, root)
    other = "/api/projects/" + good(client.post("/api/projects", json={"name": "合成共享案例"}))["id"]
    foreign, _ = sample(client, other)
    case, case_id = _reference(client, other, "case")
    share = f"{other}/documents/{case}/share"
    good(client.put(share, params={"shared": True}))
    support = _reference(client, root, "support")[1]
    refs = [case_id, support]
    packet = good(
        client.post(root + "/packets", json={"task": "layering", "revision_id": base, "evidence_ids": refs})
    )
    suggestion = {
        "severity": "info",
        "claim_id": "C1",
        "text": "新增合成组合",
        "evidence_ids": refs,
        "layering": {"edits": [{"group": "式 I", "add": [EXTRA]}], "observed_dependent": True},
    }
    opinion = good(
        client.post(
            root + "/opinions",
            json={"packet_id": packet["packet_id"], "source": "human", "suggestions": [suggestion]},
        )
    )["ids"][0]
    path = f"{root}/layering/{opinion}"
    headers = {"X-Markush-Preview": good(client.get(path + "/preview"))["preview_token"]}
    layer = _finish(client, root, client.post(path + "/apply", headers=headers, json={"reason": "核对合成支持"}))
    head = _finish(client, root, _restore(client, root, base, layer))
    before = _state(client, root)[-1]
    _member(client, root, "editor")
    assert _restore(client, root, foreign, head).status_code == 404
    new = _finish(client, root, _restore(client, root, layer, head))
    assert _state(client, root)[-1] == before and before[0]["applied_revision"] == layer
    assert f"历史稿采纳建议 {opinion}" in _word(client, _path(root, new) + "/word")
    login(client, "reviewer")
    good(client.put(share, params={"shared": False}))
    snapshot = _state(client, root)
    assert good(client.get(_path(root, layer)))["references"][0]["title"] == "证据共享已撤回"
    assert _restore(client, root, layer, new).status_code == 404
    assert client.post(_path(root, new) + "/review", json={}).status_code == 404
    assert _state(client, root) == snapshot

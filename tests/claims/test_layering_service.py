"""The HTTP and background paths share the same upper draft write boundary."""

import sqlite3
import subprocess
import sys

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from markush import review
from markush.app import create_app
from tests.support.stage_02 import create_reviewed_base
from tests.support.workflow import HEADERS, PASSWORD, good, login, upload


def test_prompt_and_policy_load_without_runtime_services():
    source = """
import sys
from markush.claims.review_policy import upper_prompt, validate_patent_guidance
assert not {'fastapi', 'markush.work', 'markush.storage', 'docx',
            'markush.agents.providers.workbuddy_sdk'}.intersection(sys.modules)
"""
    subprocess.run([sys.executable, "-B", "-c", source], check=True)


def test_guidance_requires_a_known_page_and_strict_subset():
    observed = {
        "groups": [
            {
                "group": "I",
                "variables": [{"site": 1, "variable": "R1", "l3_categories": [{"name": "A"}, {"name": "B"}]}],
            }
        ]
    }
    candidate = {"group": "I", "site": "R1", "case_ids": ["e1"], "preferred_l3": ["A"]}

    def plans(**overrides):
        raw = {"site_plans": [dict(candidate, **overrides)]}
        return review.validate_patent_guidance(raw, observed, {"e1"})["site_plans"]

    assert plans()[0]["preferred_l3"] == ["A"]
    assert not plans(case_ids=["unavailable"])
    assert not plans(preferred_l3=["A", "B"])
    assert not plans(preferred_l3=["unknown"])
    assert not plans(case_ids=123)
    assert not plans(preferred_l3="A", note=["invalid"])
    malformed = {"style_notes": [{"case_ids": ["e1"], "note": {}}], "site_plans": True}
    assert review.validate_patent_guidance(malformed, observed, {"e1"}) == {"style_notes": [], "site_plans": []}


def test_revoked_before_send_rejects_every_provider_without_io(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("revocation must be checked before sending the prompt")

    monkeypatch.setattr(review, "request_suggestions", forbidden)
    monkeypatch.setattr(review, "ask_deepseek", forbidden)
    monkeypatch.setattr(review.workbuddy_sdk, "complete", forbidden)
    for provider in ("workbuddy_api", "workbuddy_sdk", "deepseek"):
        with pytest.raises(HTTPException) as rejected:
            review.upper_model_response(provider, "prompt", None, None, [], before_send=lambda: False)
        assert rejected.value.status_code == 409
        assert "授权" in rejected.value.detail


def test_upper_job_reports_access_errors_without_http_status(monkeypatch):
    from markush.claims import upper_service
    from markush.jobs import models

    def lose_access(*args, **kwargs):
        raise HTTPException(403, "unavailable page")

    monkeypatch.setattr(models, "authorized_user", lambda *_: {"id": "actor"})
    monkeypatch.setattr(upper_service, "prepare_upper_layering", lose_access)
    with pytest.raises(ValueError, match="^unavailable page$"):
        models.upper_layering(None, {"project_id": "p", "target": "r"}, {}, None, lambda: True)


@pytest.mark.parametrize("failure", ["revoked", "stale", "audit"])
def test_upper_layering_rollback_after_model_call(tmp_path, failure, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path)
    store = app.state.store
    with TestClient(app, headers=HEADERS) as client:
        actor = store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = good(client.post("/api/projects", json={"name": "review write boundary"}))["id"]
        root = f"/api/projects/{project}"
        _, base = create_reviewed_base(client, root)
        upload(client, root, "case", "Claim 1. A pyridine compound with layered dependent claims.")
        sent = []

        def suggest(_prompt, _root, *, before_send):
            assert before_send()
            sent.append(True)
            # An independent writer must be able to commit during the model call.
            with store.connection(write=True) as db:
                if failure == "stale":
                    db.execute("UPDATE projects SET head_id=NULL WHERE id=?", (project,))
                elif failure == "audit":
                    db.execute("""CREATE TRIGGER fail_review BEFORE INSERT ON audit
                                   WHEN NEW.action='upper_layering.generate'
                                   BEGIN SELECT RAISE(ABORT, 'synthetic rollback'); END""")
            return {"suggestions": []}

        monkeypatch.setattr(review, "workbuddy_api_available", lambda root: True)
        monkeypatch.setattr(review, "request_suggestions", suggest)
        with pytest.raises(sqlite3.IntegrityError if failure == "audit" else HTTPException) as rejected:
            review.execute_upper_layering(
                store,
                project,
                base,
                {"id": actor, "admin": False},
                before_send=lambda: failure != "revoked" or not sent,
            )
        assert sent == [True]
        if failure != "audit":
            assert rejected.value.status_code == 409
            assert ("授权" if failure == "revoked" else "基础稿") in rejected.value.detail
        else:
            assert "synthetic rollback" in str(rejected.value)
        with store.connection() as db:
            for table in ("packets", "opinions"):
                assert not db.execute(f"SELECT 1 FROM {table} WHERE project_id=?", (project,)).fetchone()
            assert not db.execute(
                "SELECT 1 FROM audit WHERE project_id=? AND action='upper_layering.generate'", (project,)
            ).fetchone()

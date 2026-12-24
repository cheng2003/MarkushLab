"""Shared stage 01 fixtures and assertions."""
from tests.support.stage1_test_actions import confirm_change
import pytest
from fastapi.testclient import TestClient
from markush.app import create_app
from tests.support.workflow import HEADERS, PASSWORD, good, login, wait_job


@pytest.fixture
def project_client(tmp_path):
    app = create_app(tmp_path / "instance")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "合成 CSV 验证"}))["id"]
        yield client, project


def save_rules(client, project, batch, groups, parent=None, *, confirm=False):
    response = client.post(project + "/revisions", json={
        "stage": 1, "batch_id": batch, "title": "合成 CSV 基础稿", "groups": groups, "parent_id": parent,
    })
    revision = good(confirm_change(client, response) if confirm else response)
    return revision["revision_id"], wait_job(client, project, revision["job_id"])

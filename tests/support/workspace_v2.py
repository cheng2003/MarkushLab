"""Shared workspace v2 fixtures and assertions."""
import secrets
import time
import pytest
from fastapi.testclient import TestClient
from markush.app import create_app


HEADERS = {"X-Markush-Request": "1"}


TABLE = "ID,SMILES\n001,COc1ccc(F)cc1\n010,CCOc1ccc(F)cc1\n011,CCCOc1ccc(F)cc1\n"


def post(client, url, **kwargs):
    result = client.post(url, **kwargs)
    assert result.is_success, result.text
    return result.json()


def upload(client, root, text=TABLE, query="?start=validate_only"):
    return client.post(root + "/imports" + query, files={"file": ("sample.csv", text, "text/csv")})


def wait(client, url):
    for _ in range(300):
        job = client.get(url).json()
        if job["status"] == "done":
            return job["result"]
        assert job["status"] != "failed", job["error"]
        time.sleep(.05)
    pytest.fail("local computation did not finish")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    app = create_app(tmp_path / "sandbox")
    with TestClient(app, headers=HEADERS) as client:
        key = secrets.token_hex(20)
        for name in ("writer", "peer"):
            app.state.store.add_user(name, key)
        post(client, "/api/login", json=dict(username="writer", password=key))
        root = "/api/projects/" + post(client, "/api/projects", json={"name": "Workspace"})["id"]
        yield client, root, key

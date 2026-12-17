"""Helpers for explicitly previewing and applying stage-one edits in tests."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def confirm_change(client, response):
    """Only for an edit that is expected to stop for explicit user approval."""
    assert response.status_code == 409, response.text[:500]
    detail = response.json()["detail"]
    assert detail["code"] == "stage1_confirmation_required"
    assert detail["strict"]["requires_confirmation"]
    return client.post("/api" + detail["apply_path"], json={
        "preview_id": detail["preview_id"], "choice": "strict", "confirmed": True,
    })


def core_edit(client, path, *, json, allow_external=False):
    url = urlsplit(path)
    query = parse_qsl(url.query)
    def endpoint(action):
        return urlunsplit(url._replace(path=url.path + "/" + action, query=urlencode(query)))
    preview = client.post(endpoint("preview"), json=json)
    if preview.status_code != 200:
        return preview
    return client.post(endpoint("apply"), json={
        "allow_external": allow_external, "preview_id": preview.json()["preview_id"], "choice": "strict", "confirmed": True,
    })


def restore_revision(client, path):
    project = path.split("/revisions/", 1)[0]
    state = client.get(project)
    assert state.status_code == 200, state.text
    return client.post(path, params={"expected_head": state.json()["project"]["head_id"]})

"""A reason confirmed for one preview cannot be sent to a different target."""

import pytest

from tests.support.revision_history import _finish_import, _reference, _state
from tests.support.stage_01 import project_client
from tests.support.stage_02 import EXTRA, create_reviewed_base
from tests.support.workflow import good

__all__ = ["project_client"]


@pytest.mark.parametrize("change", ["target", "missing", "legacy", "changed", "during", "unchanged"])
def test_adoption_is_bound_to_the_displayed_preview(project_client, monkeypatch, change):
    from markush.claims import layering

    client, root = project_client
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    _, base = create_reviewed_base(client, root)
    ids = [_reference(client, root, kind)[1] for kind in ("case", "support")]
    packet = good(
        client.post(root + "/packets", json={"task": "layering", "revision_id": base, "evidence_ids": ids})
    )

    def submit(label):
        suggestion = {
            "severity": "info",
            "claim_id": "C1",
            "text": label,
            "evidence_ids": ids,
            "layering": {"edits": [{"group": "式 I", "add": [EXTRA]}], "observed_dependent": True},
        }
        return good(
            client.post(
                root + "/opinions",
                json={"packet_id": packet["packet_id"], "source": "human", "suggestions": [suggestion]},
            )
        )["ids"][0]

    first, second = submit("第一条合成建议"), submit("第二条合成建议")
    _finish_import(client, root)
    path = root + "/layering/"
    preview = good(client.get(path + first + "/preview"))
    assert not preview["gaps"]
    actor = good(client.get("/api/me"))["id"]
    headers = {"X-Markush-Actor": actor}
    if change == "legacy":
        headers = {}
    elif change != "missing":
        headers["X-Markush-Preview"] = preview["preview_token"]
    target = second if change == "target" else first

    def replace_suggestion():
        with client.app.state.store.connection(write=True) as db:
            db.execute("UPDATE opinions SET body=json_set(body,'$.text','已改写') WHERE id=?", (first,))

    if change == "changed":
        replace_suggestion()
    elif change == "during":
        render = layering.make_preview

        def mutate(*args):
            result = render(*args)
            replace_suggestion()
            return result

        monkeypatch.setattr(layering, "make_preview", mutate)
    before = _state(client, root)
    response = client.post(path + target + "/apply", headers=headers, json={"reason": "仅适用于第一条的理由"})
    if change == "unchanged":
        assert response.status_code == 201
        assert _state(client, root)[0] == response.json()["revision_id"]
    else:
        assert response.status_code == 409
        after = _state(client, root)
        assert after[:-1] == before[:-1]
        assert all(row["status"] == "open" and not row["resolution"] for row in after[-1])

"""Job and revision evidence, including a locked exception and legacy results."""
from markush.storage import decode, encode
from tests.support.review_examples import batch_request, series, table
from tests.support.workspace_v2 import lab, post, upload, wait


def test_fragment_sources_and_saved_history_are_read_only_and_scoped(lab):
    client, root, secret = lab
    core, values = series("12")
    batch = upload(client, root, table(values)).json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"

    def start(head):
        job = post(client, path, json=dict(core=core, expected_head=head))["job_id"]
        url = root + "/jobs/" + job
        result = wait(client, url)
        assert "_fragment_index" not in result
        assert "fragment_summary" not in result
        assert client.get(url + "/drawing-fragments").json()["summary"]["molecules"] == 12
        return dict(job_id=job, expected_head=head), result, url + "/drawing-fragments"

    def save(body):
        preview = post(client, path + "/preview", json=body)
        return post(client, path + "/apply", json=dict(expected_head=body["expected_head"],
                    preview_id=preview["preview_id"], confirmed=True))["revision_id"]

    body, trial, url = start(None)
    found = client.get(url + "?site=R1").json()
    assert found["batch"] == batch and not found["historical"] and not found["reconstructed"]
    group, = found["groups"]
    fragment, = group["fragments"]
    assert fragment["count"] == 12 and fragment["states"] == {"split_pending": 12}
    query = "?fragment=" + fragment["id"] + "&identifier=012"
    item, = client.get(url + query).json()["groups"][0]["fragments"][0]["sources"]
    assert item["line"] == 13 and item["id"] == "012" and item["choices"] == 2
    assert client.get(url + "?fragment=no").json()["groups"] == []
    chosen = trial["position_choices"][0]["options_by_id"]["012"]
    family = next(f for f in trial["families"] if "012" in f["ids"])
    opposite = next(o for o in family["options"] if o["key"] != chosen)
    first = save(dict(body, selections=[dict(family=family["key"], option=opposite["key"], ids=["012"])],
                      lock=True))
    body2, trial2, new = start(first)
    assert trial2["protected_ids"] == ["012"]
    locked, = client.get(new + query).json()["groups"][0]["fragments"][0]["sources"]
    assert locked["protected"] and locked["id"] == "012"
    assert client.get(new + "?site=R2").json()["groups"][0]["fragments"][0]["count"] == 12
    assert client.get(url).json()["historical"]
    second = save(dict(body2, **batch_request(trial2)))
    saved = client.get(root + "/revisions/" + second + "/drawing-fragments?site=R1").json()
    assert saved["assigned"] == 12 and not saved["unassigned"] and not saved["historical"]
    persisted, = saved["formulas"][0]["groups"][0]["fragments"]
    assert persisted["id"] == fragment["id"] and persisted["count"] == 12
    assert persisted["states"] == {"verified": 12}
    with client.app.state.store.connection(write=True) as db:
        old = decode(db.execute("SELECT result FROM jobs WHERE id=?", (body["job_id"],)).fetchone()[0])
        del old["_fragment_index"]
        original = encode(old)
        db.execute("UPDATE jobs SET result=? WHERE id=?", (original, body["job_id"]))
    restored = client.get(url + "?site=R1").json()
    assert restored["reconstructed"] and restored["historical"] and restored["groups"] == found["groups"]
    with client.app.state.store.connection() as db:
        assert db.execute("SELECT result FROM jobs WHERE id=?", (body["job_id"],)).fetchone()[0] == original
    other = "/api/projects/" + post(client, "/api/projects", json={"name": "Elsewhere"})["id"]
    assert client.get(url.replace(root, other)).status_code == 404
    assert client.get(other + "/revisions/" + second + "/drawing-fragments").status_code == 404
    post(client, "/api/login", json=dict(username="peer", password=secret))
    assert client.get(url).status_code == 404
    assert client.get(root + "/revisions/" + second + "/drawing-fragments").status_code == 404

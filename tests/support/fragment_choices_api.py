"""Shared fragment choices api fixtures and assertions."""
from tests.support.review_examples import series, table
from tests.support.fragment_choices import pick
from tests.support.workspace_v2 import lab, post, upload, wait


def start(lab):
    client, root, _ = lab
    core, values = series("12")
    batch = upload(client, root, table(values)).json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"

    def draw(head):
        job = post(client, path, json=dict(core=core, expected_head=head))["job_id"]
        request = dict(job_id=job, expected_head=head)
        trial = wait(client, root + "/jobs/" + job)
        result = post(client, path + "/fragment-choices", json=request)
        return request, trial, result

    return client, root, path, draw


def choose(trial, fragment, n, ids=None):
    recipe = pick(fragment, n, ids)
    cut = next(c for c in fragment["cuts"] if c["id"] == recipe["cut"])
    by_id = {k: cut["options_by_id"][k][0] for k in recipe["ids"]}
    return dict(fragment_picks=[recipe], selections=[
        dict(family=f["key"], option=o["key"], ids=subset)
        for f in trial["families"] for o in f["options"]
        if (subset := [k for k in f["ids"] if by_id.get(k) == o["key"]])])


def commit(client, path, head, preview):
    return post(client, path + "/apply", json=dict(expected_head=head, preview_id=preview["preview_id"],
                                                   confirmed=True))["revision_id"]

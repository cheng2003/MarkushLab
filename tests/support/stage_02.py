"""Shared stage 02 fixtures and assertions."""
from tests.support.workflow import GROUP, good, upload, wait_job


OBSERVED = list(GROUP["assignments"].values())


EXTRA = ["Cl[*:1]", "CC[*:2]"]


EXTRA_SMILES = "CCc1ccnc(Cl)c1"


def create_reviewed_base(client, project):
    batch = good(client.post(project + "/demo"))
    item = {"stage": 1, "batch_id": batch["batch_id"], "title": "已核对基础稿",
            "groups": [GROUP], "write_combination_limits": True}
    version = good(client.post(project + "/revisions", json=item))
    assert wait_job(client, project, version["job_id"])["validation"]["status"] == "verified"
    good(client.post(project + f"/revisions/{version['revision_id']}/review", json={}))
    wait_job(client, project, batch["job_id"])
    return item, version["revision_id"]


def layered_rule(data, base, case, support):
    return {**data, "parent_id": base, "stage": 2, "title": "合成分层稿",
            "groups": [{**GROUP, "combinations": OBSERVED + [EXTRA]}],
            "claims": [{"id": "C1"}, {"id": "C2", "parent": "C1", "combinations": {"式 I": OBSERVED}}],
            "case_evidence_ids": [case], "support_evidence_ids": [support], "reason": "按案例扩展母项，保留已观察组合为优选。"}

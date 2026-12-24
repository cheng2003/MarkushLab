"""Audit evidence is private, scoped, and cannot change a candidate or saved revision."""
import json

import pytest

from markush.chemistry import import_csv, normalize_markush_smiles
from markush.drawing_diagnostics import DrawingTrace
from markush.drawing_scratch import job_payload
from markush.stage1_drawing import catalog
from tests.support.review_examples import batch_request, series, table
from tests.support.workspace_v2 import lab, post, upload, wait


def sample(name, protected=()):
    core, values = series(name)
    records = import_csv(table(values).encode(), retain_unspecified=True)
    formula = dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)
    return job_payload(formula, None, False, "", records, dict(history={}, protected=list(protected)))


def observe(payload):
    trace = DrawingTrace(payload)
    trial = catalog(payload, trace=trace)
    return trial, trace.finish(trial)


@pytest.mark.parametrize("name", ["12", "complex", "remote", "same", "bridge", "adjacent", "5", "6", "7"])
def test_observation_preserves_every_choice_and_never_serializes_structures(name):
    payload = sample(name)
    original = catalog(payload)
    trial, report = observe(payload)
    assert trial == original
    assert report["version"] == payload["version"]
    serialized = json.dumps(report)
    for record, row in zip(payload["records"], report["rows"], strict=True):
        assert record["raw"] not in serialized and record["key"] not in serialized
        assert "[*:" not in serialized and payload["formula"]["core"] not in serialized
        assert row["line"] == record["line"] and row["id"] == record["id"]
        assert [entry["stage"] for entry in row["stages"]] == [
            "candidates", "equivalence", "history", "inner_links", "cut_review", "batch", "return"]
        final = row["stages"][-1]
        count = int(row["id"] in trial["auto"]) + sum(
            len(f["options"]) for f in trial["families"] if row["id"] in f["ids"])
        assert final["count"] == count == len(row.get("assignment_refs", []))
        assert not row["errors"]
        if final["state"] == "search_limited":
            assert not count and not row["rebuild"].get("matched")
        else:
            assert row["rebuild"]["matched"] >= count


def test_records_only_the_sites_that_changed_and_distinguishes_unrelated_changes():
    _, report = observe(sample("remote"))
    swap = report["rows"][0]["stages"][1]
    assert swap["changed_sites"] == ["R4", "R5"]
    assert swap["count"] == 2
    _, twelve = observe(sample("12", ["012"]))
    assert len({f["ref"] for r in twelve["rows"] for f in r["fragments"]
                if f["sites"] == ["R1", "R2"] and f["source"] == "unsplit"}) == 1
    assert len({f["ref"] for r in twelve["rows"] for f in r["fragments"] if f["sites"] == ["R3"]}) == 11
    assert twelve["rows"][-1]["stages"] == [dict(stage="return", count=0, state="protected", reason="protected")]


def test_proof_error_is_private_and_preserves_the_unresolved_candidates(monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("do-not-export-structures-or-details")
    monkeypatch.setattr("markush.site_equivalence._orbit", fail)
    payload = sample("same")
    actual, report = observe(payload)
    assert actual == catalog(payload)
    row = report["rows"][0]
    assert row["stages"][1]["reason"] == "proof_error"
    assert row["errors"] == [dict(stage="equivalence", function="_orbit", type="ValueError")]
    assert "do-not-export" not in json.dumps(report)


def test_search_failure_does_not_look_like_a_successful_rebuild(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("private raw structure")
    monkeypatch.setattr("markush.stage1_candidates.rebuild", fail)
    _, report = observe(sample("12"))
    assert "private raw" not in json.dumps(report)
    for row in report["rows"]:
        assert row["stages"][-1]["state"] == "calculation_failed"
        assert row["errors"] == [dict(stage="candidates", function="_solve_options.accept", type="RuntimeError")]
        assert not row["rebuild"].get("matched")


def test_landing_identity_survives_the_position_catalog():
    from tests.support.variable_attachment import LEFT, RIGHT, formula, records, ring_rule
    group = formula(LEFT[0].format("[*:8]" + RIGHT[0]))
    p = dict(formula=dict(group, positions=ring_rule(group)), records=records()[:2], history={}, protected=[])
    actual, report = observe(p)
    assert actual == catalog(p)
    for row in report["rows"]:
        assert row["landings"] == [actual["auto_landing"][row["id"]]]
        assert row["stages"][-1]["reason"] == "position_catalog"


def test_private_job_report_locks_replay_restore_and_access_control(lab):
    client, root, secret = lab
    core, values = series("12")
    batch = upload(client, root, table(values)).json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"

    def start(head):
        job = post(client, path, json=dict(core=core, expected_head=head))["job_id"]
        url = root + "/jobs/" + job
        trial = wait(client, url)
        assert "diagnostics" not in trial
        assert "assignment_refs" not in client.get(url).text
        return dict(job_id=job, expected_head=head), trial, url + "/drawing-diagnostics"

    def save(body):
        preview = post(client, path + "/preview", json=body)
        assert not preview["strict"]["lost"]
        return post(client, path + "/apply", json=dict(expected_head=body["expected_head"],
                    preview_id=preview["preview_id"], confirmed=True))["revision_id"]

    def read(head):
        return client.get(root + "/revisions/" + head + "/workspace/variables").json()

    body, trial, url = start(None)
    report = client.get(url).json()
    assert report["available"] and len(report["rows"]) == 12 and report["revision"] is None
    assert all(s not in json.dumps(report) for s in values)
    assert client.get(url + "?line=789").json()["rows"] == []
    chosen = trial["position_choices"][0]["options_by_id"]["012"]
    family = next(f for f in trial["families"] if "012" in f["ids"])
    opposite = next(o for o in family["options"] if o["key"] != chosen)
    first = save(dict(body, selections=[dict(family=family["key"], option=opposite["key"], ids=["012"])], lock=True))
    initial = read(first)
    body2, trial2, second_url = start(first)
    assert trial2["protected_ids"] == ["012"]
    evidence = client.get(second_url + "?line=13").json()
    assert evidence["revision"] == first
    locked, = evidence["rows"]
    assert locked["id"] == "012" and locked["protection"] == dict(kind="lock", revision=first)
    picks = batch_request(trial2)
    assert {k for s in picks["selections"] for k in s["ids"]} == {f"{i:03d}" for i in range(1, 12)}
    second = save(dict(body2, **picks))
    completed = read(second)
    assert all(row["rebuilt"] for row in completed["rows"])
    def ownership(row):
        return {slot: [{k: v for k, v in cell.items() if k != "id"} for cell in cells]
                for slot, cells in row["cells"].items()}

    # Value-table indices can change after adding rows. Compare actual atoms and anchors.
    assert completed["rows"][-1]["locked"]
    assert ownership(completed["rows"][-1]) == ownership(initial["rows"][-1])
    for row in completed["rows"]:
        near, far = ([4], [5, 6]) if row["id"] == "012" else ([4, 5], [6])
        assert row["cells"]["0/R1"][0]["atoms"] == near
        assert row["cells"]["0/R2"][0]["atoms"] == far
    restored = post(client, root + "/revisions/" + first + "/restore?expected_head=" + second)
    wait(client, root + "/jobs/" + restored["job_id"])
    reopened = read(restored["revision_id"])
    assert reopened["variables"] == initial["variables"] and reopened["rows"] == initial["rows"]
    assert client.get(second_url + "?line=13").json() == evidence
    other = "/api/projects/" + post(client, "/api/projects", json={"name": "Elsewhere"})["id"]
    assert client.get(url.replace(root, other)).status_code == 404
    with client.app.state.store.connection(write=True) as db:
        db.execute("DELETE FROM drawing_diagnostics WHERE job_id=?", (body["job_id"],))
    assert client.get(url).json() == dict(available=False, status="done")
    post(client, "/api/login", json=dict(username="peer", password=secret))
    assert client.get(second_url).status_code in (403, 404)


def test_invalid_and_preflight_block_have_no_fictitious_rebuild():
    payload = sample("12", ["002"])
    payload["formula"]["core"] = "[*:7][*:13].Fc1ccccc1[*:2]"
    payload["records"][-1]["problems"] = ["private input problem"]
    actual, report = observe(payload)
    assert actual == catalog(payload)
    assert "private input problem" not in json.dumps(report)
    assert [report["rows"][i]["stages"][-1]["state"] for i in (0, 1, -1)] == [
        "drawing_blocked", "protected", "invalid_input"]
    assert all(row["rebuild"] == {"observed": False} for row in report["rows"])


def test_trial_budget_is_independent_from_candidate_search(lab):
    client, root, _ = lab
    core, values = series("12")
    batch = upload(client, root, table(values)).json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"
    job = post(client, path, json=dict(core=core, expected_head=None))["job_id"]
    trial = wait(client, root + "/jobs/" + job)
    report = post(client, path + "/assist", json=dict(job_id=job, expected_head=None))
    assert any("自动试算上限" in q["reason"] for q in report["questions"])
    assert not trial["pending"] and len(trial["position_choices"][0]["options_by_id"]) == 12
    assert not client.get(root + "/workspace").json()["project"]["head_id"]

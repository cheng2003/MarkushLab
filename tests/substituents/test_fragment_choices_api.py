"""First-drawing cut replay through real isolated HTTP jobs and revision storage."""
from copy import deepcopy

import pytest
from rdkit import Chem

from markush.stage1_drawing import history_for
from markush.storage import decode, encode
from tests.support.review_examples import series, table
from tests.support.fragment_choices import pick
from tests.support import workspace_v2
from tests.support.workspace_v2 import post, upload, wait
from tests.support.fragment_choices_api import choose, commit, start

lab = workspace_v2.lab


@pytest.mark.parametrize("lock", [True, False])
def test_keep_one_deliberate_exception_and_reject_concurrent_updates(lab, lock):
    client, root, path, draw = start(lab)
    initial, trial, first_menu = draw(None)
    original, = first_menu["fragments"]
    exception = choose(trial, original, 1, ["012"])["selections"]
    first = post(client, path + "/preview", json=dict(initial, selections=exception, lock=lock))
    head = commit(client, path, None, first)
    data, current, result = draw(head)
    fragment, = result["fragments"]
    assert fragment["id"] == original["id"]
    assert len(fragment["rows"]) == 12
    by_id = {r["id"]: r["state"] for r in fragment["rows"]}
    assert by_id["012"] == ("protected" if lock else "previous")
    assert list(by_id.values()).count("available") == 11
    picks = choose(current, fragment, 2)
    assert all("012" not in c["options_by_id"] for c in fragment["cuts"])
    bad = deepcopy(picks)
    bad["fragment_picks"][0]["ids"].append("012")
    assert client.post(path + "/preview", json=dict(data, **bad)).status_code == 409
    body = dict(data, **picks)
    preview = post(client, path + "/preview", json=body)
    competing = post(client, path + "/preview", json=dict(data, **choose(current, fragment, 1)))
    summary = preview["strict"]["drawing_summary"]
    assert summary["fragment_picks"] == picks["fragment_picks"]
    assert len(summary["batch_sources"]) == 11 and summary["verified"] == 12
    saved = commit(client, path, head, preview)
    assert client.post(path + "/apply", json=dict(expected_head=head,
                       preview_id=competing["preview_id"], confirmed=True)).status_code == 409
    for url in ("/fragment-choices", "/preview"):
        assert client.post(path + url, json=data if url.startswith("/fragment") else body).status_code == 409
    assert client.get(root).json()["project"]["head_id"] == saved
    with client.app.state.store.connection() as db:
        history = history_for(db, saved)
        rules = decode(db.execute("SELECT data FROM revisions WHERE id=?", (saved,)).fetchone()[0])
    assert "batch_source" not in history["012"]
    assert sum(r.get("batch_source") == "按完整片段选择" for r in history.values()) == 11
    groups = rules["groups"]
    observed = {k: parts for g in groups for k, parts in g["assignments"].items()}
    assert len(observed) == 12
    for key, parts in observed.items():
        r1 = next(t[3:] for t in parts if t.startswith("R1="))
        assert Chem.MolFromSmiles(r1).GetNumHeavyAtoms() == (1 if key == "012" else 2)
    reopened = client.get(root + "/revisions/" + saved + "/drawing-fragments?site=R1").json()
    assert reopened["assigned"] == 12
    assert all(f["groups"][0]["fragments"][0]["id"] == original["id"] for f in reopened["formulas"])


def test_private_draft_rechecks_membership_manual_exceptions_and_redo(lab):
    client, root, path, draw = start(lab)
    base, trial, menu = draw(None)
    fragment, = menu["fragments"]
    recipe = pick(fragment, 2, ["001", "003"])
    single = choose(trial, fragment, 1, ["002"])["selections"][0]
    draft = dict(base, individual=[["002", single["option"]]], fragment_picks=[recipe])
    token = post(client, path + "/draft", json=draft)["token"]
    assert client.get(path + "/draft").json()["draft"]["fragment_picks"] == [recipe]
    assert client.post(path + "/draft", json=draft).status_code == 409
    undo = dict(draft, previous_token=token, fragment_picks=[], fragment_redo=[recipe])
    token = post(client, path + "/draft", json=undo)["token"]
    saved = client.get(path + "/draft").json()["draft"]
    assert saved["fragment_redo"] == [recipe] and saved["individual"] == draft["individual"]
    bad = deepcopy(undo)
    bad["previous_token"] = token
    bad["fragment_redo"][0]["ids"].append("002")
    assert client.post(path + "/draft", json=bad).status_code == 409
    assert client.get(path + "/draft").json()["token"] == token
    assert client.get(root).json()["project"]["head_id"] is None


def test_book_scope_legacy_jobs_and_commit_evidence_change(lab):
    client, root, path, draw = start(lab)
    base, trial, book = draw(None)
    other = "/api/projects/" + post(client, "/api/projects", json={"name": "Elsewhere"})["id"]
    assert client.post(path.replace(root, other) + "/fragment-choices", json=base).status_code in (404, 409)
    with client.app.state.store.connection(write=True) as db:
        old = decode(db.execute("SELECT result FROM jobs WHERE id=?", (base["job_id"],)).fetchone()[0])
        del old["_fragment_index"]
        raw = encode(old)
        db.execute("UPDATE jobs SET result=? WHERE id=?", (raw, base["job_id"]))
    assert post(client, path + "/fragment-choices", json=base) == book
    body = dict(base, **choose(trial, book["fragments"][0], 2))
    preview = post(client, path + "/preview", json=body)
    with client.app.state.store.connection(write=True) as db:
        assert db.execute("SELECT result FROM jobs WHERE id=?", (base["job_id"],)).fetchone()[0] == raw
        old["families"][0]["options"].reverse()
        db.execute("UPDATE jobs SET result=? WHERE id=?", (encode(old), base["job_id"]))
    assert client.post(path + "/apply", json=dict(expected_head=None, preview_id=preview["preview_id"],
                       confirmed=True)).status_code == 409
    assert not client.get(root).json()["project"]["head_id"]


def test_position_pick_preserves_provenance_without_teaching(lab):
    client, root, path, draw = start(lab)
    body, trial, menu = draw(None)
    rule, = trial["position_choices"]
    batch = choose(trial, menu["fragments"][0], 2)
    selected = {key: entry["option"] for entry in batch["selections"] for key in entry["ids"]}
    assert selected == rule["options_by_id"]
    ids = sorted(selected)[:-1]
    marker = dict(strategy=rule["id"], ids=ids)
    # A deliberate choice can match the position exactly and still be the only lesson.
    request = dict(body, selections=batch["selections"], position_pick=marker)
    other = choose(trial, menu["fragments"][0], 1)
    for changed in [dict(position_pick=dict(marker, strategy="obsolete")),
                    dict(position_pick=dict(marker, ids=ids+ids[:1])),
                    dict(position_pick=dict(marker, ids=["missing"])),
                    dict(selections=other["selections"]),
                    dict(learned_ids=ids[:1]), dict(fragment_picks=batch["fragment_picks"])]:
        reply = client.post(path+"/preview", json={**request, **changed})
        assert reply.status_code == 409
    partial = choose(trial, menu["fragments"][0], 2, ids)
    lesson = dict(body, selections=partial["selections"], position_pick=marker, example_ids=ids[:1])
    assert client.post(path+"/learn", json=lesson).status_code == 409
    preview = post(client, path+"/preview", json=request)
    assert preview["strict"]["drawing_summary"]["batch_sources"] == dict.fromkeys(ids, "按位置批选")
    rev = commit(client, path, None, preview)
    base = root + "/revisions/" + rev + "/workspace/variables"
    data = client.get(base).json()
    item, = data["fragment_sets"]
    plan, = item["plans"]
    assert {s["id"]: s["origin"] for s in plan["sources"]} == {
        **dict.fromkeys(ids, "按位置批选"), "012": "人工选择"}
    from io import BytesIO
    from docx import Document
    doc = client.post(base+"/word", json=dict(digest=data["digest"],
                      variables=[v["key"] for v in data["variables"]], editable=True))
    assert doc.is_success
    notes = [p.text for p in Document(BytesIO(doc.content)).paragraphs if "按位置批选" in p.text]
    assert notes == ["人工选择 012　按位置批选 " + "、".join(ids)]
    _, again, _ = draw(rev)
    assert sorted(again["previous_batch_ids"]) == ids
    assert "012" in again["undoable_ids"]


def _prior_choices(trial):
    return [
        dict(family=f["key"], option=o["key"], ids=o["suggested_ids"])
        for f in trial["families"]
        for o in f["options"]
        if o["suggested_ids"]
    ]


@pytest.mark.parametrize("legacy", [True, False])
def test_explicit_legacy_example_replays_only_an_exact_teaching_choice(lab, legacy):
    client, root, path, draw = start(lab)
    base, trial, book = draw(None)
    picks = choose(trial, book["fragments"][0], 2, ["012"])["selections"]
    request = dict(base, selections=picks)
    if not legacy:
        request["manual_ids"] = ["012"]
    saved = commit(client, path, None, post(client, path + "/preview", json=request))
    base, trial, _ = draw(saved)
    request = dict(base, selections=_prior_choices(trial), example_ids=["012"])
    reply = client.post(path + "/learn", json=request)
    if legacy:
        assert reply.status_code == 200, reply.text
        assert reply.json()["examples"] == ["012"] and sorted(reply.json()["ids"]) == [f"{i:03}" for i in range(1,12)]
    else:
        assert reply.status_code == 409
    family = next(f for f in trial["families"] if "012" in f["ids"])
    other = next(o for o in family["options"] if "012" not in o["suggested_ids"])
    changed = [dict(family=family["key"], option=other["key"], ids=["012"])]
    assert changed != request["selections"]
    assert client.post(path + "/learn", json=dict(request, selections=changed)).status_code == 409
    explicit = post(client, path + "/learn", json=dict(request, manual_ids=["012"]))
    assert explicit["examples"] == ["012"] and len(explicit["ids"]) == 11
    assert client.get(root).json()["project"]["head_id"] == saved


@pytest.mark.parametrize("origin", ["按位置批选", "按完整片段选择", "按拆分规则批量填入"])
def test_reselection_credits_the_click_separately_from_the_allocation(lab, origin):
    client, root, path, draw = start(lab)
    first, trial, book = draw(None)
    chosen = ["001", "012"]
    picks = choose(trial, book["fragments"][0], 2, chosen)
    if origin != "按完整片段选择":
        del picks["fragment_picks"]
        if origin == "按位置批选":
            picks["position_pick"] = dict(strategy=trial["position_choices"][0]["id"], ids=chosen)
        else:
            picks["learned_ids"] = chosen
    old = commit(client, path, None, post(client, path + "/preview", json=dict(first, **picks)))
    base, trial, _ = draw(old)
    request = dict(base, selections=_prior_choices(trial))
    assert sorted(trial["previous_batch_ids"]) == chosen
    assert client.post(path + "/learn", json=dict(request, example_ids=["012"])).status_code == 409
    current = dict(request, manual_ids=["012"])
    for ids in (["001"], ["012", "012"], ["002"]):
        assert client.post(path + "/learn", json=dict(current, example_ids=ids)).status_code == 409
    for bad in (dict(manual_ids=["012", "012"]), dict(manual_ids=["002"]),
                dict(learned_ids=["012"]), dict(undo_ids=["012"]), dict(excluded_ids=["012"])):
        assert client.post(path + "/preview", json={**current, **bad}).status_code == 409
    assert client.get(root).json()["project"]["head_id"] == old
    report = post(client, path + "/learn", json=dict(current, example_ids=["012"]))
    assert report["examples"] == ["012"]
    assert set(report["ids"]) == {f"{n:03}" for n in range(2, 12)}
    plan = post(client, path + "/preview", json=current)
    assert plan["strict"]["drawing_summary"]["manual_ids"] == ["012"]
    new = commit(client, path, old, plan)
    assert client.post(path + "/preview", json=current).status_code == 409
    assert client.post(path + "/learn", json=dict(current, example_ids=["012"])).status_code == 409
    expected = dict(revision=new, same_value=True, assignment_revision=old)
    with client.app.state.store.connection() as db:
        original, history = history_for(db, old), history_for(db, new)
    assert history["012"]["manual_confirmation"] == expected
    assert "manual_confirmation" not in original["012"] and "manual_confirmation" not in history["001"]
    for key in chosen:
        assert history[key]["source"] == old
        assert history[key]["batch_source"] == origin
    base, trial, _ = draw(new)
    assert sorted(trial["previous_batch_ids"]) == chosen
    unchanged = dict(base, selections=_prior_choices(trial))
    assert client.post(path + "/learn", json=dict(unchanged, example_ids=["012"])).status_code == 409
    plan = post(client, path + "/preview", json=unchanged)
    assert not plan["strict"]["drawing_summary"].get("manual_ids")
    reopened = commit(client, path, new, plan)
    data = client.get(root + "/revisions/" + reopened + "/workspace/variables").json()
    rows = {s["id"]: s for f in data["fragment_sets"] for pl in f["plans"] for s in pl["sources"]}
    assert rows["012"]["manual_confirmation"] == expected
    assert "manual_confirmation" not in rows["001"]


def test_scratch_manual_ids_are_validated_before_replacing_a_private_draft(lab):
    client, root, path, draw = start(lab)
    base, trial, book = draw(None)
    selected = choose(trial, book["fragments"][0], 2, ["012"])["selections"][0]
    draft = dict(base, individual=[["012", selected["option"]], ["011", ""]], manual_ids=["012"])
    token = post(client, path + "/draft", json=draft)["token"]
    for bad in (dict(manual_ids=["012", "012"]), dict(manual_ids=["011"]), dict(manual_ids=["001"]),
                dict(learned_ids=["012"]), dict(excluded_ids=["012"])):
        response = client.post(path + "/draft", json={**draft, **bad, "previous_token": token})
        assert response.status_code == 409
    saved = client.get(path + "/draft").json()
    assert saved["token"] == token and saved["draft"]["manual_ids"] == ["012"]
    assert client.get(root).json()["project"]["head_id"] is None


def test_only_scratch_can_keep_a_suspended_click_and_it_must_still_be_withheld(lab):
    client, root, path, draw = start(lab)
    base, trial, book = draw(None)
    selected = choose(trial, book["fragments"][0], 2, ["012"])["selections"][0]
    draft = dict(base, individual=[["012", selected["option"]], ["011", ""]], excluded_ids=["012"],
                 suspended_manual_ids=["012"])
    token = post(client, path + "/draft", json=draft)["token"]
    for bad in (dict(suspended_manual_ids=["012", "012"]), dict(suspended_manual_ids=["011"]),
                dict(suspended_manual_ids=["001"]), dict(manual_ids=["012"]), dict(excluded_ids=[]),
                dict(learned_ids=["012"])):
        response = client.post(path + "/draft", json={**draft, **bad, "previous_token": token})
        assert response.status_code == 409
    saved = client.get(path + "/draft").json()
    assert saved["token"] == token and saved["draft"]["suspended_manual_ids"] == ["012"]
    assert "manual_ids" not in saved["draft"]
    for suffix in ("/preview", "/learn", "/compare"):
        body = dict(base, selections=[selected], suspended_manual_ids=["012"])
        assert client.post(path + suffix, json=body).status_code == 422
    assert client.get(root).json()["project"]["head_id"] is None


def test_unattributed_restored_choice_needs_confirmation_before_it_can_be_saved(lab):
    client, root, path, draw = start(lab)
    body, trial, menu = draw(None)
    selections = choose(trial, menu["fragments"][0], 1, ["012"])["selections"]
    restored = dict(body, selections=selections, manual_ids=[])
    denied = client.post(path + "/preview", json=restored)
    assert denied.status_code == 409 and "012" in denied.text
    assert client.get(root).json()["project"]["head_id"] is None
    explicit = post(client, path + "/preview", json=dict(restored, manual_ids=["012"]))
    saved = commit(client, path, None, explicit)
    with client.app.state.store.connection() as db:
        history = history_for(db, saved)
    assert history["012"]["manual_confirmation"]["revision"] == saved
    again, trial, _ = draw(saved)
    prior = _prior_choices(trial)
    assert any("012" in p["ids"] for p in prior)
    post(client, path + "/preview", json=dict(again, selections=prior, manual_ids=[]))

"""Keep unrelated drawings, last-batch changes and withdrawals independently scoped."""
from copy import deepcopy

import pytest
from rdkit import Chem

from markush.substituents.review.recovery import _same_withdrawal
from markush.stage1_drawing import history_for
from tests.support import stage1_drawing as drawing
from tests.support.fragment_choices_api import choose, commit, start
from tests.support.workspace_review import apply
from tests.support.workspace_v2 import post
from tests.support import workspace_v2

lab = workspace_v2.lab


def test_other_drawing_does_not_inherit_previous_cut(lab):
    client, root, path, draw = start(lab)
    first, trial, book = draw(None)
    selection = choose(trial, book["fragments"][0], 1, ["001"])
    head = commit(client, path, None, post(client, path + "/preview", json=dict(first, **selection)))
    # Replacing an entire variable by a fixed chlorine leaves only 001 eligible.
    request, current = drawing.start(client, root, path, head, core="Fc1cc([*:1][*:2])ccc1Cl")
    assert not current["undoable_ids"] and not current["protected_ids"]
    item, = post(client, path + "/fragment-choices", json=request)["fragments"]
    row, = item["rows"]
    assert (row["id"], row["state"]) == ("001", "available")
    assert all(list(c["options_by_id"]) == ["001"] for c in item["cuts"])
    new = choose(current, item, 2)
    updated = commit(client, path, head, post(client, path + "/preview", json=dict(request, **new)))
    with client.app.state.store.connection() as db:
        assert history_for(db, head)["001"]["drawing"] != history_for(db, updated)["001"]["drawing"]


def test_explicit_batch_reselection_never_takes_an_individual_exception(lab):
    client, root, path, draw = start(lab)
    first, trial, book = draw(None)
    item, = book["fragments"]
    ids = [f"{i:03}" for i in range(1, 12)]
    old = choose(trial, item, 1, ids)
    old["selections"] += choose(trial, item, 1, ["012"])["selections"]
    head = commit(client, path, None, post(client, path + "/preview", json=dict(first, **old, manual_ids=["012"])))
    request, current, menu = draw(head)
    item, = menu["fragments"]
    assert all(r["state"] == "previous" for r in item["rows"])
    assert [r["id"] for r in item["rows"] if r.get("reselectable")] == ids
    new = choose(current, item, 2)
    pick, = new["fragment_picks"]
    assert pick["ids"] == ids
    assert client.post(path + "/preview", json=dict(request, **new)).status_code == 409
    pick["replace_previous"] = True
    bad = deepcopy(new)
    bad["fragment_picks"][0]["replace_previous"] = "true"
    assert client.post(path + "/preview", json=dict(request, **bad)).status_code == 422
    bad = deepcopy(new)
    bad["fragment_picks"][0]["ids"].append("012")
    assert client.post(path + "/preview", json=dict(request, **bad)).status_code == 409
    assert client.post(path + "/preview", json=dict(request, **new, undo_ids=["001"])).status_code == 409
    post(client, path + "/draft", json=dict(request, fragment_picks=[pick]))
    assert client.get(path + "/draft").json()["draft"]["fragment_picks"] == [pick]
    preview = post(client, path + "/preview", json=dict(request, **new))
    assert preview["strict"]["drawing_summary"]["fragment_picks"] == [pick]
    updated = commit(client, path, head, preview)
    with client.app.state.store.connection() as db:
        teaching = history_for(db, updated)
    assert teaching["012"].get("manual_confirmation") and not teaching["012"].get("batch_source")
    assert set(teaching) == set(ids) | {"012"}
    for key, details in teaching.items():
        r1, = [t[3:] for t in details["chosen"] if t.startswith("R1=")]
        assert Chem.MolFromSmiles(r1).GetNumHeavyAtoms() == (1 if key == "012" else 2)


def test_batch_reselection_never_unprotects_locked_rows(lab):
    client, _, path, draw = start(lab)
    first, trial, book = draw(None)
    original = choose(trial, book["fragments"][0], 1, ["001"])
    head = commit(client, path, None, post(client, path + "/preview", json=dict(first, **original, lock=True)))
    request, current, menu = draw(head)
    assert "001" in current["protected_ids"]
    item, = menu["fragments"]
    assert not any(r.get("reselectable") for r in item["rows"])
    assert all("001" not in c["options_by_id"] for c in item["cuts"])
    forged = choose(current, item, 2)
    pick, = forged["fragment_picks"]
    pick["replace_previous"] = True
    pick["ids"].append("001")
    assert client.post(path + "/preview", json=dict(request, **forged)).status_code == 409


def test_other_locks_preserve_original_withdrawal_and_replay_exact_cut(lab):
    client, root, _ = lab
    _, _, _, path = drawing.setup((client, root))
    body, trial = drawing.start(client, root, path)
    first = drawing.save(client, path, dict(body, selections=[drawing.pick(trial, ["A", "B", "C"])]))
    body, _ = drawing.start(client, root, path, first)
    undone = drawing.save(client, path, dict(body, undo_ids=["B"]))

    def view(revision):
        return client.get(root + "/revisions/" + revision + "/workspace/variables").json()

    before = view(undone)
    event, = before["exceptions"]
    head = undone
    for row in (before["rows"][0], before["rows"][2]):
        head = post(client, root + "/revisions/" + head + "/assignment-decisions",
                    json=dict(action="lock", lines=[row["line"]]))["revision_id"]
        current, = view(head)["exceptions"]
        assert current["same"]
        for field in ("token", "source", "revision", "time", "previous", "retained", "origin"):
            assert current[field] == event[field]
    base = root + "/revisions/" + head
    preview = post(client, base + "/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert preview["changes"][0]["result"] == "restored"
    after = view(apply(client, base, preview))
    assert not after["exceptions"]
    assert [row["locked"] for row in after["rows"]] == [True, False, True]
    assert {v["term"] for col in after["variables"] for v in col["values"] if "B" in v["ids"]} == {
        "R17=C([*:1])[*:17]", "R26=[*:1]-[*:2]", "R32=N[*:2]"
    }


def test_name_round_trip_does_not_recreate_proof_for_a_withdrawn_example(lab):
    client, root, _ = lab
    _, _, _, path = drawing.setup((client, root))
    body, trial = drawing.start(client, root, path)
    first = drawing.save(client, path, dict(body, selections=[drawing.pick(trial, ["A", "B", "C"])]))
    body, _ = drawing.start(client, root, path, first)
    head = drawing.save(client, path, dict(body, undo_ids=["B"]))
    base = root + "/revisions/" + head
    url = "/workspace/variables"
    before = client.get(base + url).json()
    original = name = before["diagrams"][0]["name"]
    for target in ("临时名称", original):
        rename = post(client, base + url + "/rename-formula", json=dict(group=name, name=target))
        base = root + "/revisions/" + apply(client, base, rename)
        name = target
    new_head = post(client, base + "/assignment-decisions",
                    json=dict(action="lock", lines=[before["rows"][0]["line"]]))["revision_id"]
    base = root + "/revisions/" + new_head
    event, = client.get(base + url).json()["exceptions"]
    assert not event["same"]
    preview = post(client, base + "/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert preview["changes"][0]["result"] == "pending"


@pytest.mark.parametrize("field", ["scope", "claims", "write_combination_limits"])
def test_scope_round_trip_cannot_revive_a_withdrawn_example(lab, field):
    client, root, _ = lab
    _, _, _, path = drawing.setup((client, root))
    body, trial = drawing.start(client, root, path)
    first = drawing.save(client, path, dict(body, selections=[drawing.pick(trial, ["A", "B", "C"])]))
    body, _ = drawing.start(client, root, path, first)
    head = drawing.save(client, path, dict(body, undo_ids=["B"]))
    revisions = root + "/revisions"
    original = client.get(revisions + "/" + head).json()["revision"]["data"]
    changed = {"scope": "open", "claims": [dict(original["claims"][0], id="C2")],
               "write_combination_limits": True}
    for value in (changed[field], original[field]):
        proposal = dict(original, parent_id=head, **{field: value})
        saved = client.post(revisions, json=proposal)
        if saved.is_success:
            workspace_v2.wait(client, root + "/jobs/" + saved.json()["job_id"])
            head = saved.json()["revision_id"]
        else:
            confirmation = saved.json()["detail"]
            assert confirmation["code"] == "stage1_confirmation_required"
            head = apply(client, revisions + "/" + head, confirmation)
        base = revisions + "/" + head
        event, = client.get(base + "/workspace/variables").json()["exceptions"]
        assert not event["same"]
    preview = post(client, base + "/workspace/assignments/recover", json=dict(tokens=[event["token"]]))
    assert preview["changes"][0]["result"] == "pending"


def test_missing_context_or_different_input_breaks_the_withdrawal_proof():
    rules = dict(batch_id="first", claims=[{"id": "C1"}], scope="finite",
                 write_combination_limits=False, groups=[dict(name="main", assignments={})])
    event = dict(id="B", disposition="undo", revision="r2", source="r1", group="main",
                 edited_group="main", previous=[dict(name="main")], retained=[])
    assert _same_withdrawal(event, "r2", rules, rules, {"main"})
    for field in ("batch_id", "claims", "scope", "write_combination_limits"):
        incomplete = {key: value for key, value in rules.items() if key != field}
        assert not _same_withdrawal(event, "r2", incomplete, incomplete, {"main"})
    assert not _same_withdrawal(event, "r2", rules, dict(rules, batch_id="second"), {"main"})

"""Stage 1 preview admission and consent using only temporary stores."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from markush.stage1_changes import Stage1Conflict
from markush.stage1_commit import Source, Stage1Commits
from markush.storage import Store
from markush.workspace import initialize as initialize_workspace
from tests.support.stage_01 import project_client
from tests.support.stage1_change_guard import approve, base
from tests.support.workflow import PASSWORD, good, login


@pytest.fixture
def service(tmp_path):
    store = Store(tmp_path / "preview-test")
    store.initialize()
    initialize_workspace(store)
    return Stage1Commits(store, None, lambda *_: None, None, None, None, None, lambda: 0)


def identity(project="P", actor="A", revision="r", endpoint="changes", job=None):
    return Stage1Commits.owner(project, revision, {"id": actor}, endpoint, job)


def issue(service, owner):
    plan = {"rules": {"stage": 1, "groups": [], "batch_id": "b"}, "outcome": {},
            "summary": {"requires_confirmation": True}}
    return service.put(owner, Source("p", None, "r", "c"), "edit", {"strict": plan})["preview_id"]


def refused(service, owner, token, user=None):
    with pytest.raises(Stage1Conflict) as exc:
        service.commit(owner, {"id": user or owner[2]}, token, "strict", False)
    return exc.value.detail


def test_hottest_editor_only_recycles_own_oldest_preview(service):
    peers = [identity("P", "B"), identity("Q", "A")]
    pending = [(other, issue(service, other)) for other in peers]
    actor = identity()
    tokens = [issue(service, identity(revision=str(i), endpoint="core")) for i in range(40)]
    invalid = refused(service, actor, "unknown")
    for owner, token in pending:
        assert refused(service, owner, token) != invalid
    for i, token in enumerate(tokens):
        reason = refused(service, identity(revision=str(i), endpoint="core"), token)
        assert (reason == invalid) == (i < 32)


@pytest.mark.parametrize("partition", ["project", "actor", "global"])
def test_admission_never_evicts_other_partitions(service, partition):
    def owner(i):
        return identity("P" if partition == "project" else f"P{i}",
                        "A" if partition == "actor" else f"A{i}")

    cap = 32 if partition == "global" else 16
    tokens = [issue(service, owner(i)) for i in range(cap)]
    with pytest.raises(Stage1Conflict) as rejected:
        issue(service, owner(cap))
    assert "P0" not in rejected.value.detail and "A0" not in rejected.value.detail
    invalid = refused(service, owner(0), "unknown")
    replacement = issue(service, owner(0))
    assert refused(service, owner(0), tokens[0]) == invalid
    assert refused(service, owner(0), replacement) != invalid
    for i, token in enumerate(tokens[1:], start=1):
        assert refused(service, owner(i), token) != invalid
    service.clock = lambda: 900
    assert issue(service, owner(cap))


def test_lookup_does_not_refresh_or_reveal_another_preview(service):
    owner = identity()
    token = issue(service, owner)
    invalid = refused(service, owner, "unknown")
    service.clock = lambda: 899.99
    for other in (identity("Q"), identity(actor="B"), identity(revision="new"),
                  identity(endpoint="core"), identity(job="next")):
        assert refused(service, other, token) == invalid
    assert refused(service, owner, token, user="B") == invalid
    assert refused(service, owner, token) != invalid
    service.clock = lambda: 900
    assert refused(service, owner, token) == invalid


def test_inflight_preview_recycled_before_transaction_cannot_commit(service):
    owner = identity()
    token = issue(service, owner)
    invalid = refused(service, owner, "unknown")
    # Simulate new previews arriving between plan hashing and the transaction check.
    access = service.access
    issued = []

    def recycle(db, project, user):
        # Only interrupt the commit. Each new preview now checks membership too.
        assert db.in_transaction
        service.access = access
        for _ in range(8):
            issued.append(issue(service, owner))
        return access(db, project, user)

    service.access = recycle
    assert refused(service, owner, token) == invalid
    assert len(set(issued)) == 8 and token not in service.previews


def test_many_simultaneous_partitions_admit_only_32_and_preserve_every_ticket(service):
    def attempt(i):
        owner = identity(str(i), str(i))
        try:
            return owner, issue(service, owner)
        except Stage1Conflict:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        issued = [pair for pair in pool.map(attempt, range(48)) if pair]
    assert len(issued) == 32
    invalid = refused(service, identity(), "unknown")
    assert all(refused(service, owner, token) != invalid for owner, token in issued)


def test_two_editors_cannot_take_over_or_expire_each_others_confirmation(base):
    client, root, path, _ = base
    client.app.state.store.add_user("editor", PASSWORD)
    good(client.put(root + "/members", json={"username": "editor", "role": "editor"}))
    preview = path + "/core/preview"
    apply = path + "/core/apply"
    raw = {"group": "G", "replacement": "CCOc1ccccc1"}
    action = approve(good(client.post(preview, json=raw)))
    discard = root + "/previews/discard"
    ticket = {"preview_id": action["preview_id"]}
    login(client, "editor")
    assert good(client.post(discard, json=ticket)) == {"ok": True}
    assert client.post(apply, json=action).status_code == 409
    for _ in range(33):
        good(client.post(preview, json=raw))
    login(client, "reviewer")
    saved = good(client.post(apply, json=action))
    assert good(client.post(discard, json=ticket)) == {"ok": True}
    assert good(client.post(apply, json=action)) == saved
    login(client, "editor")
    assert client.post(apply, json=action).status_code == 409


def test_discard_only_releases_the_named_unsaved_preview(base):
    client, root, path, _ = base
    raw = {"group": "G", "replacement": "CCOc1ccccc1"}
    first, second = [approve(good(client.post(path + "/core/preview", json=raw))) for _ in range(2)]
    for _ in range(2):
        assert good(client.post(root + "/previews/discard", json={"preview_id": first["preview_id"]})) == {"ok": True}
    assert client.post(path + "/core/apply", json=first).status_code == 409
    assert good(client.post(path + "/core/apply", json=second))["revision_id"]


def test_abandoning_many_projects_preserves_other_open_windows(service):
    active = identity("active")
    original = issue(service, active)
    for i in range(50):
        owner = identity(f"P{i}")
        token = issue(service, owner)
        service.discard("active", "A", token)
        assert service._lookup(owner, token)
        service.discard(owner[0], "A", token)
        assert not service._lookup(owner, token)
    assert service._lookup(active, original)


@pytest.mark.parametrize("change", ["head_id", "batch_id", "deleted_at"])
def test_only_obsolete_previews_release_space_when_one_user_switches_projects(service, change):
    with service.store.connection(write=True) as db:
        db.executemany("INSERT INTO projects(id,name,description,created,head_id,batch_id) VALUES(?,?,?,0,'r','b')",
                       [(f"P{i}","demo","") for i in range(17)])

    def preview(i):
        plan = {"rules":{"stage":1, "groups":[], "batch_id":"b"}, "outcome":{},
                "summary":{"requires_confirmation":True}}
        return service.put(identity(f"P{i}"), Source("p", None, "r", "c"), "edit", {"strict":plan})["preview_id"]

    tokens = [preview(i) for i in range(16)]
    with pytest.raises(Stage1Conflict):
        preview(16)
    with service.store.connection(write=True) as db:
        db.execute(f"UPDATE projects SET {change}=? WHERE id='P7'", (1 if change=="deleted_at" else "new",))
    latest = preview(16)
    invalid = refused(service, identity("P7"), "unknown")
    assert refused(service, identity("P16"), latest) != invalid
    for i, token in enumerate(tokens):
        assert (refused(service, identity(f"P{i}"), token) == invalid) == (i==7)

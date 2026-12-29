from contextlib import contextmanager
from contextvars import ContextVar

import pytest

from markush.api.formulas import drawing
from markush.chemistry import rebuild
from markush.substituents.drawing.catalog import catalog
from tests.substituents.test_provided_match_review import batch, diagnostic
from tests.support import workspace_v2
from tests.support.fragment_choices_api import start

lab = workspace_v2.lab


@pytest.mark.parametrize(
    "core,term,target",
    [
        ("C1=C[*:1]1", "R1=[*:2]C=CC=C[*:3]", "c1ccccc1"),
        ("FC1=CC=C[*:1]1", "R1=[*:2]CC[*:3]", "FC1=CC=CCC1"),
    ],
)
def test_closing_ring_changes_aromaticity_without_missing_fixed_atoms(core, term, target):
    data = batch(core, [target])
    assert rebuild(data["formula"]["core"], [term]) == data["records"][0]["key"]
    result = catalog(data)
    assert not any(p.get("diagnosis", {}).get("kind") == "fixed_part" for p in result["pending"])
    detail = diagnostic(result)["diagnosis"]
    assert detail["kind"] == "bond_review" and detail["core_atoms"]
    assert not detail.get("source_atoms") and not result["auto_ids"]


def test_unchanged_fixed_triple_bond_must_still_be_present():
    trial = catalog(batch("N#CCC1[*:3]CC1", ["NCCC1CCC1"]))
    assert diagnostic(trial)["diagnosis"]["kind"] == "fixed_part"


@pytest.mark.parametrize("endpoint", ["guide", "compare"])
def test_guard_reuses_read_transaction_for_source_and_session(lab, monkeypatch, endpoint):
    client, _, path, draw = start(lab)
    body, trial, _ = draw(None)
    store = client.app.state.store
    original, connect = drawing.stable_read, store.connection
    active = ContextVar("guard_read", default=False)
    seen = []

    def checked(store, read):
        def guarded(db):
            token = active.set(True)
            try:
                assert db.in_transaction
                seen.append(True)
                return read(db)
            finally:
                active.reset(token)

        return original(store, guarded)

    @contextmanager
    def watched(*args, **kwargs):
        # A pending writer can block a second reader until the first one exits.
        assert not active.get(), "nested connection inside the drawing guard"
        with connect(*args, **kwargs) as db:
            yield db

    monkeypatch.setattr(drawing, "stable_read", checked)
    monkeypatch.setattr(store, "connection", watched)
    if endpoint == "compare":
        # Exercise the post-comparison check without dispatching any model or data.
        monkeypatch.setattr(drawing, "compare_tools", lambda *args, **kwargs: {"trials": [], "timing": {}})
        body = dict(body, family=trial["families"][0]["key"], use_model=True)
    reply = client.post(path + "/" + endpoint, json=body)
    assert reply.status_code == 200, reply.text
    assert seen

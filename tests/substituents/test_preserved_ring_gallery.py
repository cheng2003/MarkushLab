"""A stored choice must show its own ring even if it did not participate in the new trial."""

import pytest
from markush.substituents.drawing.scratch import job_payload
from markush.substituents.drawing.catalog import catalog, drawing_key
from markush.substituents.fragments.choices import build_book
from markush.revisions.mutations import combo_key
from tests.support.fragment_networks import dataset
from tests.support.review_examples import series

CORE = "ClCCN([*:6])C[*:7]"


def redraw(data, lock=None, history=False, pinned=False):
    group = data["formula"]
    original = catalog(data)["auto"]
    previous = dict(groups=[dict(group, name="G", assignments=original)])
    lesson = dict(drawing=drawing_key(group), chosen=list(combo_key(original["001"])))
    context = dict(history={"001": lesson} if history else {}, protected=[lock] if lock else [])
    pins = [dict(core=group["core"], atoms=[0, 1])] if pinned else None
    payload = job_payload(group, "old", False, "test", data["records"], context, previous=previous, pins=pins)
    trial = catalog(payload)
    book = build_book(payload, trial)
    records = {r["id"]: r for g in book["gallery"] for r in g["rows"]}
    assert not book["fragments"]
    return trial, records


@pytest.mark.parametrize("lock", ["001", "002"])
def test_locked_ring_does_not_borrow_the_other_stereoisomer(lock):
    core, values = series("adjacent")
    trial, rows = redraw(dataset(core, values[-2:]), lock=lock)
    assert trial["protected_ids"] == [lock] and lock not in trial["auto"]
    assert rows[lock]["state"] == "protected"
    assert rows["001"]["ring"]["configurations"] == ["R6 (R)", "R7 (R)"]
    assert rows["002"]["ring"]["configurations"] == ["R6 (S)", "R7 (R)"]


@pytest.mark.parametrize("extra", [[], ["ClCCN1CCOCC1"]])
@pytest.mark.parametrize(
    "setting,state", [("lock", "protected"), ("history", "previous"), ("pinned", "review")]
)
def test_preserved_ring_is_closed_without_applying_the_choice(extra, setting, state):
    data = dataset(CORE, ["ClCCN1CCCC1", *extra])
    trial, rows = redraw(data, **{setting: "001" if setting == "lock" else True})
    assert "001" not in trial["auto"] and rows["001"]["state"] == state
    if setting == "history":
        assert "001" in trial["undoable_ids"]
    assert len(rows["001"]["equivalent_maps"]) == 2
    assert rows["001"]["ring"]["kind"] == "adjacent"


def test_unavailable_locked_ring_never_falls_back_to_another_row(monkeypatch):
    from markush.substituents.review import joint_values

    core, values = series("adjacent")
    actual = joint_values.trial_rings

    def fail_only_locked(group, auto, families, records, **kwargs):
        if set(auto) == {"001"}:
            raise ValueError("cannot verify locked ring")
        return actual(group, auto, families, records, **kwargs)

    monkeypatch.setattr(joint_values, "trial_rings", fail_only_locked)
    trial, rows = redraw(dataset(core, values[-2:]), lock="001")
    assert trial["protected_ids"] == ["001"] and "001" not in trial["auto"]
    assert rows["001"]["ring_pending"] and "ring" not in rows["001"]
    assert rows["002"]["ring"]["configurations"] == ["R6 (S)", "R7 (R)"]

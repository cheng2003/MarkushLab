"""A soft deadline must not hide the best supported alternative cut."""
from copy import deepcopy

import pytest

from markush import workspace_design as design
from markush.chemistry import import_csv
from markush.storage import encode
from markush.workspace_runs import ALGORITHM, identities, identify, previous_run


BROAD = "[*:1]c1ccc([*:2])cc1"
PRIMARY = "Fc1ccc([*:1])cc1"
NARROW = "Clc1ccc([*:1])cc1"


@pytest.fixture
def batch(monkeypatch):
    rows = import_csv(b"ID,SMILES\na,Fc1ccc(Cl)cc1\nb,Brc1ccc(I)cc1\nc,Fc1ccc(Br)cc1\n"
                      b"d,Clc1ccccc1Br\ne,CC\nf,Clc1ccc(I)cc1\ng,bad\n", retain_unspecified=True)
    def group(core, ids):
        return dict(core=core, name=core, assignments={i: [] for i in ids})

    candidates = [
        dict(groups=[group(PRIMARY, "ac")], alternatives=[dict(groups=[group("Fc1cc([*:2])c([*:1])cc1", "ac")])]),
        dict(groups=[group("Ic1ccc([*:1])cc1", "bf")],
             alternatives=[dict(groups=[group(BROAD, "bf")])]),
        dict(groups=[group(rows[3]["key"], "d"), group("CC", "e")]),
    ]
    clock = [0]

    def expire(*args, **kwargs):
        clock[0] += 300
        return dict(status="search_limited", search=dict(seconds=kwargs["time_limit"], limited=True))

    monkeypatch.setattr(design, "monotonic", lambda: clock[0])
    monkeypatch.setattr(design, "propose_total_formula", expire)
    monkeypatch.setattr(design, "experiment", lambda *a, **k: dict(limited=False, proposals=[]))
    checked = []
    actual = design.evaluate

    def record(formula, records):
        checked.append(formula["core"])
        return actual(formula, records)

    monkeypatch.setattr(design, "evaluate", record)
    return rows, candidates, checked


def compare(batch, **kwargs):
    return design.compare_designs(*batch[:2], lambda *_: None, **kwargs)


@pytest.mark.parametrize("extended", [False, True])
@pytest.mark.parametrize("resume", [False, True])
def test_partial_batch_checks_one_broad_cut_after_expiry(batch, resume, extended):
    _, candidates, checked = batch
    prior = compare(batch) if resume else None
    if prior:
        assert checked == [PRIMARY]
        prior["search"]["cumulative_ms"] = 999000
        assert prior["options"][0]["matched"] == ["a", "c"]
    original = deepcopy((prior, candidates))
    out = compare(batch, previous=prior, goal="single", extended=extended)
    assert original == (prior, candidates)
    assert checked == [PRIMARY, BROAD]
    assert out["search"]["reused_options"] == int(resume)
    assert out["limited"] and out["status"] == "partial"
    top, main = out["options"]
    assert main["matched"] == ["a", "c"]
    # The ortho row contains the same ring but fails the actual para cut.
    assert top["group"]["core"] == BROAD
    assert top["verified"] == top["ambiguous"] == ["a", "b", "c", "f"]
    assert not top["matched"] and top["review_count"] == 6
    assert [p["id"] for p in top["unresolved"]] == ["d", "e"]


def test_full_pool_is_not_a_reason_to_hide_a_broader_cut(batch, monkeypatch):
    _, candidates, checked = batch
    candidates[0]["alternatives"], candidates[1]["alternatives"] = (
        candidates[1]["alternatives"], candidates[0]["alternatives"])
    extras = [dict(groups=[dict(core=c)]) for c in (NARROW, "Ic1ccc([*:1])cc1")]
    monkeypatch.setattr(design, "propose_total_formula", lambda *a, **kw: dict(
        group=dict(core="Brc1ccc([*:1])cc1"), designs=extras))
    result = compare(batch, goal="single")
    assert len(checked) == 5 and checked[-1] == BROAD
    assert result["options"][0]["group"]["core"] == BROAD


@pytest.mark.parametrize("reason", ["search_limited", "calculation_failed", "ownership_pending", "renumbered"])
def test_incomplete_or_relabelled_results_are_rechecked(batch, reason):
    prior = compare(batch)
    old = prior["options"][0]
    if reason == "renumbered":
        old["group"]["core"] = PRIMARY.replace(":1", ":2")
        assert design.signature(old["group"]) == design.signature(dict(core=PRIMARY))
    else:
        old["unresolved"][0]["code"] = reason
    result = compare(batch, goal="single", previous=prior)
    assert result["search"]["reused_options"] == 0
    assert batch[2] == [PRIMARY, PRIMARY, BROAD]


def test_complete_coverage_and_series_mode_do_not_force_extra_work(batch):
    rows, candidates, checked = batch
    assert not compare(batch, goal="series")["options"] and not checked
    rows[:] = [r for r in rows if r["id"] in ("a", "c")]
    candidates[:] = candidates[:1]
    result = compare(batch, goal="single")
    assert result["status"] == "equivalent" and checked == [PRIMARY]


def test_previous_algorithm_stays_readable_without_becoming_a_cache_hit(batch):
    rows = batch[0]
    runs = identities("batch", rows)
    old_key, (_, spec) = next((k, v) for k, v in runs.items() if v[0] == "single" and v[1]["algorithm"] == 7)
    current_key, (_, current) = next((k, v) for k, v in runs.items() if v[0] == "single")
    assert current["algorithm"] == ALGORITHM > 7 and current_key != old_key
    payload = dict(records=rows, workspace_compare=True, design=spec)
    job = dict(target="batch", request_key=old_key, kind="scaffolds", payload=encode(payload))
    assert identify(job, "batch", rows, runs) == "single"
    assert previous_run(None, job, payload) is None

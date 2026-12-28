"""A series can share a useful drawing even when a global MCS cannot describe it."""

from itertools import product

from markush.formulas.designs import comparison
from tests.support.single_formula_review import samples


def varying_series():
    # The long ring varies at exactly one position. Neither that variation
    # nor the peripheral heterocycle requires discarding the entire series.
    return samples(
        *(
            end + ring.format(link="C(=O)N2CCCCCC" + x + "CCCCCC2")
            for end, ring, x in product(
                ("F", "Cl", "Br"),
                ("c1ccc({link})cc1", "c1cc({link})ccc1", "c1nccc({link})c1", "c1ncc({link})cc1"),
                "NO",
            )
        ),
        "CC1=CC=CC=C1",
        "N#CC(=O)O",
        "C1CCCCC1",
    )


def test_series_rescue_keeps_variable_ring_and_excludes_unrelated_rows(monkeypatch):
    # Freeze only the incumbent. Discovery, placement, ranking and inverse
    # checks of the challenger must use the normal production functions.
    batch = varying_series()
    assert not any(r["problems"] for r in batch)
    core = "O=C([*:1])N1CCCCCCOCCCCCC1"
    monkeypatch.setattr(comparison, "propose_total_formula", lambda *a, **k: {})
    monkeypatch.setattr(comparison, "experiment", lambda *a, **k: dict(limited=False, proposals=[]))
    _, assignments, _ = comparison.evaluate(dict(core=core), batch)
    assert len(assignments) == 12
    candidates = [dict(groups=[dict(name="series", core=core, assignments=assignments)])]
    result = comparison.compare_designs(batch, candidates, lambda *args: None, goal="single")
    top = result["options"][0]
    assert set(top["matched"]) == {r["id"] for r in batch[:-3]}
    assert top["fixed"] >= 12
    assert set(r["id"] for r in top["unresolved"]) == {r["id"] for r in batch[-3:]}
    assert result["status"] == "partial"


def test_challenge_tiny_overall_core_without_sacrificing_unique_assignments(monkeypatch):
    batch = samples(
        *(
            f"{hal}c1ccnc(C(=O)N2CCC({group})CC2)c1"
            for hal, group in product(
                ("F", "Cl", "Br", "I"), ("CCOC", "CCN", "CCC", "OCC", "C3CC3", "C3CCCCC3")
            )
        )
    )
    assert not any(r["problems"] for r in batch)
    incumbent = dict(core="O=C([*:1])N1CCC([*:2])CC1")
    _, assignments, _ = comparison.evaluate(incumbent, batch)
    assert len(assignments) == len(batch)
    monkeypatch.setattr(comparison, "experiment", lambda *a, **k: dict(limited=False, proposals=[]))
    monkeypatch.setattr(comparison, "propose_total_formula", lambda *a, **k: {})
    result = comparison.compare_designs(
        batch,
        [dict(groups=[dict(name="one", assignments=assignments, **incumbent)])],
        lambda *args: None,
        goal="single",
    )
    assert len(result["existing"]["matched"]) == len(batch)
    assert any(x["fixed"] >= 14 and len(x["matched"]) == len(batch) for x in result["options"])


def test_expired_sampling_keeps_a_finished_pilot_and_excludes_seen_cuts(monkeypatch):
    from markush.formulas.designs import series_search as search

    batch = varying_series()
    old = dict(core="Fc1ccc([*:1])cc1")
    new = dict(core="Clc1ccc([*:1])cc1")
    pool = {"old": (18, 9, 7, -1, old), "new": (17, 9, 7, -1, new)}
    monkeypatch.setattr(search, "_hypotheses", lambda *a: dict(pool))

    def delayed(pool, *args):
        assert "old" not in pool
        yield 10, 17, 7, -12, "new"
        raise TimeoutError

    monkeypatch.setattr(search, "_pilots", delayed)
    trace = {}
    result = search.challengers(
        batch,
        [comparison.molecule(r["key"]) for r in batch],
        [],
        comparison.signature,
        float("inf"),
        trace=trace,
        seen={"old"},
    )
    assert trace["limited"]
    assert result == [new]


def test_pending_search_cannot_overwrite_group_and_allows_retry(monkeypatch):
    batch = varying_series()
    group = dict(name="incumbent", core="O=C([*:1])N1CCCCCCOCCCCCC1")
    _, group["assignments"], _ = comparison.evaluate(group, batch)
    monkeypatch.setattr(comparison, "propose_total_formula", lambda *a, **k: {})
    monkeypatch.setattr(comparison, "experiment", lambda *a, **k: dict(limited=False, proposals=[]))

    def exhausted(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(comparison, "challengers", exhausted)
    result = comparison.compare_designs(batch, [dict(groups=[group])], lambda *a: None, goal="single")
    assert result["limited"] and result["series_search_limited"]
    assert len(result["existing"]["matched"]) == len(group["assignments"]) == 12


def test_series_cancellation_is_not_a_partial_success(monkeypatch):
    import pytest

    from markush.agents.ai_preview import PreviewCancelled
    from markush.formulas.designs import series_frames

    def stop():
        raise PreviewCancelled

    monkeypatch.setattr(series_frames, "checkpoint", stop)
    batch = varying_series()
    with pytest.raises(PreviewCancelled):
        comparison.challengers(
            batch, [comparison.molecule(r["key"]) for r in batch], [], comparison.signature, float("inf")
        )


def test_duplicate_or_unrelated_inputs_do_not_earn_a_shared_frame():
    from markush.formulas.designs.series_search import challengers

    for batch in (samples(*(["FC1CCCCC1", "CC"] * 30)), samples(*("C" * i for i in range(2, 26)))):
        assert not challengers(
            batch, [comparison.molecule(r["key"]) for r in batch], [], comparison.signature, float("inf")
        )


def test_completion_uses_rare_ports_without_dropping_previously_matched_rows():
    from markush.formulas.designs.series_search import _complete_sites

    batch = samples(
        "CCc1nc(F)ccc1OC", "Clc1nc(F)ccc1OC", "CCc1nc(F)cc(Br)c1OC", "CCc1nc(F)cc(I)c1OC", "O=C(O)CCO"
    )
    base = dict(core="[*:1]c1nc(F)ccc1OC")
    assert not any(r["problems"] for r in batch)
    initial, _, _ = comparison.evaluate(base, batch)
    assert initial["matched"] == ["a0", "a1"]
    target = [comparison.molecule(r["key"]) for r in batch]
    result = _complete_sites(base, target, comparison.signature, set(), float("inf"))
    after, _, _ = comparison.evaluate(result, batch)
    assert after["matched"] == ["a0", "a1", "a2", "a3"]
    assert [row["id"] for row in after["unresolved"]] == ["a4"]
    assert comparison.geometry(result)["fixed"] == comparison.geometry(base)["fixed"]


def test_more_than_one_orientation_is_not_one_assignment():
    from markush.formulas.designs.series_layouts import drawings, environment

    panel = [environment(comparison.molecule(s)) for s in ("Fc1ccc(Cl)cc1", "Brc1ccc(I)cc1")]
    proposals = list(drawings(comparison.molecule("c1ccccc1"), panel, float("inf")))
    assert proposals
    for hits, unique, _, _, group in proposals:
        assert hits == 2 and unique == 0
        result, _, _ = comparison.evaluate(group, samples("Fc1ccc(Cl)cc1", "Brc1ccc(I)cc1"))
        assert not result["matched"] and len(result["ambiguous"]) == 2


def test_core_hypotheses_do_not_erase_stereocentres_or_charge():
    from markush.formulas.designs.series_layouts import drawings, environment

    for core, inputs in (
        ("C1CCCCC1O", ("F[C@H]1CCC[C@H](Cl)C1O", "F[C@@H]1CCC[C@H](Cl)C1O")),
        ("C1CCNCC1O", ("C1CC[NH2+]CC1O", "C1CC[NH+](C)CC1O")),
    ):
        panel = [environment(comparison.molecule(s)) for s in inputs]
        assert not list(drawings(comparison.molecule(core), panel, float("inf")))


def test_old_workspace_runs_remain_readable_but_use_a_distinct_identity():
    from markush.formulas.designs.runs import ALGORITHM, identities

    versions = [
        spec["algorithm"] for slot, spec in identities("batch", varying_series()).values() if slot == "single"
    ]
    assert versions[0] == ALGORITHM > 12
    assert 12 in versions


def test_series_discovery_cannot_consume_the_existing_extension(monkeypatch):
    # Simulate a long, inconclusive challenger beside a completed primary.
    # The regular search must retain its original allowance when resumed.
    batch = varying_series()
    group = dict(name="incumbent", core="O=C([*:1])N1CCCCCCOCCCCCC1")
    _, group["assignments"], _ = comparison.evaluate(group, batch)
    now, windows = [0.0], []

    def baseline(*args, **kwargs):
        windows.append(kwargs["time_limit"])
        now[0] += 4
        return {}

    def challenger(*args, **kwargs):
        now[0] += 9
        return []

    monkeypatch.setattr(comparison, "monotonic", lambda: now[0])
    monkeypatch.setattr(comparison, "propose_total_formula", baseline)
    monkeypatch.setattr(comparison, "experiment", lambda *a, **k: dict(limited=False, proposals=[]))
    monkeypatch.setattr(comparison, "challengers", challenger)
    options = [dict(groups=[group])]
    first = comparison.compare_designs(batch, options, lambda *a: None, goal="single")
    second = comparison.compare_designs(
        batch, options, lambda *a: None, goal="single", extended=True, previous=first
    )
    assert windows[1] == second["search"]["target_seconds"] - 4
    assert second["search"]["cumulative_ms"] == 26_000


def test_balanced_series_time_survives_without_a_cross_group_run(monkeypatch):
    batch = varying_series()
    group = dict(name="incumbent", core="O=C([*:1])N1CCCCCCOCCCCCC1")
    _, group["assignments"], _ = comparison.evaluate(group, batch)
    candidates = [dict(groups=[group])]
    now, windows = [0.0], []

    def representatives(*args, **kwargs):
        now[0] += 2
        return dict(limited=False, proposals=[])

    def regular(*args, **kwargs):
        windows.append(kwargs["time_limit"])
        now[0] += 4
        return {}

    def challenger(*args, **kwargs):
        now[0] += 9
        return []

    monkeypatch.setattr(comparison, "monotonic", lambda: now[0])
    monkeypatch.setattr(comparison, "propose_total_formula", regular)
    monkeypatch.setattr(comparison, "experiment", representatives)
    monkeypatch.setattr(comparison, "challengers", challenger)

    def run(**kwargs):
        return comparison.compare_designs(batch, candidates, lambda *a: None, **kwargs)

    current = run(goal="balanced")
    assert current["search"]["cumulative_ms"] == 11_000
    assert current["search"]["series_ms"] == 9_000
    first = run(goal="single", previous=current)
    last = run(goal="single", previous=first, extended=True)
    assert windows == [first["search"]["target_seconds"], last["search"]["target_seconds"] - 6]
    assert last["search"]["cumulative_ms"] == 41_000
    assert last["search"]["series_ms"] == 27_000

    def failed(*args, **kwargs):
        raise ValueError

    monkeypatch.setattr(comparison, "propose_total_formula", failed)
    partial = run(goal="single", previous=first, extended=True)
    assert partial["limited"] and partial["search"]["cumulative_ms"] == 37_000
    assert partial["search"]["series_ms"] == 27_000

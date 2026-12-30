"""Offline, synthetic comparisons. Only the first timed search is interrupted."""
import pytest

from markush.chemistry import molecule
from markush.formulas import topology_candidates as topology
from markush.formulas.design import ring_size
from markush.formulas.designs import comparison
from markush.formulas.designs.runs import ALGORITHM, identities
from tests.formulas.test_conserved_rings import family, rows_for


def timed_preview(monkeypatch, rows, *, expired=True, small="O=C([*:1])N[*:2]"):
    # Reproduce a timed-out topology followed by a fully assigned fallback.
    def timed(*args, **kwargs):
        result = dict(search=dict(topology={"timeout": 1} if expired else {}, limited=True))
        if small:
            result["group"] = dict(core=small)
        return result

    monkeypatch.setattr(comparison, "propose_total_formula", timed)
    monkeypatch.setattr(comparison, "experiment", lambda *a, **kw: dict(limited=True, proposals=[]))
    if small:
        monkeypatch.setattr(comparison, "challengers", lambda *a, **kw: [])
    return comparison.compare_designs(rows, [], lambda *a: None, goal="single")


@pytest.mark.parametrize("reverse", [False, True])
def test_timed_ring_recovers_the_full_panel_and_retains_the_cross_series_cut(monkeypatch, reverse):
    rows = family()
    if reverse:
        rows.reverse()
    result = timed_preview(monkeypatch, rows, small=None)
    assert result["status"] == "found"
    best = result["options"][0]
    assert ring_size(molecule(best["group"]["core"])) == 13
    fallback = next(p for p in result["options"] if p["origin"] == "跨系列共同片段")
    assert ring_size(molecule(fallback["group"]["core"])) == 6
    expected = {r["id"] for r in rows}
    for candidate in (best, fallback):
        assert set(candidate["verified"]) == set(candidate["matched"]) == expected
        assert not candidate["unresolved"] and not candidate["ambiguous"]
    assert best["fragments"]["largest"] < fallback["fragments"]["largest"]
    assert best["fragments"]["total_atoms"] < fallback["fragments"]["total_atoms"]
    assert best["rank"] < fallback["rank"]
    assert result["search"]["excluded_ms"] >= result["search"]["ring_retry_ms"] > 0


@pytest.mark.parametrize("kind", ["open", "mixed", "complete", "retained"])
def test_no_second_search_for_nonmatching_ring_conditions(monkeypatch, kind):
    rows = family()
    small = "O=C([*:1])N[*:2]"
    if kind == "open":
        rows = rows_for(["O=C(C)NCC", "O=C(CC)NCC"])
    elif kind == "mixed":
        rows[-1] = dict(rows_for(["O=C(C)NCC"])[0], id="last", line=40)
    elif kind == "retained":
        rows = rows_for(["O=C1NCCCCCCC1F", "O=C1NCCCCCCC1Cl"])
        small = "O=C1NCCCCCCC1[*:1]"

    def forbidden(*args, **kwargs):
        pytest.fail("A normal preview must not repeat the topology search")

    monkeypatch.setattr(topology, "discover_topologies", forbidden)
    result = timed_preview(monkeypatch, rows, expired=kind != "complete", small=small)
    assert result["status"] == "found"
    assert not result["search"].get("ring_retry_ms")


def test_algorithm_key_does_not_accept_old_or_experimental_runs():
    versions = {spec["algorithm"] for slot, spec in identities("batch", family()).values() if slot == "single"}
    assert {13, 14, 15} <= versions and ALGORITHM > 15


@pytest.mark.parametrize("failure", ["timeout", "missing", "ambiguous", "different", "larger", "witness"])
def test_a_retry_cannot_promote_an_unchecked_or_worse_result(monkeypatch, failure):
    from markush.formulas.designs import ring_retry

    rows = family()
    original = comparison.evaluate
    recover = ring_retry.recover
    attempts = []

    def check_once(*args, **kwargs):
        attempts.append(True)
        if failure == "timeout":
            raise TimeoutError
        result = recover(*args, **kwargs)
        assert result
        if failure == "witness":
            result["check"]["missing"] = 1
        return result

    def altered(group, batch):
        summary, terms, pending = original(group, batch)
        if ring_size(molecule(group["core"])) >= 8:
            if failure == "missing":
                summary["verified"][-1] = "wrong"
            elif failure == "ambiguous":
                summary["ambiguous"].append(rows[0]["id"])
            elif failure == "different":
                terms[rows[0]["id"]] = terms[rows[-1]["id"]]
            elif failure == "larger":
                summary["fragments"]["total_atoms"] += 1000
        return summary, terms, pending

    monkeypatch.setattr(ring_retry, "recover", check_once)
    monkeypatch.setattr(comparison, "evaluate", altered)
    result = timed_preview(monkeypatch, rows)
    assert attempts == [True]
    assert result["series_search_limited"]
    fallback, = result["options"]
    assert ring_size(molecule(fallback["group"]["core"])) == 0
    assert set(fallback["matched"]) == {row["id"] for row in rows}


def test_cancellation_during_optional_validation_is_not_a_result(monkeypatch):
    from markush.infrastructure.ai_preview import PreviewCancelled
    from markush.formulas.designs import ring_retry

    def cancelled(*args, **kwargs):
        raise PreviewCancelled

    monkeypatch.setattr(ring_retry, "recover", cancelled)
    with pytest.raises(PreviewCancelled):
        timed_preview(monkeypatch, family())


@pytest.mark.parametrize("succeeds", [True, False])
def test_initial_group_can_trigger_ring_retry_without_duplicating_the_initial_card(monkeypatch, succeeds):
    rows = family()
    initial = dict(core="O=C([*:1])N[*:2]", name="series")
    _, terms, _ = comparison.evaluate(initial, rows)
    initial["assignments"] = terms
    candidates = [dict(groups=[initial])]
    calls = []
    discover = topology.discover_topologies

    def recorded(*args, **kwargs):
        calls.append(True)
        return discover(*args, **kwargs) if succeeds else iter(())

    monkeypatch.setattr(topology, "discover_topologies", recorded)
    monkeypatch.setattr(comparison, "propose_total_formula",
                        lambda *a, **kw: dict(search=dict(topology={"timeout": 1}, limited=True)))
    monkeypatch.setattr(comparison, "experiment", lambda *a, **kw: dict(limited=True, proposals=[]))
    monkeypatch.setattr(comparison, "challengers", lambda *a, **kw: [])
    result = comparison.compare_designs(rows, candidates, lambda *a: None, goal="single")
    assert calls == [True]
    existing = result["existing"]
    assert "group" not in existing and "id" not in existing
    assert set(existing["matched"]) == set(terms)
    if succeeds:
        recovered, = result["options"]
        assert ring_size(molecule(recovered["group"]["core"])) == 13
        assert recovered["rank"] < existing["rank"]
        assert not result.get("series_search_limited")
    else:
        assert not result["options"] and result["series_search_limited"]

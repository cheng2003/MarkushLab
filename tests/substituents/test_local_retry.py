"""Offline regression tests for bounded recovery in fresh drawing trials."""

from copy import deepcopy

import pytest

from markush.chemistry import normalize_markush_smiles, rebuild, split_linked_r_values
from markush.formulas.network_check import priority_sites, search_order
from markush.substituents.drawing.catalog import catalog
from markush.substituents.drawing.scratch import job_payload
from markush.substituents.matching import candidates, standalone_sites
from tests.support import stage_01
from tests.support.mixed_networks import MIX, SAMPLES, bare, rows


project_client = stage_01.project_client


def fresh(values=SAMPLES, **context):
    return job_payload(
        dict(core=normalize_markush_smiles(MIX)),
        None,
        False,
        "unit",
        rows(values),
        {"history": {}, "protected": [], **context},
    )


def test_fresh_job_retries_limited_ports_once_without_altering_saved_job(monkeypatch):
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)
    data = fresh(protected=["2"])
    old = deepcopy(data)
    old.pop("local_retry", None)
    baseline = catalog(old)
    assert baseline["network"]["failures"] == {"search_limited": 2}
    trial = catalog(data)
    assert trial["auto_ids"] == ["1", "3"] and trial["protected_ids"] == ["2"]
    assert trial["local_retry"] == {"attempts": 2, "resolved": 2, "limited": False}
    assert trial["network"]["failures"] == {}
    for key, parts in trial["auto"].items():
        assert rebuild(trial["core"], parts) == data["records"][int(key) - 1]["key"]
        linked, regular = split_linked_r_values(parts)
        assert {k: bare(v) for k, v in linked.items()} == {"R7": "C", "R13": "O", "R2": "O"}
        assert bare(regular[0]) == {"1": "F", "3": "I"}[key]
    assert catalog(old) == baseline
    assert search_order.get() is None and not priority_sites.get()


@pytest.mark.parametrize("code", ["calculation_failed", "ownership_pending"])
def test_recalculate_only_the_unfinished_row(monkeypatch, code):
    data = fresh()
    expected = catalog(data)
    original = candidates.solve_rows
    retried = []

    def interrupt(group, records, **kw):
        if search_order.get():
            retried.extend(row["id"] for row in records)
            return original(group, records, **kw)
        auto, undecided = original(group, records, **kw)
        del auto["2"]
        undecided["2"] = dict(code=code, reason="injected", options=[])
        return auto, undecided

    monkeypatch.setattr(candidates, "solve_rows", interrupt)
    actual = catalog(data)
    assert retried == ["2"]
    assert actual["auto"] == expected["auto"]
    assert actual["local_retry"]["resolved"] == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"network_strategy": "anchors"},
        {"pins": [{"site": "R1"}]},
        {"matching_assignments": {"1": []}},
        {"history": {"1": {"excluded": True}}},
    ],
)
def test_preserve_explicit_review_or_prior_decisions(monkeypatch, extra):
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)
    data = dict(fresh(SAMPLES[:1]), **extra)
    before = deepcopy(data)
    before.pop("local_retry", None)
    assert catalog(data) == catalog(before)


def test_compute_all_and_only_possible_x_values_without_increasing_trial_limit(monkeypatch):
    # The N must be part of the scaffold, even though two values are allowed.
    core = normalize_markush_smiles(MIX.replace("nc(", "[n:1]c("))
    data = fresh(SAMPLES[:1])
    data["formula"] = dict(core=core, x_sites=1, atom_choices={"X1": ["CH", "N"]})
    monkeypatch.setattr(candidates, "MAX_CONCRETE_TRIALS", 1)
    assert candidates.solve_rows(data["formula"], data["records"])[1]["1"]["code"] == "search_limited"
    trial = catalog(data)
    assert trial["auto_ids"] == ["1"] and "X1=N" in trial["auto"]["1"]
    assert candidates.MAX_CONCRETE_TRIALS == 1
    # An incomplete enumeration of the orientations must never force an assignment.
    monkeypatch.setattr(candidates, "MAX_X_ALIGNMENTS", 0)
    rerun = catalog(data)
    assert not rerun["auto"] and rerun["pending"][0]["code"] == "search_limited"


@pytest.mark.parametrize("failure", ["ambiguous", "timeout", "mismatch", "ownership"])
def test_unfinished_retries_never_consume_a_pending_row(monkeypatch, failure):
    from markush.substituents.drawing import local_retry

    data = fresh()
    valid = catalog(data)["auto"]
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)
    legacy = deepcopy(data)
    legacy.pop("local_retry")
    expected = catalog(legacy)

    def proposed(formula, row):
        key = row["id"]
        if failure == "timeout":
            raise TimeoutError
        if failure == "ambiguous":
            return {}, {key: dict(options=[valid[key]], alignments=[[1], [2]])}
        if failure == "mismatch":
            return {key: valid["2" if key == "1" else "1"]}, {}
        return {key: valid[key]}, {}

    monkeypatch.setattr(local_retry, "_solve_one", proposed)
    if failure == "ownership":
        # All three proposals rebuild but cannot be mapped to the raw molecule.
        for row in data["records"]:
            row["raw"] = "CC"
    trial = catalog(data)
    assert trial.pop("local_retry")["resolved"] == 0
    assert trial == expected
    assert search_order.get() is None and not priority_sites.get()


def test_retry_budget_is_shared_and_late_results_are_never_promoted(monkeypatch):
    from markush.substituents.drawing import local_retry

    data = fresh()
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)
    monkeypatch.setattr(local_retry, "MAX_RETRY_ROWS", 1)
    first = catalog(data)
    assert first["local_retry"] == dict(attempts=1, resolved=1, limited=True)
    assert first["auto_ids"] == ["1"]
    assert [row["id"] for row in first["pending"]] == ["2", "3"]
    # Simulate an overrun inside the solver; no real sleeps or shared time mock.
    now = [0.0]
    original = local_retry._solve_one

    def overrun(*args):
        result = original(*args)
        now[0] += local_retry.MAX_RETRY_SECONDS
        return result

    monkeypatch.setattr(local_retry, "_solve_one", overrun)
    monkeypatch.setattr(local_retry, "monotonic", lambda: now[0])
    monkeypatch.setattr(local_retry, "MAX_RETRY_ROWS", 20)
    late = catalog(data)
    assert late["local_retry"] == dict(attempts=1, resolved=0, limited=True)
    assert not late["auto"] and len(late["pending"]) == 3


def test_ambiguous_alignment_mismatch_and_invalid_input_are_untouched(monkeypatch):
    from markush.substituents.drawing import local_retry

    data = fresh(["FCOC(Cl)CCCO", "???", "CC"])
    data["formula"]["core"] = normalize_markush_smiles("FC[*:29]C(Cl)C[*:7][*:13]")
    old = deepcopy(data)
    old.pop("local_retry")
    expected = catalog(old)
    assert expected["families"] and len(expected["pending"]) == 2
    monkeypatch.setattr(local_retry, "_solve_one", lambda *a: pytest.fail("ineligible retry"))
    assert catalog(data) == expected


def test_diverse_unique_combinations_keep_all_site_identities(monkeypatch):
    from random import Random
    from markush.substituents.drawing import local_retry

    # Distinct complete structures with terminal, bridge and chain variation.
    # Expected site labels come from the generator, independent of the solver.
    cases = [
        (a, b, c)
        for a in ("F", "Br", "I", "Cl", "C", "N", "[13CH3]")
        for b in ("O", "N", "S", "F")
        for c in ("O", "S", "N", "[18O]")
    ]
    Random(1227).shuffle(cases)
    cases = cases[:32]
    data = fresh([f"{a}c1nc(C{b})c(Cl)cc1{c}c2ccncc2" for a, b, c in cases])
    assert len({row["key"] for row in data["records"]}) == len(cases)
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)
    # The clock is covered separately; avoid coupling coverage to CI speed.
    monkeypatch.setattr(local_retry, "monotonic", lambda: 0)
    trial = catalog(data)
    assert trial["local_retry"]["resolved"] == len(cases)
    assert not trial["pending"] and not trial["families"]
    for key, parts in trial["auto"].items():
        a, b, c = cases[int(key) - 1]
        linked, regular = split_linked_r_values(parts)
        assert {k: bare(v) for k, v in linked.items()} == {"R7": "C", "R13": b, "R2": c}
        assert bare(regular[0]) == a


def test_cancellation_of_last_row_is_never_swallowed(monkeypatch):
    from markush.agents.ai_preview import Preview, PreviewCancelled, bind
    from markush.substituents.drawing import local_retry

    signal = Preview()
    data = fresh(SAMPLES[:1])
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)

    def stop(formula, row):
        signal.stopped.set()
        raise TimeoutError

    monkeypatch.setattr(local_retry, "_solve_one", stop)
    with bind(signal), pytest.raises(PreviewCancelled):
        catalog(data)
    assert search_order.get() is None and not priority_sites.get()


def test_manual_preferences_can_still_reopen_successful_retries(monkeypatch):
    data = dict(fresh(SAMPLES[:1]), check_cut_preference=True)
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)
    trial = catalog(data)
    assert trial["local_retry"] == dict(attempts=1, resolved=0, limited=False)
    assert not trial["auto"] and trial["families"][0]["ids"] == ["1"]


def test_worker_caches_recovered_results_but_still_requires_preview_confirmation(project_client, monkeypatch):
    from tests.support.stage1_drawing import setup, start, save
    from tests.support.workflow import good

    data = ("id,SMILES\n" + "".join(f"{i},{s}\n" for i, s in enumerate(SAMPLES, 1))).encode()
    client, root, _, path = setup(project_client, data)
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 2)
    body, trial = start(client, root, path, core=MIX)
    assert trial["local_retry"]["resolved"] == 3
    assert trial["auto_ids"] == ["1", "2", "3"]
    assert start(client, root, path, core=MIX) == (body, trial)
    assert good(client.get(root))["project"]["head_id"] is None
    head = save(client, path, dict(body, selections=[]))
    assert head and good(client.get(root))["project"]["head_id"] == head


def test_retry_spends_shared_time_on_search_limits_before_repeated_calculation_failures(monkeypatch):
    from markush.substituents.drawing import local_retry

    active = [dict(id=str(i), problems=[]) for i in range(16)]
    todo = {r["id"]: dict(code="calculation_failed", reason="broken") for r in active}
    todo["15"] = dict(code="search_limited", reason="budget")
    original = deepcopy(todo)
    seen = []

    def failed(group, row):
        seen.append(row["id"])
        return {}, {row["id"]: dict(todo[row["id"]])}

    monkeypatch.setattr(local_retry, "_solve_one", failed)
    summary, gained = local_retry.retry_unfinished(dict(formula={}), active, {}, {}, todo)
    assert seen[0] == "15" and len(seen) == 4
    assert summary["limited"] and not gained and todo == original


@pytest.mark.parametrize("failure", [RuntimeError, ValueError, OverflowError])
def test_raised_calculation_failures_also_stop_at_three(monkeypatch, failure):
    from markush.substituents.drawing import local_retry

    active = [dict(id=str(i), problems=[]) for i in range(9)]
    pending = {r["id"]: dict(code="calculation_failed", reason="error") for r in active}
    prior = deepcopy(pending)

    def fail(*args):
        raise failure("injected")

    monkeypatch.setattr(local_retry, "_solve_one", fail)
    summary, gained = local_retry.retry_unfinished(dict(formula={}), active, {}, {}, pending)
    assert not gained and pending == prior
    assert summary == dict(attempts=3, limited=True)

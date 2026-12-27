"""Probe distinct causes within the existing cap, never historical exceptions."""

from markush.agents import network_advice


def test_local_probe_represents_different_causes_without_changing_the_batch():
    rows = [dict(id=str(i), problems=[]) for i in range(10)]
    reasons = ["template_mismatch"] * 5 + [
        "search_limited",
        "calculation_failed",
        "invalid_input",
        "search_limited",
        "search_limited",
    ]
    trial = dict(
        pending=[dict(id=str(i), code=code) for i, code in enumerate(reasons)],
        protected_ids=["8"],
        excluded_ids=["9"],
        undoable_ids=["0"],
        families=[],
        auto_ids=[],
    )
    sample = network_advice.probe_sample(trial, rows)
    assert [r["id"] for r in sample] == ["1", "5", "6", "2"]
    assert [r["id"] for r in rows] == list(map(str, range(10)))

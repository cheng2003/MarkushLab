"""Synthetic drawing actions. No external calls, files or real compounds."""

from copy import deepcopy
import json

import pytest

from markush.agents import preview_agent as agent
from markush.contracts import DrawingPreview
from tests.substituents.test_conditional_lessons import make_lesson_batch


@pytest.fixture(scope="module")
def drawing():
    return make_lesson_batch()


def simulate(drawing, model=False, **overrides):
    trial, records = drawing
    body = DrawingPreview(job_id="secret_job", expected_head=None, **overrides)
    return agent.analyze(
        "secret_batch", None, records, None, {}, [], trial, body, model=model, fresh=lambda: True
    )


def test_partition_and_local_verified(drawing, monkeypatch):
    trial, _ = drawing
    original = deepcopy(trial)
    monkeypatch.setattr(agent, "request_advice", lambda *a, **k: pytest.fail("offline"))
    result = simulate(drawing)
    assert trial == original
    assert len(result["groups"]) >= 2
    ids = [i for g in result["groups"] for i in g["ids"]]
    assert len(set(ids)) == len(ids)
    assert any(len(g["ids"]) > 1 for g in result["groups"])
    assert all(o["picks"] for g in result["groups"] for o in g["options"])
    assert result["combined"] and not result["used_model"]
    chosen = {i for g in result["groups"] if g["recommended"] for i in g["ids"]}
    undecided = {i for g in result["groups"] if not g["recommended"] for i in g["ids"]}
    assert chosen and set(result["combined"]["ids"]) == chosen
    assert chosen.isdisjoint(undecided) and chosen | undecided == set(ids)
    for group in result["groups"]:
        assert bool(group["recommended"]) == agent._unique(group["options"], 0)
    assert "preview_id" not in result


def test_blocked_and_earlier_decisions_stay_separate(drawing):
    trial = deepcopy(drawing[0])
    for field, key in zip(
        ("protected_ids", "excluded_ids", "undoable_ids", "previous_batch_ids"), ("M0", "M1", "M2", "M3")
    ):
        trial[field] = [key]
    rows = [i for g in agent.group_cases(trial) for i in g["ids"]]
    assert not set(rows).intersection({"M0", "M1", "M2", "M3"})
    assert agent.group_cases({**trial, "positions": {"landing": [4]}}) == []
    assert agent.group_cases({**trial, "network": {"blocked": True}}) == []


def test_only_anonymous_menu_and_safe_fallback(drawing, monkeypatch):
    trial, _ = drawing
    seen = []

    def request(prompt, fresh, validate, **kwargs):
        seen.append(prompt)
        assert all(s not in prompt for s in ("secret_job", "secret_batch", trial["core"], "M0", "[*", "R17"))
        assert validate({"choices": [True], "first": "atom"}) is None
        assert validate({"choices": [0], "first": "invent"}) is None
        assert validate({"choices": [999], "first": "none"}) is None
        n = len(json.loads(prompt.splitlines()[-1])["groups"])
        return validate({"choices": [1] * n, "first": "none"})

    monkeypatch.setattr(agent, "request_advice", request)
    answer = simulate(drawing, True)
    assert len(seen) == 1 and answer["used_model"]
    assert all(g["recommended"] == int(agent._unique(g["options"], 0)) for g in answer["groups"])
    assert all(g.get("ai", False) == bool(g["recommended"]) for g in answer["groups"])
    monkeypatch.setattr(agent, "request_advice", lambda *a, **k: {"warning": "bad"})
    result = simulate(drawing, True)
    assert not result["used_model"] and result["warning"] and result["groups"]


def test_explicit_instruction_and_active_lock_never_invoke_advice(drawing, monkeypatch):
    monkeypatch.setattr(agent, "request_advice", lambda *a, **k: pytest.fail("do not bypass user choices"))
    assert not simulate(drawing, True, instruction="保留骨架")["groups"]
    assert not simulate(drawing, True, lock=True)["groups"]


def test_cross_family_positions_require_distinct_per_row_proof():
    trial = {"families": [], "position_choices": []}
    # No cross-family equality of option numbers is assumed.
    for i, k in enumerate(("a", "b", "same", "missing")):
        trial["families"].append(
            dict(
                ids=[k],
                key=f"F{i}",
                options=[dict(key=option, assignments={k: ["R1=" + option]}) for option in ("m", "n")],
            )
        )
    trial["position_choices"] = [
        dict(title="cut left", options_by_id=dict(a="m", b="n", same="n", missing="m")),
        dict(title="cut right", options_by_id=dict(a="n", b="m", same="n")),
    ]
    first = agent.group_cases(trial)[0]
    assert first["ids"] == ["a", "b"]
    assert first["options"][0]["picks"] == [
        dict(family="F0", option="m", ids=["a"]),
        dict(family="F1", option="n", ids=["b"]),
    ]
    assert sum(len(g["ids"]) for g in agent.group_cases(trial)) == 4


def test_identical_variable_menus_do_not_split_by_independent_side_chain():
    trial = {"families": []}
    for i in range(22):
        key = f"k{i}"
        left, right = ["R1=CO", "R2=C"], ["R1=C", "R2=OC"]
        if i == 19:
            right = ["R1=C", "R2=N"]
        if i % 2:
            left, right = right, left
        options = [
            dict(key=letter, assignments={key: [*parts, "C" * (i + 1) + "[*:3]"]})
            for letter, parts in (("a", left), ("b", right))
        ]
        trial["families"].append(dict(ids=[key], key=f"F{i}", options=options, alignments=i == 20))
    trial["protected_ids"] = ["k21"]
    bulk, different = agent.group_cases(trial)
    assert bulk["ids"] == [f"k{i}" for i in range(19)]
    assert different["ids"] == ["k19"]
    for option in bulk["options"]:
        keys = [p["option"] for p in option["picks"]]
        assert len(keys) == 19 and keys[0] != keys[1] and keys[::2] == [keys[0]] * 10


def test_x_and_port_differences_are_visible_without_ranking_tied_choices(monkeypatch):
    from markush.chemistry import import_csv
    from markush.substituents.drawing.catalog import catalog
    from markush.substituents.drawing.scratch import job_payload

    records = import_csv(b"id,SMILES\nM1,NCOCCSCN\n", retain_unspecified=True)
    group = dict(core="NC[O:1]C[*:3]", x_sites=1, atom_choices={"X1": ["O", "S"]})
    trial = catalog(job_payload(group, None, False, "", records, dict(history={}, protected=[])))
    monkeypatch.setattr(agent, "request_advice", lambda *a, **k: pytest.fail("no evidence for a preference"))
    result = simulate((trial, records), True)
    (section,) = result["groups"]
    assert [(item["values"], item["largest"]) for item in section["options"]] == [(2, 4), (2, 4)]
    assert not section["recommended"] and not result["combined"]


def test_consistency_uses_the_same_port_not_unrelated_side_chains_or_order():
    # Two equally sized cuts, and an unrelated longer side chain.
    left = "R1=C([*:1])[*:4]"
    right = "R2=OC[*:4]"
    long = "R1=C(C[*:4])[*:1]"
    short = "R2=O[*:4]"
    lookup = {
        ("f", "a"): {"a": [left, right, "CCCCCCCC[*:3]"]},
        ("f", "b"): {"a": [long, short, "CCCCCCCC[*:3]"]},
        ("g", "b"): {"b": [long, "R2=N[*:4]"]},
    }

    def scores(reference):
        evidence = agent._evidence(lookup, reference)
        return [
            agent._metrics(dict(picks=[dict(family="f", option=o, ids=["a"])]), lookup, {}, evidence)
            for o in ("a", "b")
        ]

    a, b = scores({})
    assert a["largest"] == b["largest"] == 8 and a["values"] == b["values"]
    assert b["support"] == 1 and a["support"] == 0
    assert agent._rank(dict(b, extras=None)) < agent._rank(dict(a, extras=None))
    a, b = scores({"verified": [left, "R2=N[*:4]"]})
    assert a["reused"] == 1 and b["reused"] == 0
    assert agent._rank(dict(a, extras=None)) < agent._rank(dict(b, extras=None))
    assert agent._rank(dict(b, extras=0)) < agent._rank(dict(a, extras=1))


def test_only_compare_equal_basis_finite_menus_without_inventing_complete_scope():
    scope = dict(claim_checks=[dict(candidate_combinations=12)], complete=False)
    assert agent._menu_size(scope) == 12
    for change in [
        dict(work_limited=True),
        dict(stop_reasons=["timeout"]),
        dict(failed_combinations=1),
        dict(claim_checks=[dict(candidate_combinations=None)]),
        dict(claim_checks=[]),
    ]:
        assert agent._menu_size(dict(scope, **change)) is None
    common = dict(extras=None, largest=4, values=3, reused=1, support=0, linker=2)
    a, b = dict(common, menu=12), dict(common, menu=18)
    agent._compare_menus([a, b])
    assert agent._rank(a) < agent._rank(b)
    b["menu"] = None
    agent._compare_menus([a, b])
    assert agent._rank(a) == agent._rank(b)
    assert a["extras"] is None and b["extras"] is None

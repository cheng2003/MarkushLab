"""Cross-family position choices on independently constructed symmetric templates."""

import pytest

from markush.agents.drawing_assist import assist
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.contracts import DrawingAssist, DrawingPreview
from markush.substituents.drawing import rules
from markush.substituents.drawing.catalog import catalog, trial_plan
from tests.support import stage_01
from tests.support.stage1_drawing import setup, start, save
from tests.support.workflow import good

project_client = stage_01.project_client

BRIDGED = "Fc1c([*:1])cc([*:3])cc1[*:2]"
ORDINARY = "Fc1c([*:1])cccc1[*:2]"
BRIDGES = ("CC", "CCC", "CCCC", "CCN", "CCOC", "COCC", "CCCOC", "CCNC", "COCCC", "CCNCC", "CCS", "CC")


def context(core, structures):
    inputs = "id,SMILES\n" + "".join(f"M{i},{s}\n" for i, s in enumerate(structures))
    rows = import_csv(inputs.encode(), retain_unspecified=True)
    formula = dict(core=normalize_markush_smiles(core))
    trial = catalog(dict(records=rows, formula=formula, protected=[], history={}))
    return ("synth", None, rows, None, {}, [], trial)


def report(args, instruction=""):
    request = DrawingAssist(job_id="test", expected_head=None, instruction=instruction)
    return assist(*args, request, None)


def test_bridge_series_reduces_decisions_without_silently_selecting_or_assuming_order():
    # 15 rows, 13 families, two duplicates, three ports and one outlier with no bridge.
    args = context(
        BRIDGED, [f"Fc1c2cc({s}O2)cc1N" for s in (*BRIDGES, "CCOCC", "CCC")] + ["Fc1c(Br)cc(O)cc1N"]
    )
    t = args[-1]
    assert len(t["families"]) == 13
    assert not t["cut_ids"] and not t["position_choices"]
    t["families"][1]["options"].reverse()
    r = report(args)
    assert r["question_count"] == 2
    assert [q["ids"] for q in r["questions"]] == [["M14"]]
    assert not r["selections"] and not r["ready_plan"] and not r["learned_ids"]
    (group,) = r["shared"]
    assert group["kind"] == "swap" and not group["suggested"]
    assert {c["label"] for c in group["choices"]} == {"R1", "R2"}
    assert set(group["ids"]) == {f"M{i}" for i in range(14)}
    for c in group["choices"]:
        assert c["scope_complete"] and c["after"] == 14
        chosen = {
            k: next(
                o
                for f in t["families"]
                if f["key"] == p["family"]
                for o in f["options"]
                if o["key"] == p["option"]
            )["assignments"][k]
            for p in c["picks"]
            for k in p["ids"]
        }
        assert set(chosen) == set(group["ids"])
        assert all(f"N[*:{c['label'][1:]}]" in terms for terms in chosen.values())
        request = DrawingPreview(
            job_id="test", expected_head=None, selections=c["picks"], learned_ids=group["ids"]
        )
        plan = trial_plan(*args, request)
        assert set(plan["summary"]["applied_ids"]) == set(group["ids"])


def test_common_bridge_with_variable_other_end():
    args = context(BRIDGED, [f"Fc1c2cc(CCCO2)cc1{s}" for s in ("Cl", "C", "Br", "N")])
    (group,) = report(args)["shared"]
    assert group["kind"] == "swap" and "R3" in group["atom"]
    assert len(group["ids"]) == 4


def test_two_positions_show_scope_and_require_a_choice():
    # Variation at fixed R3 admits two unobserved combinations for either choice.
    args = context(BRIDGED, ["Fc1c(Cl)cc(O)cc1N", "Fc1c(C)cc(C)cc1N", "Fc1c(Br)cc(O)cc1N"])
    args[-1]["excluded_ids"] = ["M2"]
    r = report(args)
    (group,) = r["shared"]
    assert group["ids"] == ["M0", "M1"]
    assert not r["selections"] and not r["ready_plan"]
    assert all(c["extra_count"] == 2 for c in group["choices"])


@pytest.mark.parametrize(
    "case", ["scope", "blocked", "different", "alignment", "conditional", "one_family", "pins"]
)
def test_not_a_safe_shared_decision(case, monkeypatch):
    args = context(ORDINARY, ["Fc1c(Cl)cccc1N", "Fc1c(Br)cccc1N"])
    t = args[-1]
    if case in {"scope", "blocked"}:

        def changed(*params):
            plan = trial_plan(*params)
            if case == "scope":
                plan["summary"]["scope_complete"] = False
            else:
                plan["summary"]["blocked_reasons"] = ["test"]
            return plan

        monkeypatch.setattr(rules, "trial_plan", changed)
    elif case == "alignment":
        t["families"][0]["alignments"] = {"M0": [(1, 2)]}
    elif case == "different":
        args = context(ORDINARY, ["Fc1c(Cl)cccc1N", "Fc1c(Br)cccc1O"])
    elif case == "one_family":
        args = context(ORDINARY, ["Fc1c(Cl)cccc1N", "Nc1cccc(Cl)c1F"])
    elif case == "pins":
        t["pins"] = ["M0"]
    r = report(args, "M0 例外" if case == "conditional" else "")
    assert not r["shared"] and not r["selections"]


def test_overlapping_rules_cannot_fill_a_row_twice():
    # Shared NH2 covers three rows. Only the remaining two rows may be
    # offered the common bridge even though both rules also match M0.
    series = [
        "Fc1c2cc(CCCO2)cc1N",
        "Fc1c2cc(CCO2)cc1N",
        "Fc1c2cc(CCNCO2)cc1N",
        "Fc1c2cc(CCCO2)cc1Cl",
        "Fc1c2cc(CCCO2)cc1O",
    ]
    result = report(context(BRIDGED, series))
    assert result["question_count"] == 2
    assert sorted(len(g["ids"]) for g in result["shared"]) == [2, 3]
    assert sorted(k for g in result["shared"] for k in g["ids"]) == [f"M{i}" for i in range(5)]


def test_seeded_exchanges_preserve_both_ends_and_stereochemistry():
    """Vary actual chemistry, not just port numbers. Derive the answer from construction."""
    from itertools import product
    from random import Random

    from markush.substituents.drawing.swaps import _anchors

    rng = Random(122703)
    tails = ["Cl", "Br", "C", "CO", "N", "CCN", "OC", "O", "[H]", "N#C", "[13CH3]", "C[C@H](O)"]
    # Each bridge starts with an oxygen and terminates in carbon. Reversing
    # its attachments changes its direction even when the atom counts match.
    middles = ["".join(units) for units in product(("C", "N", "C(=O)", "C(C)"), repeat=2)]
    for tail, middle in product(tails, middles):
        a, b, fixed = rng.sample(range(1, 99), 3)
        anchor = f"{tail}[*:{a}]"
        other = f"{tail}[*:{b}]"
        first = f"[*:{b}]O{middle}C[*:{fixed}]"
        second = f"[*:{a}]O{middle}C[*:{fixed}]"
        options = [
            dict(key="left", assignments={"M": [first, anchor]}),
            dict(key="right", assignments={"M": [other, second]}),
        ]
        rng.shuffle(options)
        anchors = list(_anchors(options, "M"))
        assert len(anchors) == 2
        assert all((i, j) == tuple(sorted((a, b))) for (_, i, j, _), _ in anchors)
        assert {mapping["inside"] for _, mapping in anchors} == {"left", "right"}
        # Same substituent and count, wrong bridge end or changed bond order.
        for wrong in [f"[*:{fixed}]O{middle}C[*:{a}]", f"[*:{a}]O{middle}C(=O)[*:{fixed}]"]:
            bad = [
                dict(key="left", assignments={"M": [anchor, first]}),
                dict(key="right", assignments={"M": [other, wrong]}),
            ]
            assert not list(_anchors(bad, "M"))


def test_enantiomer_is_not_a_position_swap():
    options = [
        dict(key="left", assignments={"M": ["C[C@H](O)[*:1]", "N[*:2]"]}),
        dict(key="right", assignments={"M": ["C[C@@H](O)[*:2]", "N[*:1]"]}),
    ]
    from markush.substituents.drawing.swaps import _anchors

    assert not list(_anchors(options, "M"))


def test_saved_batch_reopens_as_batch_without_a_new_shared_choice(project_client):
    rows = b"id,SMILES\nA,Fc1c2cc(CCO2)cc1N\nB,Fc1c2cc(CCCO2)cc1N\n"
    client, root, _, path = setup(project_client, rows)
    body, _ = start(client, root, path, core=BRIDGED)
    (group,) = good(client.post(path + "/assist", json=body))["shared"]
    selected = next(c for c in group["choices"] if c["label"] == "R1")
    head = save(client, path, dict(body, selections=selected["picks"], learned_ids=group["ids"]))
    again, trial = start(client, root, path, head=head, core=BRIDGED)
    assert sorted(trial["previous_batch_ids"]) == ["A", "B"]
    assert not good(client.post(path + "/assist", json=again))["shared"]


def test_identical_atom_variables_remain_fixed_but_changed_variables_prevent_sharing():
    from markush.substituents.drawing.swaps import _anchors

    options = [
        dict(key="one", assignments={"M": ["X1=N", "C[*:1]", "O[*:2]"]}),
        dict(key="two", assignments={"M": ["X1=N", "C[*:2]", "O[*:1]"]}),
    ]
    assert len(list(_anchors(options, "M"))) == 2
    options[1]["assignments"]["M"][0] = "X1=CH"
    assert not list(_anchors(options, "M"))

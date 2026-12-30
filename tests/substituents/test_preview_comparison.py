"""Anonymous, conditional comparisons. Nothing here uses historical material."""

import json
from copy import deepcopy

import pytest

from markush.agents import preview_agent as agent


def site(first, second, span, branch=0):
    return (
        f"R{first}="
        + "[*:"
        + str(first)
        + "]"
        + "C" * span
        + ("(" + "C" * branch + ")" if branch else "")
        + f"[*:{second}]"
    )


def case(first=73, second=94, reverse=False):
    # Two ways to allocate three heavy atoms to a bridge. A distant group is invariant.
    parts = [site(first, second, 2, 1), site(first, second, 3)]
    if reverse:
        parts.reverse()
    labels = ["private id", "second id"]
    shared = "R41=CCCCCCCCCCC[*:41]"
    lookup = {("secret family", str(i)): {k: [shared, part] for k in labels} for i, part in enumerate(parts)}
    plans = [dict(picks=[dict(family=f, option=k, ids=labels)], extras=None, menu=None) for f, k in lookup]
    for plan in plans:
        plan.update(agent._metrics(plan, lookup, {}, agent._evidence(lookup, {})))
    return dict(ids=labels, options=plans), lookup


@pytest.mark.parametrize("first,second,reverse", [(73, 94, False), (23, 8, True), (8, 23, False)])
def test_local_tie_goes_to_ai_with_distinguishing_aggregate(monkeypatch, first, second, reverse):
    group, lookup = case(first, second, reverse)
    agent._profiles(group, lookup, {}, {})
    assert not agent._unique(group["options"], 0)
    group.update(recommended=0)
    original = deepcopy(group)
    calls = []

    def ask(prompt, before, validate, **kw):
        assert before()
        assert not any(s in prompt for s in ("private id", "secret family", "CCCC", "[*:", f"R{first}="))
        menu = json.loads(prompt.splitlines()[-1])["groups"]
        assert len(menu) == 1
        assert [x["path"] for x in menu[0]] == ([3, 2] if reverse else [2, 3])
        assert all(type(v) in (int, type(None)) for x in menu[0] for v in x.values())
        calls.append(1)
        assert validate(dict(choices=[-1], first="none")) is None
        assert validate(dict(choices=[True], first="none")) is None
        return validate(dict(choices=[2 if reverse else 1], first="none"))

    monkeypatch.setattr(agent, "request_advice", ask)
    report = {"groups": [group], "used_model": False, "warning": ""}
    agent._compare_groups(report, {}, True, lambda: True)
    assert calls == [1] and group["model_eligible"] and group["ai"]
    assert group["recommended"] == (2 if reverse else 1)
    assert group["options"] == original["options"]
    assert report["model_rows"] == 2 and report["used_model"]


def test_abstention_no_license_and_identical_information_stay_open(monkeypatch):
    group, lookup = case()
    agent._profiles(group, lookup, {}, {})
    group.update(recommended=0)

    def refuse(prompt, before, validate, **kw):
        return validate(dict(choices=[0], first="none"))

    report = {"groups": [group], "used_model": False, "warning": ""}
    monkeypatch.setattr(agent, "request_advice", refuse)
    agent._compare_groups(report, {}, True, lambda: True)
    assert report["used_model"] and not group["recommended"] and not group.get("ai")
    monkeypatch.setattr(agent, "request_advice", lambda *a, **k: pytest.fail("no external call"))
    agent._compare_groups(report, {}, False, lambda: True)
    group["options"][1]["profile"] = deepcopy(group["options"][0]["profile"])
    agent._compare_groups(report, {}, True, lambda: True)
    assert not group["model_eligible"] and not group["recommended"]


def test_breadth_before_deeper_comparison_and_no_unfair_shortlist():
    pools = [[str(i) for i in range(9)] for _ in range(29)]
    plan = list(agent._fair_visits(pools))
    assert {i for i, _ in plan[:58]} == set(range(29))
    assert all(int(v) < 2 for _, v in plan[:58])
    assert len(set(plan)) == 261


def test_failed_member_withholds_its_whole_group_and_rechecks_the_rest():
    def make(ids):
        return {"ids": ids, "recommended": 1, "ai": True, "options": [dict(picks=[dict(ids=ids)])]}

    groups = [make(["one"]), make(["two", "three"]), make(["four"])]
    received = []

    def check(picks, failed):
        ids = [k for p in picks for k in p["ids"]]
        received.append(ids)
        if "three" in ids:
            failed.add("three")
            return None
        return dict(ids=ids)

    assert agent._joint(groups, check, lambda: True, True) == {"ids": ["one", "four"]}
    assert received == [["one", "two", "three", "four"], ["one", "four"]]
    assert groups[1]["blocked"] and not groups[1]["recommended"] and not groups[1]["ai"]
    assert agent._joint(groups, lambda p, f: None, lambda: True, True) is None
    assert all(g["blocked"] and not g["recommended"] for g in groups)


@pytest.mark.parametrize(
    "skeleton", ["Clc1nc(COC)ccc1Br", "Clc1ccc(COC)cc1", "O=C1CCCCN1c1cc(COC)ccc1Cl", "Fc1ncccc1COC"]
)
def test_relabel_and_reorder_preserves_assignment_not_index(skeleton):
    from markush.chemistry import import_csv, normalize_markush_smiles
    from markush.substituents.drawing.catalog import catalog
    from markush.substituents.drawing.scratch import job_payload
    from tests.substituents.test_preview_agent import simulate

    molecules = [skeleton.replace("COC", tail) for tail in ["CCOC", "CCOCC", "CCNCC", "CCNCCC", "CCCCOC"]]
    core = normalize_markush_smiles(skeleton.replace("COC", "[*:7][*:31]"))

    def run(rows, prefix):
        members = {prefix + str(n): smiles for n, smiles in enumerate(rows)}
        csv = "ID,SMILES\n" + "\n".join(f"{key},{s}" for key, s in members.items())
        records = import_csv(csv.encode(), retain_unspecified=True)
        group = dict(core=core, x_sites=None, atom_choices=None)
        trial = catalog(job_payload(group, None, False, "", records, dict(history={}, protected=[])))
        lookup = {
            (f["key"], opt["key"]): opt["assignments"] for f in trial["families"] for opt in f["options"]
        }
        result = simulate((trial, records))
        assert set(result["combined"]["ids"]) == set(members)
        return {
            members[k]: sorted(lookup[p["family"], p["option"]][k])
            for p in result["combined"]["picks"]
            for k in p["ids"]
        }

    assert run(molecules, "row") == run(reversed(molecules), "other")


def test_compact_menu_rejects_missing_group_and_allows_a_mixed_reply(monkeypatch):
    group, lookup = case()
    agent._profiles(group, lookup, {}, {})
    group.update(recommended=0)
    report = {"groups": [deepcopy(group) for _ in range(9)], "used_model": False}

    def ask(prompt, before, validate, **kwargs):
        assert before()
        menu = json.loads(prompt.splitlines()[-1])
        assert [g["group"] for g in menu["groups"]] == list(range(1, 10))
        assert all(len(row) == len(menu["columns"]) for g in menu["groups"] for row in g["options"])
        assert validate(dict(choices=[1] * 8, first="none")) is None
        assert validate(dict(choices=[1] * 8 + [3], first="none")) is None
        return validate(dict(choices=[1, 0, 2] * 3, first="none"))

    monkeypatch.setattr(agent, "request_advice", ask)
    agent._compare_groups(report, {}, True, lambda: True)
    assert [g["recommended"] for g in report["groups"]] == [1, 0, 2] * 3
    assert sum(1 for g in report["groups"] if g.get("ai")) == 6

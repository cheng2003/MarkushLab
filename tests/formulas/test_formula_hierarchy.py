"""Offline hierarchy tests. A complete reconstruction alone is insufficient."""
from collections import Counter
from copy import deepcopy
from itertools import product
from time import monotonic

import pytest

from markush import formula_hierarchy as hierarchy
from markush.ai_preview import Preview, PreviewCancelled, bind
from markush.chemistry import import_csv, molecule
from markush.total_formula import propose_total_formula
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import PASSWORD, good, login, wait_job


def macrocycles():
    return [x + "c1ccc(C(=O)N2CCCC" + y + "CCCCCC2)cc1" for y in ("O", "N") for x in ("F", "Cl", "Br")]


def source(structures):
    return ("id,SMILES\n" + "".join(f"s{i},{s}\n" for i, s in enumerate(structures))).encode()


def fixed(rows):
    return [dict(name=r["id"], core=r["key"], assignments={r["id"]: []}) for r in rows]


def plan(rows, groups=None, deep=False, limits=False):
    groups = fixed(rows) if groups is None else groups
    trace = {}
    options = hierarchy.plan_hierarchy(rows, groups, monotonic() + 90, deep, limits, trace)
    return options, trace


def check_tree(options, trace, rows):
    levels, steps = trace["merge_levels"], trace["merge_steps"]
    assert len(levels) == len(options) >= 1
    by_id = {o["id"]: o for o in options}
    leaves = {i: [i] for i in range(1, len(rows)+1)}
    expected = Counter(r["id"] for r in rows)
    for depth, level in enumerate(levels, 1):
        assert level["level"] == depth and level["before"] == len(leaves)
        merges = [step for step in steps if step["level"] == depth]
        assert len(merges) == level["step_count"] > 0
        for step in merges:
            children = [leaves.pop(child) for child in step["children"]]
            assert children == step["from"] and len(children) >= 2
            parent = sorted(i for child in children for i in child)
            assert step["to"] == parent and step["rows"] == len(parent)
            leaves[step["node"]] = parent
        option = by_id[level["design_id"]]
        summary = option["summary"]
        assert summary["merge_level"] == depth
        assert summary["source_groups"] == len(rows)
        assert level["after"] == len(leaves) == len(option["groups"])
        assert level["rows"] == summary["verified"] == len(rows)
        assert summary["clean"] and not summary["extra"] and summary["complete"]
        assert Counter(k for g in option["groups"] for k in g["assignments"]) == expected
        assert sorted(sorted(group["assignments"]) for group in option["groups"]) == sorted(
            sorted(rows[i-1]["id"] for i in leaf) for leaf in leaves.values())


def test_hundred_distinct_macrocycles_keep_two_variable_positions_and_all_levels():
    # Exact 10 x 10 Cartesian panel. The 14-membered ring is *not* a side chain.
    parts = ["F", "Cl", "Br", "I", "C", "CC", "OC", "C#N", "C(F)(F)F", "O"]
    rows = import_csv(source(["O=C(N1CCCCCCOCCCCCC1)c1nc("+a+")c("+b+")cc1-c1ccc(F)cc1"
                              for a, b in product(parts, repeat=2)]))
    assert len({r["key"] for r in rows}) == 100
    options, trace = plan(rows)
    check_tree(options, trace, rows)
    assert len(options) >= 3 and options[0]["summary"]["group_count"] == 1
    assert options[0]["summary"]["variables"] == 2
    assert all(d["summary"]["largest_ring"] == 14 for d in options)
    for option in options:
        for group in option["groups"]:
            mol = molecule(group["core"])  # RingInfo is owned by its parent molecule.
            assert mol.GetRingInfo().NumRings() == 3


@pytest.mark.parametrize("extra", [["CCO"], ["CCO", macrocycles()[0]], ["Fc1ccccc1", "Clc1ccccc1"]])
def test_each_frontier_preserves_exceptions_and_repeated_structures(extra):
    rows = import_csv(source(macrocycles() + extra))
    saved = deepcopy(rows)
    options, trace = plan(rows)
    check_tree(options, trace, rows)
    assert len(options) >= 2 and options[0]["summary"]["group_count"] == 2
    assert all(d["summary"]["largest_ring"] == 12 for d in options)
    if extra[0] == "CCO":
        assert all(any(g["assignments"] == {"s6": []} for g in d["groups"]) for d in options)
    replay, _ = plan(rows[::-1])
    assert [o["id"] for o in replay] == [o["id"] for o in options]
    assert rows == saved


def test_missing_cross_combination_cannot_be_added_by_a_merge():
    rows = import_csv(source([x+"c1cc(C(=O)N2CCCC"+y+"CCCCCC2)ccc1OC"
                              for x, y in (("Cl", "O"), ("F", "N"), ("Cl", "N"))]))
    plans, trace = plan(rows)
    assert plans[0]["summary"]["group_count"] == 2 and trace["merge_rejections"]["scope"] >= 1
    constrained, _ = plan(rows, limits=True)
    assert constrained[0]["summary"]["group_count"] == 1 and constrained[0]["summary"]["clean"]


def test_existing_non_ring_formula_can_be_refitted_without_mutating_sources():
    rows = import_csv(source(["CCNCCOC", "CCNCCOF", "CCNCCOCl", "CCNCCOBr"]))
    groups = [{"name": f"段{i}", "core": "CCNCCO[*:1]",
               "assignments": {f"s{2*i}": [a+"[*:1]"], f"s{2*i+1}": [b+"[*:1]"]}}
              for i, (a, b) in enumerate((("C", "F"), ("Cl", "Br")))]
    old = deepcopy(groups)
    options, _ = plan(rows, groups)
    assert groups == old and options[0]["summary"]["clean"]
    assert options[0]["summary"]["group_count"] == 1 and options[0]["summary"]["verified"] == 4


def test_round_trip_cannot_hide_a_common_ring_as_a_large_r(monkeypatch):
    rows = import_csv(source(["Cc1ccc(F)c(-c2ccccn2)c1", "CCc1ccc(Cl)c(-c2ccccn2)c1"]))
    group = {"core": "c1ccc([*:1])nc1", "assignments": {}, "name": "过小母核"}
    fitted = hierarchy._same_drawing(group, rows, monotonic() + 5, {})
    assert fitted

    def shrink(*args):
        yield "literal", *fitted

    monkeypatch.setattr(hierarchy, "_hypotheses", shrink)
    options, trace = plan(rows)
    assert not options and trace["merge_rejections"]["ring_loss"] == 1


def test_incompatible_stereo_and_symmetric_positions_do_not_merge_even_with_limits():
    stereo = import_csv(source(["Fc1ccc(C(=O)N2CC[C@H](C)CCCOCCCCCC2)cc1",
                                "Clc1ccc(C(=O)N2CC[C@@H](C)CCCOCCCCCC2)cc1"]))
    assert not plan(stereo, limits=True)[0]
    symmetric = import_csv(source([a+"c1ccc("+b+")cc1" for a, b in product(["F", "Cl"], ["I", "Br"])]))
    assert all(o["summary"]["group_count"] > 1 for o in plan(symmetric, limits=True)[0])


def test_missing_or_duplicated_ownership_and_manual_definitions_do_not_enter_the_search():
    rows = import_csv(source(macrocycles()))
    groups = fixed(rows)
    assert not plan(rows, groups[:-1])[0]
    assert not plan(rows, [groups[0], *groups[:-1]])[0]
    assert not plan([rows[0], *rows[:-1]])[0]
    for field, value in (("sub_definitions", [{"site": 1}]), ("partial_evidence", {"s0": {}}),
                         ("combinations", [[]])):
        altered = deepcopy(groups)
        altered[0][field] = value
        assert not plan(rows, altered)[0]


def test_depth_timeout_returns_only_a_complete_audited_level_and_cancel_propagates(monkeypatch):
    rows = import_csv(source(macrocycles()))
    original = hierarchy._edges

    def stop(nodes, deep, deadline):
        assert deep
        if len(nodes) < len(rows):
            raise TimeoutError
        return original(nodes, deep, deadline)

    monkeypatch.setattr(hierarchy, "_edges", stop)
    choices, trace = plan(rows, deep=True)
    assert len(choices) == 1 and trace["merge_limited"]
    check_tree(choices, trace, rows)
    preview = Preview()
    with bind(preview), pytest.raises(PreviewCancelled):
        preview.stopped.set()
        plan(rows, deep=True)


def test_complete_hierarchy_remains_addressable_when_the_last_level_is_also_the_direct_winner():
    rows = import_csv(source(macrocycles()))
    result = propose_total_formula(rows, groups=fixed(rows))
    levels = result["search"]["merge_levels"]
    assert levels[-1]["after"] == 1
    ids = {d["id"] for d in result["designs"]} | {"primary"}
    assert all(level["design_id"] in ids for level in levels)


def test_stale_depth_previews_cannot_move_between_projects_users_or_revisions(project_client):
    client, project = project_client
    csv = source(macrocycles() + ["CCO"])
    uploaded = good(client.post(project+"/imports", files={"file": ("synthetic.csv", csv, "text/csv")}))
    wait_job(client, project, uploaded["job_id"])
    revision, _ = save_rules(client, project, uploaded["batch_id"], fixed(import_csv(csv)))
    route = f"{project}/revisions/{revision}/total-formula"
    job = good(client.post(route))["job_id"]
    result = wait_job(client, project, job)
    assert "_resume" not in result and all("groups" not in d for d in result["designs"])
    levels = result["search"]["merge_levels"]
    assert len(levels) >= 2
    paths = [route+"/designs/"+level["design_id"] for level in levels]
    previews = [good(client.get(path, params={"job_id": job})) for path in paths]
    assert all(not p["blocked"] and p["check"]["verified"] == 7 for p in previews)
    request = {"job_id": job, "preview": previews[0]["preview"]}
    assert client.post(paths[-1], json=request).status_code == 409
    unrelated = good(client.post("/api/projects", json={"name": "不同批次"}))["id"]
    assert client.post(paths[0].replace(project, "/api/projects/"+unrelated), json=request).status_code == 404

    client.app.state.store.add_user("peer", PASSWORD)
    login(client, "peer")
    assert client.get(paths[0], params={"job_id": job}).status_code == 404
    login(client, "reviewer")
    good(client.put(project+"/members", json={"username": "peer", "role": "editor"}))
    login(client, "peer")
    peer = good(client.get(paths[0], params={"job_id": job}))
    assert peer["preview"] != request["preview"]
    assert client.post(paths[0], json=request).status_code == 409
    saved = good(client.post(paths[0], json={**request, "preview": peer["preview"]}))
    new = good(client.get(project+"/revisions/"+saved["revision_id"]))
    assert new["revision"]["parent_id"] == revision
    assert len(new["revision"]["data"]["groups"]) == levels[0]["after"]
    login(client, "reviewer")
    assert client.post(paths[-1], json={"job_id": job, "preview": previews[-1]["preview"]}).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == saved["revision_id"]

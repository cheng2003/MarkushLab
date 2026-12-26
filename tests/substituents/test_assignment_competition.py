"""Synthetic, row-specific guards for redraws, unresolved competitors and split history."""

import pytest

from markush.chemistry import import_csv, normalize_markush_smiles
from markush.formulas.designs.proposals import evaluate
from markush.formulas.variable_attachment import diagram, expand
from markush.revisions.mutations import combo_key
from markush.substituents.matching.uncertainty import competitor_evidence
from markush.substituents.drawing.catalog import assignment_owner, catalog, history_for
from markush.substituents.drawing.ownership import merge_assignments, matching_assignments
from markush.revisions.conflicts import Stage1Conflict
from markush.substituents.matching.linked_positions import apply_position_split
from markush.substituents.review.assignment_trace import input_assignment_trace
from tests.support import stage_01
from tests.support.stage1_drawing import good, setup, start, wait_job
from tests.support.workspace_review import apply, post, save_first

project_client = stage_01.project_client

PREFIX = "NC([*:1])([*:2])C([*:3])([*:4])C([*:5])([*:6])C([*:7])([*:8])"
MAPPED = "NC(F)([F:99])" + "C(F)(F)" * 3
BRIDGE = "NC([*:1])([*:2])C([*:3])C([*:4])([*:5])F"


def csv(data):
    return ("ID,SMILES\n" + "".join(f"{k},{v}\n" for k, v in data.items())).encode()


def records(data):
    return import_csv(csv(data), retain_unspecified=True)


def formula(core):
    return dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)


def trial(group, data):
    return catalog(dict(formula=group, records=records(data), protected=[], history={}))


def read(client, root, head):
    path = root + "/revisions/" + head
    rules = good(client.get(path))["revision"]["data"]
    rows = good(client.get(path + "/workspace/variables"))["rows"]
    return rules, {r["id"]: r for r in rows}


def confirm(client, root, path, head, plan):
    body = dict(expected_head=head, preview_id=plan["preview_id"], confirmed=True)
    result = post(client, path + "/apply", json=body)
    wait_job(client, root, result["job_id"])
    return read(client, root, result["revision_id"])


def site(terms, slot):
    return next(t for t in terms if slot in t["slots"])


@pytest.mark.parametrize("reverse,change", [(False, False), (True, True)])
def test_bridge_redraw_preserves_individual_owners_until_selected(project_client, reverse, change):
    data = {"A": "NC1(Cl)CC(F)(Br)[C@H]1C", "B": "NC1(Cl)CC(F)(Br)[C@@H]1C"}
    cuts = {
        "A": ["Br[*:5]", "C([*:2])[*:4]", "C[*:3]", "Cl[*:1]"],
        "B": ["Br[*:4]", "C[C@H]([*:1])[*:5]", "Cl[*:2]", "[H][*:3]"],
    }
    if reverse:
        data = dict(reversed(data.items()))
    groups = [dict(formula(BRIDGE), name=k, assignments={k: cuts[k]}) for k in data]
    client, root, batch, path = setup(project_client, csv(data))
    head, result = stage_01.save_rules(client, root, batch, groups)
    assert set(result["verified_ids"]) == set(data)
    body, t = start(client, root, path, head, BRIDGE)
    assert t["auto"] == {"B": cuts["B"]}
    _, auto, pending = evaluate(formula(BRIDGE), records(data), constraints={"previous": {"groups": groups}})
    assert set(auto) == {"B"} and cuts["A"] in pending["A"]["options"]
    (family,) = t["families"]
    assert family["ids"] == ["A"]
    old = next(o for o in family["options"] if combo_key(o["assignments"]["A"]) == combo_key(cuts["A"]))
    new = next(o for o in family["options"] if "[H][*:3]" in o["assignments"]["A"])
    assert not old["suggested_ids"]
    delta = new["ownership_changes"]["A"]
    assert site(delta["before"], "R3")["atom_indices"] == [8]
    assert site(delta["before"], "R3")["attachment_atoms"] == [7]
    assert site(delta["after"], "R3")["attachment_atoms"] == [3]
    assert site(delta["after"], "R3")["atom_indices"] == []
    held = post(client, path + "/preview", json=body)["strict"]["drawing_summary"]
    assert next(r for r in held["rows"] if r["id"] == "A")["retained"] == ["A"]
    body["selections"] = [dict(family=family["key"], option=(new if change else old)["key"], ids=["A"])]
    plan = post(client, path + "/preview", json=body)
    assert bool(plan["strict"]["drawing_summary"].get("ownership_changes")) == change
    assert (
        client.post(
            path + "/apply", json=dict(expected_head=head, preview_id=plan["preview_id"], confirmed=False)
        ).status_code
        == 409
    )
    assert good(client.get(root))["project"]["head_id"] == head
    rules, rows = confirm(client, root, path, head, plan)
    assert all(r["rebuilt"] for r in rows.values())
    for record in records(data):
        k = record["id"]
        (traced,) = input_assignment_trace(record, rules)["assignments"]
        r3 = site(traced["terms"], "R3")
        methyl = k == "A" and not change
        assert list(r3["atom_indices"]) == ([8] if methyl else [])
        assert list(r3["attachment_atoms"]) == ([7] if methyl else [3])
        bridge = next(t for t in traced["terms"] if len(t["slots"]) == 2)
        assert sorted(bridge["atom_indices"]) == ([3] if methyl else [7, 8])
        assert sorted(bridge["attachment_atoms"]) == [1, 4]


@pytest.mark.parametrize("reverse", [False, True])
def test_unverified_competing_landing_never_selects_the_remaining_hit(reverse):
    g = formula(PREFIX + "c1ccc([*:9])cc1")
    view = diagram(g)
    targets = [9, 7] if reverse else [7, 9]
    g["positions"] = dict(basis=view["basis"], ends=[dict(site=9, anchor=9, targets=targets)], pairs=[])
    result = trial(g, {"a": MAPPED + "c1ccccc1", "b": MAPPED.replace("[F:99]", "F") + "c1ccccc1"})
    assert not result["auto"] and not result["auto_landing"]
    (issue,) = result["pending"]
    assert (issue["id"], issue["code"]) == ("a", "ownership_pending")
    assert next(c["title"] for c in expand(g, g["positions"]) if c["landing"] == [9]) in issue["reason"]
    all_pending = trial(
        dict(g, positions=dict(g["positions"], ends=[dict(site=9, anchor=9, targets=[9])])),
        {"a": MAPPED + "c1ccccc1"},
    )
    assert all_pending["pending"][0]["code"] == "ownership_pending"
    (family,) = result["families"]
    assert family["ids"] == ["b"] and len(family["options"]) == 2


@pytest.mark.parametrize("reverse", [False, True])
def test_organize_explains_unverified_competition_and_reopens_unassigned(project_client, reverse):
    chain = "N" + "C(F)(Cl)" * 4
    data = {"a": chain + "C12C(O)(C1)C2", "b": chain + "C(F)(Cl)C(F)(Cl)O", "c": "NC"}
    if reverse:
        data = dict(reversed(data.items()))
    groups = []
    for name, k, core in [
        ("hit", "c", "N[*:20]"),
        ("pending", "b", PREFIX + "C([*:9])([*:10])C([*:11])([*:12])O"),
        ("old", "a", "O[*:21]"),
    ]:
        g = formula(core)
        groups.append(dict(g, name=name, assignments=trial(g, {k: data[k]})["auto"]))
    client, root, batch, _ = setup(project_client, csv(data))
    head, _ = stage_01.save_rules(client, root, batch, groups[::-1] if reverse else groups)
    base = root + "/revisions/" + head
    plan = post(client, base + "/workspace/variables/organize", json=dict(group="old", only=False))
    assert not plan["transferred"] and plan["unassigned"] == ["a"]
    issue = plan["pending"]["a"]
    assert issue["code"] == "ownership_pending" and "pending" in issue["reason"]
    assert (
        client.post(
            base + "/changes/apply",
            json=dict(preview_id=plan["preview_id"], choice="strict", confirmed=False),
        ).status_code
        == 409
    )
    assert good(client.get(root))["project"]["head_id"] == head
    rules, rows = read(client, root, apply(client, base, plan))
    assert not rows["a"]["groups"] and rows["a"]["code"] == issue["code"]
    assert issue["reason"] in rows["a"]["reasons"]
    assert rows["b"]["groups"] == ["pending"] and rows["c"]["groups"] == ["hit"]


@pytest.mark.parametrize("retain", [False, True])
def test_unverified_source_survives_reopen_even_when_old_cut_rebuilds(project_client, retain):
    data = {"a": MAPPED + "COCCC#N", "b": MAPPED.replace("[F:99]", "F") + "COCCC#N"}
    client, root, batch, path = setup(project_client, csv(data))
    head = None
    if retain:
        g = formula("N[*:20]")
        head, _ = stage_01.save_rules(
            client, root, batch, [dict(g, name="old", assignments=trial(g, data)["auto"])]
        )
    body, t = start(client, root, path, head, PREFIX + "COCC([*:9])C#N")
    (issue,) = t["pending"]
    assert issue["code"] == "ownership_pending"
    plan = post(client, path + "/preview", json=body)
    _, rows = confirm(client, root, path, head, plan)
    a = rows["a"]
    assert a["rebuilt"] == retain and a["groups"] == (["old"] if retain else [])
    assert a["code"] == issue["code"] and issue["reason"] in a["reasons"]
    assert a["status"] == ("review" if retain else "unassigned")
    assert not a.get("stereo_only") and rows["b"]["status"] == "verified"


def test_recut_history_uses_actual_owner_and_redraw_keeps_lock(project_client):
    client, root = project_client
    initial = save_first(client, root)
    locked = post(client, initial + "/assignment-decisions", json=dict(lines=[3], action="lock"))[
        "revision_id"
    ]
    base = root + "/revisions/" + locked
    req = dict(line=2, slot="R1", group="手绘通式 1")
    options = post(client, base + "/workspace/cuts", json=req)["choices"]
    target = dict(req, scope="proximal", bond=options[0]["bond"])
    fork = apply(client, base, post(client, base + "/workspace/cuts/preview", json=target))
    original, rows = read(client, root, fork)
    assert rows["002"]["locked"]
    base = root + "/revisions/" + fork
    target.update(group=rows["001"]["groups"][0], scope="one", bond=options[1]["bond"])
    changed = apply(client, base, post(client, base + "/workspace/cuts/preview", json=target))
    rules, rows = read(client, root, changed)
    assert rows["002"]["locked"]
    with client.app.state.store.connection() as db:
        before = history_for(db, changed)["001"]["before"]
    path = root + "/batches/" + rules["batch_id"] + "/drawing"
    body, t = start(client, root, path, changed, "[*:1]Oc1ccc(F)cc1")
    assert "002" in t["protected_ids"]
    plan = post(client, path + "/preview", json=body)
    assert before["name"] == target["group"]
    assert before["parts"] == original["groups"][1]["assignments"]["001"]
    undone = merge_assignments(rules, before["formula"], {}, {"001"}, {"001": {"before": before}})
    for key in ("001", "002", "003"):
        assert assignment_owner(undone, key) == assignment_owner(original["groups"], key)
    final, rows = confirm(client, root, path, changed, plan)
    assert rows["002"]["locked"] and rows["002"]["groups"] == ["手绘通式 1"]
    assert assignment_owner(final["groups"], "002") == assignment_owner(original["groups"], "002")


def test_true_duplicate_and_legacy_conflict_cannot_be_used_for_undo():
    g = dict(formula("F[*:1]"), name="G", assignments={"a": ["C[*:1]"]})
    conflict = assignment_owner([g, dict(g, name="other")], "a")
    assert conflict == {"conflict": True}
    history = {"a": {"before": conflict}}
    assert assignment_owner([g], "absent") is None
    assert merge_assignments({"groups": [g]}, formula(g["core"]), {}, set(), history) == [g]
    with pytest.raises(Stage1Conflict):
        merge_assignments({"groups": [g]}, formula(g["core"]), {}, {"a"}, history)


@pytest.mark.parametrize("reverse", [False, True])
def test_tied_axis_requires_a_cut_for_each_spelling_and_input_order(project_client, reverse):
    data = {"a": "FC(O)N", "b": "FC(N)O"}
    if reverse:
        data = dict(reversed(data.items()))
    client, root, batch, _ = setup(project_client, csv(data))
    g = formula("F[*:1][*:2]")
    assignments = {k: ["R1=NC([*:1])[*:3]", "R2=O[*:3]"] for k in data}
    head, _ = stage_01.save_rules(client, root, batch, [dict(g, name="G", assignments=assignments)])
    path = root + "/revisions/" + head + "/linked-r-splits"
    for a, b in [("O", "O"), ("O", "N"), ("N", "O")]:
        raw = {k: ["[*:1]C(O)N" if dict(a=a, b=b)[k] == "O" else "[*:1]C(N)O"] for k in data}
        result = post(client, path, json=dict(group="G", strategy="two_unit_exact", assignments=raw))
        assert not result["assignments"] and {p["id"] for p in result["pending"]} == set(data)
        for pending in result["pending_groups"]:
            assert {c["far"] for c in pending["cuts"]} == {"O[*:3]", "N[*:3]"}
        cut = next(c for c in result["pending_groups"][0]["cuts"] if c["far"] == "N[*:3]")
        selected = post(
            client, path, json=dict(group="G", review_cut=[cut["near"], cut["far"]], assignments=raw)
        )
        assert set(selected["assignments"]) == set(data)
    saved, _ = stage_01.save_rules(
        client, root, batch, [dict(g, name="G", assignments=selected["assignments"])], head, confirm=True
    )
    rules, _ = read(client, root, saved)
    for r in records(data):
        terms = input_assignment_trace(r, rules)["assignments"][0]["terms"]
        assert list(site(terms, "R2")["atom_indices"]) == ([3] if r["id"] == "a" else [2])


def test_isotopes_are_not_equal_and_proven_equivalent_branches_remain_usable():
    g = dict(formula("F[*:1][*:2]"), assignments={"a": ["[*:1]C(O)[18OH]"], "b": ["[*:1]C(O)O"]})
    result = apply_position_split(g, records({"a": "FC(O)[18OH]", "b": "FC(O)O"}), "two_unit_exact")
    assert set(result["assignments"]) == {"b"}
    assert [p["id"] for p in result["pending"]] == ["a"]


def test_unresolved_old_owner_does_not_collapse_a_bridge_and_orders_are_stable():
    data = records({"A": "NC1(Cl)CC(F)(Br)[C@H]1C"})
    g = formula(BRIDGE)
    owners = [dict(g, name=n, assignments={"A": ["C[*:3]"]}) for n in ("one", "two")]
    for order in (owners, owners[::-1]):
        assert matching_assignments(g, order, {}) == {"A": None}
        _, auto, pending = evaluate(g, data, constraints={"previous": {"groups": order}})
        assert not auto and len(pending["A"]["options"]) == 8
    item = dict(code="ownership_pending", reason="来源待核")
    issues = [("R9 → 7", item), ("R9 → 9", item)]
    assert (
        competitor_evidence(issues)
        == competitor_evidence(issues[::-1])
        == dict(code="ownership_pending", reason="R9 → 7 · 来源待核；R9 → 9 · 来源待核")
    )


def test_tied_axis_cannot_be_counted_as_exactly_two_units_before_a_fork(monkeypatch):
    from markush import linked_r_batch

    def unexpected(*args, **kwargs):
        pytest.fail("Unresolved axis must stay local")

    monkeypatch.setattr(linked_r_batch, "_call_ai_for_multi_unit_cuts", unexpected)
    group = dict(formula("F[*:1][*:2]"), assignments={"x": ["[*:1]OC(O)N"], "y": ["[*:1]OC(N)O"]})
    rows = records({"x": "FOC(O)N", "y": "FOC(N)O"})
    for strategy in ("before_last_unit", "two_unit_exact"):
        result = apply_position_split(group, rows, strategy)
        assert not result["assignments"] and len(result["pending"]) == 2
    local = linked_r_batch.ai_split_linked_r(group, rows)
    assert not local["assignments"] and {r["id"] for r in local["pending"]} == {"x", "y"}
    assert set(apply_position_split(group, rows, "after_unit_1")["assignments"]) == {"x", "y"}


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_competitors_keep_all_locations_and_group_reasons(project_client, monkeypatch, reverse):
    from markush.substituents.matching.position_matching import _collect
    from markush.substituents.drawing import catalog as drawing

    data = {"a": "NC(F)(Cl)O", "n": "NC", "f": "FC", "cl": "ClC", "br": "BrC"}
    names = {"Br": "drawing_blocked", "F": "ownership_pending", "Cl": "calculation_failed"}
    groups = [dict(name=atom, core=atom + "[*:1]", assignments={atom.lower(): ["C[*:1]"]}) for atom in names]
    groups.append(dict(name="old", core="O[*:2]", assignments={"a": ["NC(F)(Cl)[*:2]"]}))
    groups.append(dict(name="hit", core="N[*:3]", assignments={"n": ["C[*:3]"]}))
    if reverse:
        groups.reverse()
    client, root, batch, _ = setup(project_client, csv(data))
    head, _ = stage_01.save_rules(client, root, batch, groups)
    actual = drawing.catalog

    def synthetic(payload, **kwargs):
        core = payload["formula"]["core"]
        atom = core.split("[")[0]
        if atom not in names:
            return actual(payload, **kwargs)
        code = names[atom]
        return dict(auto={}, families=[], position_choices=[], pending=[dict(id="a", code=code, reason=code)])

    monkeypatch.setattr(drawing, "catalog", synthetic)
    cases = {
        g["name"]: dict(core=g["core"], title=g["name"], landing=[1]) for g in groups if g["name"] in names
    }
    _, failures, _ = _collect(
        dict(formula=dict(formula("F[*:1]"), positions={})), records({"a": data["a"]}), cases
    )
    assert failures["a"]["code"] == "ownership_pending"
    assert failures["a"]["reason"] == "Br · drawing_blocked；Cl · calculation_failed；F · ownership_pending"
    base = root + "/revisions/" + head
    plan = post(client, base + "/workspace/variables/organize", json=dict(group="old", only=False))
    issue = plan["pending"]["a"]
    assert issue["code"] == "ownership_pending"
    assert (
        issue["reason"]
        == "通式「Br」 · drawing_blocked；通式「Cl」 · calculation_failed；通式「F」 · ownership_pending"
    )
    assert not plan["transferred"]
    _, rows = read(client, root, apply(client, base, plan))
    assert issue["reason"] in rows["a"]["reasons"] and rows["a"]["code"] == issue["code"]


def test_retained_issue_follows_reassessment_title_and_restore_until_assignment_changes(
    project_client, monkeypatch
):
    from markush.revisions import assessments

    data = {"a": MAPPED + "COCCC#N", "b": MAPPED.replace("[F:99]", "F") + "COCCC#N"}
    client, root, batch, path = setup(project_client, csv(data))
    g = formula("N[*:20]")
    head, _ = stage_01.save_rules(
        client, root, batch, [dict(g, name="old", assignments=trial(g, data)["auto"])]
    )
    body, t = start(client, root, path, head, PREFIX + "COCC([*:9])C#N")
    plan = post(client, path + "/preview", json=body)
    rules, rows = confirm(client, root, path, head, plan)
    origin = good(client.get(root))["project"]["head_id"]
    reason = t["pending"][0]["reason"]

    def still_pending(rows):
        assert rows["a"]["status"] == "review" and rows["a"]["code"] == "ownership_pending"
        assert rows["a"]["groups"] == ["old"] and reason in rows["a"]["reasons"]
        assert rows["b"]["status"] == "verified" and not rows["a"].get("stereo_only")

    still_pending(rows)
    with monkeypatch.context() as patch:
        patch.setattr(assessments.policy, "current_validation", lambda *_: False)
        still_pending(read(client, root, origin)[1])

    def saved(response):
        wait_job(client, root, response["job_id"])
        return response["revision_id"]

    title = saved(post(client, root + "/revisions", json=dict(rules, title="仅改标题", parent_id=origin)))
    still_pending(read(client, root, title)[1])
    restored = saved(post(client, root + "/revisions/" + origin + "/restore?expected_head=" + title))
    still_pending(read(client, root, restored)[1])
    next_body, _ = start(client, root, path, restored, "N[*:7]")
    _, changed = confirm(client, root, path, restored, post(client, path + "/preview", json=next_body))
    assert changed["a"]["groups"] != ["old"] and changed["a"]["code"] is None
    assert reason not in changed["a"]["reasons"]
    latest = good(client.get(root))["project"]["head_id"]
    restored = saved(post(client, root + "/revisions/" + title + "/restore?expected_head=" + latest))
    still_pending(read(client, root, restored)[1])


def test_reselecting_the_same_cut_does_not_clear_another_drawings_pending_source(project_client):
    data = {"a": MAPPED + "COCCC#N", "b": MAPPED.replace("[F:99]", "F") + "COCCC#N"}
    client, root, batch, path = setup(project_client, csv(data))
    g = formula("N[*:20]CO[*:21][*:22]")
    cuts = trial(g, data)["families"][0]["options"][0]["assignments"]
    head, _ = stage_01.save_rules(client, root, batch, [dict(g, name="old", assignments=cuts)])
    body, t = start(client, root, path, head, PREFIX + "COCC([*:9])C#N")
    _, rows = confirm(client, root, path, head, post(client, path + "/preview", json=body))
    assert rows["a"]["code"] == "ownership_pending"
    origin = good(client.get(root))["project"]["head_id"]
    new, t = start(client, root, path, origin, g["core"])
    family = next(f for f in t["families"] if "a" in f["ids"])
    option = next(o for o in family["options"] if combo_key(o["assignments"]["a"]) == combo_key(cuts["a"]))
    new["selections"] = [dict(family=family["key"], option=option["key"], ids=["a"])]
    saved, after = confirm(client, root, path, origin, post(client, path + "/preview", json=new))
    assert combo_key(assignment_owner(saved["groups"], "a")["parts"]) == combo_key(cuts["a"])
    assert after["a"]["code"] == rows["a"]["code"] and after["a"]["reasons"] == rows["a"]["reasons"]

    assert after["a"]["status"] == "review"

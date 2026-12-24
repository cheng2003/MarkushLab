"""Real cut boundaries must survive local renumbering, including saved orientations."""
from copy import deepcopy

import pytest

from markush.chemistry import import_csv, molecule, normalize_markush_smiles, rebuild
from markush.drawing_diagnostics import DrawingTrace
from markush.drawing_scratch import job_payload
from markush.site_equivalence import collapse, exchange_targets
from markush.stage1_candidates import solve_rows
from markush.stage1_drawing import catalog, drawing_key
from markush.stage1_mutations import combo_key
from markush.workspace_proposals import evaluate
from tests.support.review_examples import series, table
from tests.support.drawing_review_probes import allocations, reverse
from tests.support.drawing_batch import request as batch_request, terms as selected_terms
from tests.support.workspace_review import apply, save_first
from tests.support.workspace_v2 import lab, post, upload, wait


TWO = "NC([*:4])([*:5])C([*:6])([*:7])C#N"
EXAMPLE = "NC(F)(Cl)C(C)(CC)C#N"


def packet(core, values):
    rows = import_csv(table(values).encode(), retain_unspecified=True)
    group = dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)
    return job_payload(group, None, False, "", rows, dict(history={}, protected=[]))


def pin(group, port):
    atom = next(a for a in molecule(group["core"]).GetAtoms() if a.GetAtomMapNum() == port)
    return dict(core=group["core"], atoms=[atom.GetIdx()])


def options_map(trial):
    return {k: {combo_key(parts) for parts in v} for k, v in allocations(trial).items()}


def compare_both(p):
    group, records = p["formula"], p["records"]
    trace = DrawingTrace(p)
    trial = catalog(p, trace=trace)
    report = trace.finish(trial)
    summary, auto, pending = evaluate(group, records, pins=p.get("pins"))
    other = {k: {combo_key(v)} for k, v in auto.items()}
    other.update({k: {combo_key(v) for v in issue["options"]} for k, issue in pending.items() if issue["options"]})
    assert other == options_map(trial)
    assert set(summary["verified"]) == set(other)
    for row in records:
        for parts in other.get(row["id"], ()):
            assert rebuild(group["core"], list(parts), input_key=row["key"]) == row["key"]
    return trial, report


def cuts(parts):
    return tuple(sorted(t for t in parts if t.startswith(("R1=", "R2=", "R20=", "R21="))))


def test_remote_stereo_keeps_each_real_cut_and_marks_only_two_differing_sites():
    core, values = series("remote")
    values.extend(["NC(C)(CC)c1cc(O/C=C/C)ccc1Cl", "NC(C)(CC)c1cc(O/C=C\\C)ccc1Cl"])
    expected = [2, 3, 3, 3, 2, 2, 2, 2]
    p = packet(core, values)
    trial, report = compare_both(p)
    assert not trial["auto"] and not trial["pending"]
    assert [r["stages"][0]["count"] for r in report["rows"]] == [2*n for n in expected]
    assert [r["stages"][-1]["count"] for r in report["rows"]] == expected
    _, raw = solve_rows(p["formula"], p["records"])
    for row in report["rows"]:
        key = row["id"]
        assert row["stages"][1]["changed_sites"] == ["R4", "R5"]
        retained = options_map(trial)[key]
        assert {cuts(v) for v in retained} == {cuts(v) for v in raw[key]["options"]}
        assert all({"C[*:4]", "CC[*:5]"} <= set(v) for v in retained)
    assert options_map(catalog(packet(core, [reverse(v) for v in values]))) == options_map(trial)
    assert options_map(catalog(dict(p, records=p["records"][::-1]))) == options_map(trial)
    assert options_map(trial)["007"].isdisjoint(options_map(trial)["008"])


@pytest.mark.parametrize("case", ["pin", "definition", "named", "alignment", "combinations"])
def test_only_the_restricted_pair_remains_manual(case):
    core = TWO + (" |$;;R4a;;;;;;$|" if case == "named" else "")
    p = packet(core, ["NC(N)(CC)C(C)(F)C#N" if case == "alignment" else EXAMPLE])
    g = p["formula"]
    if case == "pin":
        p["pins"] = [pin(g, 4)]
    if case == "definition":
        g["sub_definitions"] = [dict(site=4)]
    if case == "combinations":
        _, pending = solve_rows(g, p["records"])
        g["combinations"] = [v for v in pending["001"]["options"] if "Cl[*:4]" in v]
    trial, _ = compare_both(p)
    assert not trial["auto"] and len(trial["families"]) == 1
    family, = trial["families"]
    assert len(family["options"]) == 2
    first, second = allocations(trial)["001"]
    assert {v for v in first if v.endswith(("[*:6]", "[*:7]"))} == {
        v for v in second if v.endswith(("[*:6]", "[*:7]"))}
    assert all(v.endswith(("[*:4]", "[*:5]")) for v in set(first) ^ set(second))
    if case == "alignment":
        assert len(family["alignments"]["001"]) == 2
        assert "对齐" in family["reason"]
    else:
        word = {"pin": "锁定", "definition": "定义", "named": "定义", "combinations": "组合"}[case]
        assert word in family["reason"] and "R4" in family["reason"] and "R5" in family["reason"]
        assert "R6" not in family["reason"] and "R7" not in family["reason"]


def test_joint_bridge_common_terms_survive_only_when_each_option_contains_them():
    p = packet(*series("bridge"))
    trial, report = compare_both(p)
    assert trial["auto_ids"] == ["001", "002", "003", "004"]
    assert [x["stages"][0]["count"] for x in report["rows"]] == [2, 2, 4, 4]
    for key, parts in trial["auto"].items():
        assert {"Cl[*:4]", "F[*:5]"} <= set(parts)
        assert ("C[*:7]" if int(key) < 3 else "CC[*:7]") in parts
        assert any(v.startswith("R13=" + ("O" if int(key) % 2 else "S")) for v in parts)
    auto, pending = solve_rows(p["formula"], p["records"][:1])
    item = pending["001"]
    item["unsplit"].append("F[*:4]")
    before = deepcopy(item)
    assert not collapse(p["formula"], p["records"][:1], auto, pending)
    assert before == item and not auto


@pytest.mark.parametrize("name", ["5", "6", "7"])
@pytest.mark.parametrize("shape", ["simple", "linked", "bridge"])
def test_factor_before_product_keeps_real_cuts_and_all_endpoint_ids(name, shape):
    core, (value,) = series(name)
    if shape == "linked":
        core = core[:-3] + "c1cc([*:20][*:21])ccc1Cl"
        value = value[:-3] + "c1cc(OCC)ccc1Cl"
    if shape == "bridge":
        core = core[:-3] + "C1CC[*:25]CC1"
        value = value[:-3] + "C1CCOCC1"
    p = packet(core, [value, reverse(value)])
    t, report = compare_both(p)
    assert not t["pending"]
    for row in report["rows"]:
        assert len(row["factored_sites"]) == 2 * int(name)
        assert row["stages"][0]["count"] == (2 if shape == "linked" else 1)
    assert options_map(t)["001"] == options_map(t)["002"]
    for parts in allocations(t)["001"]:
        for i in range(int(name)):
            assert f"Cl[*:{2*i+1}]" in parts and f"F[*:{2*i+2}]" in parts
        if shape == "bridge":
            assert any(x.startswith("R25=O") for x in parts)
    if shape == "linked":
        assert not t["auto"] and len({cuts(v) for v in allocations(t)["001"]}) == 2
    else:
        assert t["auto_ids"] == ["001", "002"]


def test_seven_pairs_restricted_port_and_incomplete_search_are_not_auto():
    p = packet(*series("7"))
    p["pins"] = [pin(p["formula"], 1)]
    trial, report = compare_both(p)
    assert not trial["auto"] and len(allocations(trial)["001"]) == 2
    assert report["rows"][0]["factored_sites"] == list(range(3, 15))
    unproved = catalog(dict(p, pins=[pin(p["formula"], n) for n in range(1, 15, 2)]))
    assert not unproved["auto"] and not unproved["families"]
    assert unproved["pending"][0]["code"] == "search_limited"


@pytest.mark.parametrize("label,expected", [("Z2;Z10", 8), ("B;A", 3)])
def test_alias_numeric_or_formula_order(label, expected):
    p = packet("NC([*:8])([*:3])O |$;;" + label + ";$|", ["NC(C)(CC)O", "NC(C)O"])
    trial, _ = compare_both(p)
    assert f"C[*:{expected}]" in trial["auto"]["001"]
    assert f"[H][*:{expected}]" in trial["auto"]["002"]


def test_seven_pairs_manual_swap_restore_and_rematch(lab):
    client, root, _ = lab
    core, values = series("7")
    path = save_first(client, root, table(values), core)

    def read(base):
        return client.get(base + "/workspace/variables").json()["rows"][0]

    original = read(path)
    assert len(original["swaps"]) == 7
    args = dict(group=original["groups"][0], line=2, operation="swap", pair=[11, 12])
    change = post(client, path + "/workspace/assignments/row-preview", json=args)
    changed = root + "/revisions/" + apply(client, path, change)
    current = read(changed)
    assert current["restores"] == [[11, 12]] and current["rebuilt"]
    for i in range(1, 15):
        j = {11: 12, 12: 11}.get(i, i)
        assert current["cells"][f"0/R{i}"][0]["atoms"] == original["cells"][f"0/R{j}"][0]["atoms"]
    state = client.get(root + "/workspace").json()
    url = root + "/batches/" + state["batch"]["id"] + "/drawing"
    job = post(client, url, json=dict(core=core, expected_head=changed.split("/")[-1]))["job_id"]
    reopened = wait(client, root + "/jobs/" + job)
    assert not reopened["pending"]
    assert "F[*:11]" in allocations(reopened)["001"][0]
    restore = post(client, changed + "/workspace/assignments/row-preview", json=args)
    restored = read(root + "/revisions/" + apply(client, changed, restore))
    assert restored["rebuilt"] and not restored.get("restores")
    assert restored["cells"] == original["cells"]


def test_history_never_rewrites_or_loses_a_real_cut():
    core, values = series("remote")
    p = packet(core, [values[4]])
    raw = solve_rows(p["formula"], p["records"])[1]["001"]["options"]
    original = next(parts for parts in raw if "CC[*:4]" in parts)
    lesson = dict(drawing=drawing_key(p["formula"]), chosen=list(combo_key(original)))
    p.update(history={"001": lesson}, matching_assignments={"001": original}, expected_head="saved")
    trial, _ = compare_both(dict(p, history={}, expected_head=None, matching_assignments={}))
    assert len(allocations(trial)["001"]) == 2
    restored = catalog(p)
    assert restored["undoable_ids"] == ["001"]
    assert len(allocations(restored)["001"]) == 2
    selected, = [o["assignments"]["001"] for f in restored["families"]
                 for o in f["options"] if o["suggested_ids"]]
    assert combo_key(selected) == combo_key(original)
    assert all("CC[*:4]" in parts for parts in allocations(restored)["001"])
    assert not catalog(dict(p, protected=["001"]))["auto"]


def test_batch_cut_keeps_atom_ownership_after_save_and_redraw(lab):
    client, root, _ = lab
    core, values = series("remote")
    batch = upload(client, root, table(values)).json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"

    def draw(head):
        job = post(client, path, json=dict(core=core, expected_head=head))["job_id"]
        return dict(job_id=job, expected_head=head), wait(client, root + "/jobs/" + job)

    body, trial = draw(None)
    plan = next(p for p in trial["batch_cuts"]["plans"] if "第一段归 R1" in p["title"])
    expected = selected_terms(trial, plan)
    assert len(expected) == len(values)
    preview = post(client, path + "/preview", json={**body, **batch_request(trial, plan)})
    assert not preview["strict"]["lost"] and not preview["strict"].get("blocked_reasons")
    head = post(client, path + "/apply", json=dict(expected_head=None, preview_id=preview["preview_id"],
                                                  confirmed=True))["revision_id"]
    rows = client.get(root + "/revisions/" + head + "/workspace/variables").json()["rows"]
    assert len(rows) == len(values)
    for row in rows:
        assert row["rebuilt"]
        assert row["cells"]["0/R4"][0]["atoms"] == [2]
        assert row["cells"]["0/R5"][0]["atoms"] == [3, 4]
        # On C(O)F the first cut takes O off the branched carbon.
        near, far = {"001": ([8], [9, 10]), "005": ([8, 10], [9]),
                     "006": ([8, 10], [9])}.get(row["id"], ([8], [9, 10, 11]))
        assert row["cells"]["0/R1"][0]["atoms"] == near
        assert row["cells"]["0/R2"][0]["atoms"] == far
    _, again = draw(head)
    assert set(again["previous_batch_ids"]) == set(again["undoable_ids"]) == expected.keys()
    assert not again["pending"] and not again["auto"]
    assert options_map(again) == options_map(trial)
    selected = {key: combo_key(o["assignments"][key]) for f in again["families"]
                for o in f["options"] for key in o["suggested_ids"]}
    assert selected == {k: combo_key(v) for k, v in expected.items()}


def many_with_tail():
    core, (value,) = series("7")
    return packet(core[:-3] + "c1cc([*:20][*:21])ccc1Cl", [value[:-3] + "c1cc(OCC)ccc1Cl"])


def test_seven_pairs_supplemental_direct_and_terminal_h_can_be_reopened_and_swapped():
    p = many_with_tail()
    original = catalog(p)
    direct = catalog(dict(p, check_cut_preference=True))
    regular = options_map(original)["001"]
    extras = options_map(direct)["001"] - regular
    assert len(regular) == len(extras) == 2
    assert len({cuts(o) for o in options_map(direct)["001"]}) == 4
    assert any("R21=[H]" in str(cuts(o)) for o in extras)
    assert any("R20=[*:15][*:20]" in cuts(o) for o in extras)
    for saved in extras:
        history = {"001": dict(drawing=drawing_key(p["formula"]), chosen=list(saved))}
        payload = dict(p, history=history, expected_head="saved", matching_assignments={"001": saved})
        reopened = catalog(payload)
        assert not reopened["pending"] and not reopened["auto"]
        assert reopened["undoable_ids"] == ["001"] and options_map(reopened)["001"] == regular | {saved}
        target = exchange_targets(p["formula"], saved)[11, 12]
        swapping = catalog(payload, keep_equivalent_choices=True, swap_pair=[11, 12])
        assert {saved, target} <= options_map(swapping)["001"]
        assert cuts(saved) == cuts(target)
        invalid = [v if not v.startswith("R21=") else "R21=Br[*:15]" for v in saved]
        history["001"]["chosen"] = list(combo_key(invalid))
        unresolved = catalog(payload)
        assert not unresolved["auto"] and not unresolved["undoable_ids"]
        assert unresolved["pending"][0]["code"] == "prior_unresolved"


def test_projection_failure_keeps_the_candidates_and_private_diagnostics(monkeypatch):
    def fail(*args):
        raise RuntimeError("raw-molecule-private")

    p = packet(*series("remote"))
    monkeypatch.setattr("markush.site_equivalence._projected", fail)
    trace = DrawingTrace(p)
    trial = catalog(p, trace=trace)
    report = trace.finish(trial)
    assert all(r["stages"][1]["count"] == r["stages"][0]["count"] for r in report["rows"])
    assert not trial["auto"] and "raw-molecule-private" not in str((trial, report))
    assert all(dict(stage="equivalence", function="_projected", type="RuntimeError") in r["errors"]
               for r in report["rows"])


def test_optional_recut_failure_has_diagnostics_and_never_selects_partial_result(monkeypatch):
    def fail(*args):
        raise RuntimeError("private-cut-input")

    p = dict(many_with_tail(), check_cut_preference=True)
    monkeypatch.setattr("markush.drawing_alternatives._tails", fail)
    trace = DrawingTrace(p)
    trial = catalog(p, trace=trace)
    report = trace.finish(trial)
    assert not trial["auto"] and len(options_map(trial)["001"]) == 2
    assert report["rows"][0]["errors"] == [dict(stage="cut_review", function="_tails", type="RuntimeError")]
    assert "private-cut-input" not in str((trial, report))


@pytest.mark.parametrize("pairs", [2, 7])
def test_specified_center_keeps_opposite_assignments_and_refuses_missing_stereo(pairs):
    core, values = series("7") if pairs == 7 else (TWO, [EXAMPLE])
    first, second = (1, 2) if pairs == 7 else (4, 5)
    value, = values
    p = packet(core.replace("NC(", "N[C@](", 1),
               [value.replace("NC(", "N[C@](", 1), value.replace("NC(", "N[C@@](", 1), value])
    trial, _ = compare_both(p)
    assert trial["auto_ids"] == ["001", "002"] and not trial["families"]
    assert trial["pending"][0]["id"] == "003"
    positive, negative = trial["auto"]["001"], trial["auto"]["002"]
    assert {f"F[*:{first}]", f"Cl[*:{second}]"} <= set(positive)
    assert {f"F[*:{second}]", f"Cl[*:{first}]"} <= set(negative)
    assert len(set(positive) - set(negative)) == 2


def test_cartesian_oracle_for_hydrogen_deuterium_and_mixed_branch_sizes():
    core, _ = series("5")
    values = ["NC(F)(Cl)C(C)(CC)C([2H])C(O)(N)C(CCC)C#N",
              "NC(F)(Cl)C(C)(CC)C([2H])C(O)(N)C([13CH3])C#N"]
    p = packet(core, values)
    _, raw = solve_rows(p["formula"], p["records"])
    trial, report = compare_both(p)
    for row in report["rows"]:
        key = row["id"]
        assert len(raw[key]["options"]) == 32
        actual = trial["auto"][key]
        assert {"Cl[*:1]", "F[*:2]", "C[*:3]", "CC[*:4]", "[H][*:5]", "[2H][*:6]",
                "N[*:7]", "O[*:8]", "[H][*:9]"} <= set(actual)
        assert combo_key(actual) in {combo_key(o) for o in raw[key]["options"]}
    assert "[13CH3][*:10]" in trial["auto"]["002"]


def test_restricted_combinations_only_factor_independently_closed_pairs():
    from itertools import product

    p = packet(*series("7"))
    g = p["formula"]
    # A full joint restriction: R1/R2 has only one allowed orientation, while
    # each other pair can be exchanged independently of every other value.
    g["combinations"] = [
        [f"{atom}[*:{2*i+j}]" for i, order in enumerate((False, *orders))
         for j, atom in enumerate(("Cl", "F") if order else ("F", "Cl"), 1)]
        for orders in product((False, True), repeat=6)]
    trial, report = compare_both(p)
    assert report["rows"][0]["factored_sites"] == list(range(3, 15))
    assert len(allocations(trial)["001"]) == 2 and not trial["auto"]
    assert "组合" in trial["families"][0]["reason"]
    # Restrict paired swaps to the same orientation across all seven anchors.
    # Being able to exchange everything at once cannot justify seven local swaps.
    g["combinations"] = [g["combinations"][0], [
        f"{atom}[*:{i}]" for i, atom in enumerate(["Cl", "F"] * 7, 1)]]
    trial = catalog(p)
    assert not trial["auto"] and trial["pending"][0]["code"] == "search_limited"


def test_explicit_supplement_review_never_revives_free_pairs_or_loses_a_cut():
    p = packet(*series("remote"))
    regular = options_map(catalog(p))
    expanded = catalog(dict(p, check_cut_preference=True))
    assert not expanded["auto"] and not expanded["pending"]
    for key, options in options_map(expanded).items():
        assert regular[key] < options
        assert len(options) == len(regular[key]) + 2
        assert len({cuts(option) for option in options}) == len(options)
        assert all({"C[*:4]", "CC[*:5]"} <= set(v) for v in options)
    # A different assignment at a bound position cannot authorize a common tail.
    p["pins"] = [pin(p["formula"], 4)]
    assert options_map(catalog(p)) == options_map(catalog(dict(p, check_cut_preference=True)))


@pytest.mark.parametrize("error,expected", [(False, "ownership_pending"), (True, "calculation_failed")])
def test_early_ordering_does_not_bypass_source_projection(monkeypatch, error, expected):
    def incomplete(*args):
        if error:
            raise RuntimeError("sensitive-structure")
        return False

    monkeypatch.setattr("markush.port_search._projected", incomplete)
    p = packet(*series("7"))
    trace = DrawingTrace(p)
    trial = catalog(p, trace=trace)
    report = trace.finish(trial)
    assert not trial["auto"] and not trial["families"] and trial["pending"][0]["code"] == expected
    assert report["rows"][0]["stages"][0]["reason"] == expected
    assert "原归属" not in trial["pending"][0]["reason"]
    assert "sensitive-structure" not in str((trial, report))
    if error:
        assert report["rows"][0]["errors"] == [dict(stage="candidates", function="_projected", type="RuntimeError")]

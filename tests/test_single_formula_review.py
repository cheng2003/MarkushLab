"""Finite reconstruction, ambiguity, and continuation are independent facts."""
from copy import deepcopy

import pytest

from markush.chemistry import import_csv, rebuild
from markush.formula_design import check_ownership
from markush.site_equivalence import collapse, free_permutations
from markush.stage1_candidates import solve_rows
from markush.stage1_drawing import catalog, drawing_key
from markush.stage1_mutations import combo_key
from markush.total_formula import propose_total_formula
from markush.workspace_design import compare_designs, rank_option, search_budget
from markush.workspace_proposals import evaluate
from test_workspace_v2 import lab, post, upload, wait


def samples(*molecules):
    data = "ID,SMILES\n" + "".join(f"a{i},{sm}\n" for i, sm in enumerate(molecules))
    return import_csv(data.encode(), retain_unspecified=True)


@pytest.mark.parametrize("core,smiles,options", [
    ("NC([*:4])([*:9])O", "NC(F)(Cl)O", 2),
    ("OC([*:5])([*:7])[*:9]", "OC(F)(Cl)Br", 6),
    ("C1CC([*:1])([*:2])C1", "FC1(Cl)CCC1", 2),
    ("N([*:2])([*:3])CC([*:5])[*:6]", "FN(Cl)CC(Br)I", 4),
])
def test_free_port_permutations_rebuild_and_do_not_depend_on_hit_order(core, smiles, options):
    group, rows = dict(core=core), samples(smiles)
    auto, pending = solve_rows(group, rows)
    assert not auto and len(pending["a0"]["options"]) == options
    candidates = list(reversed(pending["a0"]["options"]))
    pending["a0"]["options"] = candidates
    assert collapse(group, rows, auto, pending) == ["a0"]
    assert not pending and rebuild(core, auto["a0"]) == rows[0]["key"]
    summary, chosen, _ = evaluate(group, rows)
    assert summary["verified"] == summary["equivalent"] == ["a0"]
    assert combo_key(chosen["a0"]) == combo_key(auto["a0"])
    for option in candidates:
        original = dict(group, name="free sites", assignments={"a0": option})
        alignment = dict(status="consistent", unassessed_ids=[], review_ids=[])
        assert check_ownership(rows, original, alignment)["status"] == "consistent"


@pytest.mark.parametrize("condition", [
    {"pins": [{"label": "fixed"}]}, {"protected": ["a0"]},
    {"history": {"a0": {"drawing": drawing_key(dict(core="NC([*:2])([*:8])O")), "chosen": ["protected"]}}},
])
def test_manual_context_does_not_gain_automatic_choices(condition):
    group = dict(core="NC([*:2])([*:8])O")
    rows = samples("NC(F)(Cl)O")
    payload = dict(formula=group, records=rows, protected=[], history={})
    assert catalog(payload)["auto_ids"] == ["a0"]
    assert not catalog({**payload, **condition})["auto_ids"]


def test_negative_controls_are_not_inferred_from_a_successful_rebuild():
    group = dict(core="[*:1]c1ccc([*:2])cc1")
    rows = samples("Fc1ccc(Cl)cc1", "CC")
    evidence, auto, _ = evaluate(group, rows)
    assert not auto and evidence["ambiguous"] == evidence["verified"] == ["a0"]
    assert evidence["unresolved"][0]["id"] == "a1"
    assert not free_permutations(dict(core="N[C@]([*:1])([*:2])O"))
    assert not free_permutations(dict(core="NC([*:1])([*:2])O", combinations=[]))
    assert not free_permutations(dict(core="NC([*:1])([*:2])O", sub_definitions={"R1": {}}))
    assert not free_permutations(dict(core="NC([*:1])([*:2])O |$;;环A;;$|"))
    assert not free_permutations(dict(core="NC([*:1])([*:2])O |$;;R3a;;$|"))
    # The drawing leaves the centre unspecified. Only the R labels change.
    group = dict(core="NC([*:1])([*:2])O")
    rows = samples("N[C@](F)(Cl)O")
    stereo, auto, waiting = evaluate(group, rows)
    assert stereo["equivalent"] == ["a0"] and not stereo["ambiguous"] and not waiting
    assert rebuild(group["core"], auto["a0"], input_key=rows[0]["key"]) == rows[0]["key"]
    for parts in solve_rows(group, rows)[1]["a0"]["options"]:
        assert rebuild(group["core"], parts, input_key=rows[0]["key"]) == rows[0]["key"]
    conflict, auto, _ = evaluate(dict(core="N[C@](F)([*:2])O"), samples("N[C@@](F)(Cl)O"))
    assert not auto and not conflict["verified"] and conflict["unresolved"]


def test_incomplete_and_truncated_rows_never_collapse_or_gain_evidence(monkeypatch):
    group = dict(core="NC([*:1])([*:2])O")
    rows = samples("NC(F)(Cl)O")
    auto, pending = solve_rows(group, rows)
    pending["a0"]["candidates_truncated"] = True
    assert not collapse(group, rows, auto, pending)
    assert len(pending["a0"]["options"]) == 2
    monkeypatch.setattr("markush.workspace_proposals.solve_rows", lambda *a: (
        {}, {"a0": dict(code="ambiguous_assignment", options=[])}))
    evidence, _, _ = evaluate(group, rows)
    assert not evidence["verified"] and evidence["ambiguous"] == ["a0"]


def test_whole_candidate_survives_even_with_no_unique_cut(monkeypatch):
    from markush import workspace_design as design
    rows = samples("Fc1ccc(Cl)cc1", "Brc1ccc(I)cc1", "Fc1ccc(Br)cc1")
    candidate = dict(core="[*:1]c1ccc([*:2])cc1")
    groups = [dict(core="Fc1ccc([*:8])cc1", name="first", assignments={"a0": [], "a2": []}),
              dict(core=rows[1]["key"], name="rest", assignments={"a1": []})]
    monkeypatch.setattr(design, "propose_total_formula", lambda *a, **k: dict(group=candidate))
    monkeypatch.setattr(design, "experiment", lambda *a, **k: dict(limited=False, proposals=[]))
    out = compare_designs(rows, [dict(groups=groups)], lambda *_: None, goal="single")
    top = out["options"][0]
    assert top["rank"][0] == 1 and out["status"] == "ambiguous"
    assert not top["matched"] and len(top["verified"]) == len(top["ambiguous"]) == 3
    assert any(item["matched"] and len(item["verified"]) < 3 for item in out["options"][1:])
    assert rank_option({**top, "matched": top["verified"], "ambiguous": []}, 3) < top["rank"]
    original = deepcopy(out)
    monkeypatch.setattr(design, "propose_total_formula", lambda *a, **k: dict(status="search_limited"))
    resumed = compare_designs(rows, [dict(groups=groups)], lambda *_: None, goal="single",
                              extended=True, previous=out)
    assert out == original
    assert resumed["options"][0]["id"] == top["id"] and resumed["limited"]


def test_budget_and_resume_are_bound_to_ordered_raw_input():
    rows = samples("Fc1ccncc1", "Clc1ccncc1", "Brc1ccncc1")
    easy = search_budget(rows, [], single=True, extended=False)
    larger = samples("Clc1ccccc1C(=O)Nc1cccc(OC)c1", "Brc1ccccc1C(=O)Nc1cccc(O)c1")
    assert easy < search_budget(larger, [], single=True, extended=False)
    assert easy < search_budget(rows, [], single=True, extended=True) <= 240
    first = propose_total_formula(rows, time_limit=easy, preview=True)
    assert first["check"]["verified"] == len(rows)
    assert first["search"]["alignment_seconds"] < easy / 2
    resumed = propose_total_formula(rows, time_limit=easy, preview=True, previous=first)
    assert resumed["search"]["reused_rows"] > 0
    changed = propose_total_formula(list(reversed(rows)), time_limit=easy, preview=True, previous=first)
    assert changed["search"]["reused_rows"] == 0
    stale = propose_total_formula(rows, time_limit=easy, preview=True,
                                  previous={**first, "algorithm_version": -1})
    assert stale["search"]["reused_rows"] == 0


def test_extension_reuses_only_this_batch_and_keeps_search_maps_private(lab, monkeypatch):
    client, root, _ = lab
    batch = upload(client, root).json()["batch_id"]
    path = root + "/batches/" + batch + "/design-runs"

    def run(**spec):
        job = post(client, path, json={"expected_head": None, **spec})
        return wait(client, root+"/jobs/"+job["job_id"])

    first = run()
    assert "_search" not in first["shelf"]

    def fail(*args, **kwargs):
        raise AssertionError("same-batch grouping repeated")

    monkeypatch.setattr("markush.work.propose", fail)
    after = run(goal="single", intensity="extended")
    assert after["shelf"]["continued"] and after["candidates"] == first["candidates"]
    assert "_search" not in after["shelf"]
    state = client.get(root+"/workspace").json()
    assert not state["project"]["head_id"] and "_search" not in state["design_runs"]["extended"]["result"]["shelf"]


def test_two_ends_of_one_ring_are_not_independent_ports():
    rows = samples("N#Cc1cc(F)c(NC(=O)C2COCC2)cc1Cl")
    group = {"core": "N#Cc1cc(F)c(NC(=O)C([*:1])[*:2])cc1Cl"}
    summary, _, pending = evaluate(group, rows)
    # A free reversal of the same path closes the same ring on this achiral atom.
    assert summary["verified"] == summary["equivalent"] == ["a0"]
    assert not summary["ambiguous"] and not pending
    from markush.site_equivalence import exchange_targets
    assert not exchange_targets(group, ["C(C[*:2])OC[*:1]"])


def test_unseen_controls_do_not_become_a_whole_claim():
    # Independent frozen suites contain unrelated negative controls in each batch.
    from scripts import stage1_atom_benchmark as atom, stage1_bridge_benchmark as bridge
    from markush.chemistry import atom_variable_count, coverage, propose
    from markush.claim_coverage import calculate
    from markush.job_structures import scaffold_candidates

    panels = [atom.panel(t, s, atom.CONTROLS["holdout"]) for _, t, s in atom.CASES["holdout"]]
    panels += [bridge.source_case(t, s, "holdout") for _, t, s in bridge.PANELS["holdout"]]
    for panel in panels:
        rows = import_csv(panel, retain_unspecified=True)
        keys = {r["id"]: r["key"] for r in rows}
        result = scaffold_candidates(dict(records=rows, workspace_compare=True, design=dict(goal="single")),
                                     lambda *a, **k: None, propose, calculate)
        groups = [g for c in result["candidates"] for g in c["groups"]]
        assert coverage(rows, groups)["exact"]
        shelf = result["shelf"]
        assert shelf["status"] == "partial"
        for item in shelf["options"]:
            group = item["group"]
            assert len(item["verified"]) < len(rows)
            summary, auto, pending = evaluate(group, rows)
            assert set(item["verified"]) == set(summary["verified"])
            for key in item["verified"]:
                choices = [auto[key]] if key in auto else pending[key]["options"]
                assert choices
                for terms in choices:
                    assert rebuild(group["core"], terms, x_sites=atom_variable_count(group),
                                   atom_choices=group.get("atom_choices")) == keys[key]


def test_continued_preview_shares_alignment_time_without_certifying_timeouts(monkeypatch):
    from types import SimpleNamespace
    from markush import total_formula as engine

    rows = samples("CC", "CCC", "CCN", "CCO", "CCF", "CCBr", "CCl", "CCI")
    mols = [engine.molecule(row["key"]) for row in rows]
    start = engine.reference_alignment(rows, mols, 0)
    reference = start["reference_id"]
    todo = [r["id"] for r in rows if r["id"] != reference]
    previous = dict(reference_id=reference, rows={todo[-1]: [[[0, 0]]]}, not_started=todo[:-1])
    now = [0.]
    monkeypatch.setattr(engine, "time", SimpleNamespace(monotonic=lambda: now[0]))
    windows = []

    def slow_pair(_pair, params):
        end = params.ProgressCallback.deadline
        windows.append(end-now[0])
        now[0] = end + .001
        return SimpleNamespace(canceled=True, smartsString="")

    monkeypatch.setattr(engine.rdFMCS, "FindMCS", slow_pair)
    result = engine.reference_alignment(rows, mols, .25, previous=previous, preview=True)
    assert result["reused"] == 1 and result["states"].count("matched") == 1
    assert result["states"].count("timeout") == len(windows) == len(todo)-1
    assert min(windows) > 0 and now[0] < .25
    assert not any(result["maps"][i] for i, status in enumerate(result["states"]) if status == "timeout")

"""Stage 1 must conserve per-input values even when the product set is unchanged."""
from stage1_test_actions import confirm_change, core_edit
import io

import pytest
from docx import Document

from markush import chemistry, linked_r_batch
from markush.assignment_trace import input_assignment_trace
from markush.chemistry import decompose_chain_length_core, import_csv, molecule, normalize_markush_smiles, rebuild
from markush.contracts import Revision
from markush.export import stage1_claim_body, stage1_draft
from markush.fragment_split import preview_fragment_split
from markush.linked_r_batch import chain_split_plan, linked_r_chain
from markush.stage1_validation import check_repair, clean_stage1
from markush.work import calculate
from test_stage_01 import project_client, save_rules
from test_workflow import good, wait_job


def series(core, assignments, combinations=None, name="G"):
    return dict(name=name, core=core, assignments=assignments, combinations=combinations)


def inputs(core, assignments):
    return ("id,SMILES\n" + "".join(f"{k},{rebuild(core, v)}\n" for k, v in assignments.items())).encode()


def upload(client, project, data):
    return good(client.post(project + "/imports", files={"file": ("check.csv", data)}))["batch_id"]


def compute(data, groups, **options):
    rules = Revision(batch_id="b", stage=1, title="test", groups=groups, **options).model_dump()
    return calculate(import_csv(data, retain_unspecified=True), rules, [], lambda _: None)


CORE = "c1nc([*:1])ccc1[*:2]"
PAIRS = {"A": ["F[*:1]", "C[*:2]"], "B": ["Cl[*:1]", "O[*:2]"]}
CHAIN = "O[*:1][*:2]"
SHORT = ["R1=C([*:1])[*:3]", "R2=CC[*:3]"]
LONG = ["R1=C(C[*:1])[*:3]", "R2=C[*:3]"]


def test_wrong_boundary_same_product_is_not_clean(project_client):
    client, project = project_client
    batch = upload(client, project, b"id,SMILES\nA,CCCO\n")
    rev, result = save_rules(client, project, batch, [series(CHAIN, {"A": SHORT}, [LONG])])
    assert result["exact"] and result["draft_scope"]["complete"]
    assert result["validation"]["status"] == "needs_correction"
    assert "assignment_not_allowed" in {i["code"] for i in result["validation"]["issues"]}
    path = f"{project}/revisions/{rev}"
    assert client.post(path + "/review", json={}).status_code == 409
    doc = Document(io.BytesIO(client.get(path + "/word").content))
    assert any("待核对稿" in p.text for p in doc.paragraphs)


@pytest.mark.parametrize("more_than_three_examples", [False, True])
def test_no_clean_review_for_expanded_scope(project_client, more_than_three_examples):
    client, project = project_client
    pairs = dict(PAIRS)
    if more_than_three_examples:
        pairs["C"] = ["Br[*:1]", "CC[*:2]"]
    batch = upload(client, project, inputs(CORE, pairs))
    rev, result = save_rules(client, project, batch, [series(CORE, pairs)])
    scope = result["draft_scope"]
    assert result["exact"] and scope["complete"] and not scope["work_limited"]
    assert scope["examples_limited"] == more_than_three_examples
    assert scope["extra_count"] == (6 if more_than_three_examples else 2)
    assert result["validation"]["status"] == "expanded"
    path = f"{project}/revisions/{rev}"
    assert client.post(path + "/review", json={}).status_code == 409
    good(client.post(path + "/review", json={"acknowledge_differences": True}))
    assert good(client.get(path))["job"]["result"]["validation"]["status"] != "verified"
    assert good(client.get(project))["versions"][0]["validation_status"] == result["validation"]["status"]


def test_partial_assignment_keeps_unlisted_fragment():
    result = compute(inputs(CORE, PAIRS), [series(CORE, {"A": PAIRS["A"], "B": ["Cl[*:1]"]}, [PAIRS["A"]])])
    check = result["validation"]
    assert check["status"] == "needs_correction"
    assert any(row["id"] == "B" and row["sites"] == ["R2"] for row in check["issues"])
    cl = next(item for item in check["fragments"] if item["term"] == "Cl[*:1]")
    assert cl["input_ids"] == ["B"] and cl["pending_ids"] == ["B"] and not cl["emitted"]


def test_manual_recut_preserves_explicit_and_dependent_limits(project_client):
    client, project = project_client
    batch = upload(client, project, b"id,SMILES\nA,CCCO\n")
    rules = Revision(batch_id=batch, stage=1, title="test", groups=[series(CHAIN, {"A": SHORT}, [SHORT])],
                     claims=[{"id": "C1"}, {"id": "C2", "parent": "C1", "combinations": {"G": [SHORT]}}]).model_dump()
    first = good(client.post(project + "/revisions", json=rules))
    wait_job(client, project, first["job_id"])
    rules["parent_id"] = first["revision_id"]
    rules["groups"][0]["assignments"]["A"] = LONG
    second = good(confirm_change(client, client.post(project + "/revisions", json=rules)))
    result = wait_job(client, project, second["job_id"])
    assert result["validation"]["status"] == "verified"
    data = good(client.get(project + "/revisions/" + second["revision_id"]))["revision"]["data"]
    assert data["groups"][0]["combinations"] == [LONG]
    assert data["claims"][1]["combinations"]["G"] == [LONG]


def test_independent_segments_use_serialized_core_port_order():
    rows = import_csv(inputs("Fc1nc([*:3])ccc1[*:8]", {"A": ["CO[*:3]", "CN[*:8]"]}))
    groups = []
    for core in ("Fc1nc([*:3][*:9])ccc1[*:8][*:12]", "[*:12][*:8]c1ccc([*:3][*:9])nc1F"):
        plan = chemistry.decompose(rows, core)
        assert not plan["pending"]
        group, = plan["groups"]
        assert rebuild(group["core"], group["assignments"]["A"]) == rows[0]["key"]
        groups.append(group)
    assert groups[0] == groups[1]


def test_renumbered_segment_survives_pending_revision_and_manual_cut(project_client):
    client, project = project_client
    core = "Fc1nc([*:3][*:9])ccc1[*:8]"
    parts = ["R3=O([*:1])[*:3]", "R9=C[*:1]", "CCN[*:8]"]
    batch = upload(client, project, inputs(core, {"A": parts}))
    rules = Revision(batch_id=batch, stage=1, title="test", groups=[series(core, {"A": parts}, [parts])],
                     claims=[{"id": "C1"}, {"id": "C2", "parent": "C1", "combinations": {"G": [parts]}}])
    first = good(client.post(project + "/revisions", json=rules.model_dump()))
    assert wait_job(client, project, first["job_id"])["exact"]
    # New R1 occupies the former R3-R9 port. The cut at R8 is still undecided.
    edited = good(core_edit(client, f"{project}/revisions/{first['revision_id']}/core", json={
        "group": "G", "replacement": core + "[*:1]",
    }))
    assert not wait_job(client, project, edited["job_id"])["exact"]
    path = f"{project}/revisions/{edited['revision_id']}"
    data = good(client.get(path))["revision"]["data"]
    group = data["groups"][0]
    pending = group["assignments"]["A"]
    assert "CCN[*:8]" in pending and "R9=C[*:2]" in pending
    assert group["combinations"] == data["claims"][1]["combinations"]["G"] == [pending]
    split = path + "/linked-r-splits"
    choice, = good(client.post(split, json={"group": "G"}))["pending_groups"]
    assert set(choice["sites"]) == {"R8", "R1"}
    approved = good(client.post(split, json={"group": "G", "review_cut": choice["cuts"][0]}))
    group["assignments"] = approved["assignments"]
    final = group["assignments"]["A"]
    assert set(pending) - {"CCN[*:8]"} <= set(final)
    data["parent_id"] = edited["revision_id"]
    saved = good(confirm_change(client, client.post(project + "/revisions", json=data)))
    outcome = wait_job(client, project, saved["job_id"])
    assert outcome["exact"] and outcome["validation"]["status"] == "verified"
    path = f"{project}/revisions/{saved['revision_id']}"
    updated = good(client.get(path))["revision"]["data"]
    assert updated["groups"][0]["combinations"] == updated["claims"][1]["combinations"]["G"] == [final]
    trace, = good(client.get(path + "/input-traces/2"))["assignments"]
    assert {entry["term"] for entry in trace["terms"]} == set(final)


def test_shared_value_has_group_scoped_sources_and_edit(project_client):
    client, project = project_client
    batch = upload(client, project, b"id,SMILES\nA,CO\nB,CN\n")
    groups = [series("O[*:1]", {"A": ["C[*:1]"]}, name="one"),
              series("N[*:1]", {"B": ["C[*:1]"]}, name="two")]
    rev, _ = save_rules(client, project, batch, groups)
    path = f"{project}/revisions/{rev}"
    draft = good(client.get(path))["stage1_draft"]
    assert [(b["fragment_edit"]["group"], b["text_fragments"]["甲基"]["input_ids"])
            for b in draft["body"] if b.get("text_fragments")] == [("one", ["A"]), ("two", ["B"])]
    edit = {"original": "C[*:1]", "replacement": "CC[*:1]"}
    assert client.post(path + "/fragment", json=edit).status_code in (400, 409)
    saved = good(confirm_change(client, client.post(path + "/fragment", json={**edit, "group": "two"})))
    wait_job(client, project, saved["job_id"])
    changed = good(client.get(project + "/revisions/" + saved["revision_id"]))["revision"]["data"]["groups"]
    assert changed[0]["assignments"] == groups[0]["assignments"]
    assert changed[1]["assignments"] == {"B": ["CC[*:1]"]}


@pytest.mark.parametrize("chain", ["-", "O", "CCC"])
def test_chain_domain_applies_even_when_edited_manually(chain):
    core = normalize_markush_smiles("O[C1-C2]N")
    parts = {"A": [f"R1=[*:2]{chain}[*:3]"]}
    data = ("id,SMILES\nA,N" + chain + "O\n").encode()
    result = compute(data, [series(core, parts)])
    assert result["validation"]["status"] == "needs_correction"
    assert any(i["code"] == "chain_domain" for i in result["validation"]["issues"])


def test_trial_limit_is_not_a_mismatch():
    rows = import_csv(("id,SMILES\nT,O" + "C"*9 + "N" + "C"*10 + "F\n").encode())
    core = normalize_markush_smiles("O[C1-C9]N[C1-C10]F")
    assert decompose_chain_length_core(rows, core)["pending"][0]["code"] == "search_limited"
    assert not decompose_chain_length_core(rows, core, max_trials=100)["pending"]


def test_stale_or_incomplete_results_cannot_be_released():
    result = compute(inputs(CORE, PAIRS), [series(CORE, PAIRS)], write_combination_limits=True)
    assert clean_stage1(result)
    for invalid in ({"version": 0}, {"checks": {}}, {"checks": {"scope": True}}):
        assert not clean_stage1({**result, "validation": {**result["validation"], **invalid}})
    assert not clean_stage1({**result, "draft_scope": {**result["draft_scope"], "complete": False}})


@pytest.mark.parametrize("reverse", [False, True])
def test_missing_linker_keeps_terminal_group_and_uses_whole_batch(reverse):
    core = "c1ccccc1[*:1][*:2][*:3]"
    assignments = {"A": ["ONC[*:1]"], "B": ["OC[*:1]"]}
    if reverse:
        assignments = dict(reversed(assignments.items()))
    rows = import_csv(inputs("c1ccccc1[*:1]", assignments))
    plan = chain_split_plan(series(core, assignments), rows, linked_r_chain(molecule(core)))
    assert not plan["pending_groups"]
    assert plan["assignments"]["A"][2] == plan["assignments"]["B"][2] == "R3=O[*:5]"
    assert plan["assignments"]["B"][1] == "R2=[*:4]-[*:5]"


def test_cold_start_preserves_two_omitted_sites_in_trace_and_word(project_client):
    client, project = project_client
    data = b"id,SMILES\nA,ONSCc1ccccc1\nB,OCc1ccccc1\n"
    plan = chemistry.decompose(import_csv(data), "c1ccccc1[*:1][*:2][*:3][*:4]")
    assert not plan["pending"]
    batch = upload(client, project, data)
    rev, result = save_rules(client, project, batch, plan["groups"])
    assert result["verified_ids"] == ["A", "B"] and not result["validation"]["issues"]
    # Both omissions contract to a single physical bond, but remain separate variables.
    path = f"{project}/revisions/{rev}"
    trace, = good(client.get(path + "/input-traces/3"))["assignments"]
    links = [term for term in trace["terms"] if term["kind"] == "single_bond"]
    assert [term["slots"] for term in links] == [["R2"], ["R3"]]
    assert links[0]["bond_indices"] == links[1]["bond_indices"] and len(links[0]["bond_indices"]) == 1
    doc = Document(io.BytesIO(client.get(path + "/word").content))
    for site in ("R2", "R3"):
        assert any(site in paragraph.text and "单键" in paragraph.text for paragraph in doc.paragraphs)
    assert result["validation"]["status"] == "expanded"
    assert client.post(path + "/review", json={}).status_code == 409


def test_two_possible_omissions_require_a_choice():
    core = "c1ccccc1[*:1][*:2][*:3]"
    assignments = {"A": ["OCC[*:1]"], "B": ["OC[*:1]"]}
    rows = import_csv(inputs("c1ccccc1[*:1]", assignments))
    group = series(core, assignments)
    edges = linked_r_chain(molecule(core))
    plan = chain_split_plan(group, rows, edges)
    assert set(plan["assignments"]) == {"A"}
    pending, = plan["pending_groups"]
    assert pending["ids"] == ["B"] and len(pending["optional_bond_cuts"]) == 2
    assert pending["original"] == "OC[*:1]" and len(pending["cuts"]) == 1
    for cut in (*pending["optional_bond_cuts"], *pending["cuts"]):
        chosen = chain_split_plan(group, rows, edges, review_cut=cut)["assignments"]["B"]
        assert rebuild(core, chosen) == rows[1]["key"]


@pytest.mark.parametrize("extension", ["[*:2]", "[*:2][*:3]"])
def test_core_extension_migrates_observed_and_narrower_claim_together(project_client, extension):
    client, project = project_client
    base = "c1ccccc1[*:1]"
    assignments = {"A": ["ONC[*:1]"], "B": ["OC[*:1]"]}
    batch = upload(client, project, inputs(base, assignments))
    rules = Revision(batch_id=batch, stage=1, title="test",
                     groups=[series(base, assignments, list(assignments.values()))],
                     claims=[{"id": "C1"}, {"id": "C2", "parent": "C1",
                                            "combinations": {"G": [assignments["B"]]}}]).model_dump()
    first = good(client.post(project + "/revisions", json=rules))
    wait_job(client, project, first["job_id"])
    route = project + "/revisions/" + first["revision_id"]
    edit = {"group": "G", "replacement": base + extension}
    if extension == "[*:2]":
        # ONC has two valid cuts. The parent and child must migrate only
        # after the user chooses which cut was intended.
        preview = good(client.post(route + "/core/preview", json=edit))["strict"]
        assert preview["requires_confirmation"] and preview["lost"] == ["A"]
        assert {"after_unit_1","before_last_unit"} <= {item["id"] for item in preview["position_choices"]}
        edit["position_strategy"] = "after_unit_1"
    edited = good(core_edit(client, route + "/core", json=edit))
    outcome = wait_job(client, project, edited["job_id"])
    assert outcome["exact"] and not outcome["validation"]["issues"]
    after = good(client.get(project + "/revisions/" + edited["revision_id"]))["revision"]["data"]
    group, = after["groups"]
    assert group["combinations"] == list(group["assignments"].values())
    assert after["claims"][1]["combinations"]["G"] == [group["assignments"]["B"]]
    assert all(len(parts) == extension.count("*") + 1 for parts in group["combinations"])
    trace = good(client.get(project + "/revisions/" + edited["revision_id"] + "/input-traces/3"))
    assert trace["previous_assignment"]["terms"][0]["term"] == assignments["B"][0]
    assert len(trace["assignments"][0]["terms"]) == extension.count("*") + 1


@pytest.mark.parametrize("extension,tail", [("[*:2]", "C"), ("[*:2][*:3]", "CC")])
def test_extra_chain_limit_migrates_without_adding_an_input(project_client, extension, tail):
    client, project = project_client
    base = "c1ccccc1[*:1]"
    original, extra = [f"O{tail}[*:1]"], [f"S{tail}[*:1]"]
    batch = upload(client, project, inputs(base, {"A": original}))
    rev, _ = save_rules(client, project, batch, [series(base, {"A": original}, [original, extra])])
    edited = good(core_edit(client, f"{project}/revisions/{rev}/core", json={"group": "G", "replacement": base + extension}))
    result = wait_job(client, project, edited["job_id"])
    path = f"{project}/revisions/{edited['revision_id']}"
    group, = good(client.get(path))["revision"]["data"]["groups"]
    observed, allowed = group["combinations"]
    assert group["assignments"] == {"A": observed}
    assert rebuild(group["core"], allowed) == rebuild(base, extra)
    assert result["validation"]["status"] == "expanded"
    assert client.post(path + "/review", json={}).status_code == 409


def test_symmetry_swapping_core_and_variable_needs_review(project_client):
    client, project = project_client
    core = "c1ccccc1[*:1]"
    parts = {"A": ["c1ccccc1[*:1]"]}
    batch = upload(client, project, inputs(core, parts))
    rev, result = save_rules(client, project, batch, [series(core, parts)])
    assert result["exact"] and result["draft_scope"]["complete"] and not clean_stage1(result)
    trace = good(client.get(f"{project}/revisions/{rev}/input-traces/2"))
    assert trace["issues"][0]["code"] == "mapping_ambiguous"
    term, = trace["assignments"][0]["terms"]
    assert len(term["mapping_examples"]) == term["mapping_count"] == 2
    assert client.post(f"{project}/revisions/{rev}/review", json={}).status_code == 409


@pytest.mark.parametrize("invalid", [None, True, 1.5, "1", 999])
def test_ai_invalid_or_unsubmitted_choices_keep_originals(monkeypatch, invalid):
    base = "Cc1ncc([*:3])cc1"
    assignments = {"A": ["CS(=O)(=O)N1CCC(N[*:3])CC1"], "B": ["CS(=O)(=O)N1CCC(O[*:3])CC1"]}
    rows = import_csv(inputs(base, assignments))
    group = series("Cc1ncc([*:3][*:5])cc1", assignments)
    monkeypatch.setattr(linked_r_batch, "MAX_AI_GROUPS", 1)

    def choose(submitted, *args):
        assert list(submitted) == ["F1"]
        return {"F2": 1, **({"F1": invalid} if invalid is not None else {})}, "", "workbuddy"

    monkeypatch.setattr(linked_r_batch, "_call_ai_for_multi_unit_cuts", choose)
    result = linked_r_batch.ai_split_linked_r(group, rows)
    assert result["assignments"] == {} and result["stats"]["model"] == result["stats"]["local"] == 0
    assert [row["id"] for row in result["pending"]] == ["A", "B"]
    assert "上限" in result["pending"][1]["reason"]
    assert group["assignments"]["B"] == ["CS(=O)(=O)N1CCC(O[*:3])CC1"]


def test_repair_rejects_loss_or_reassignment_of_verified_input():
    rows = inputs(CORE, PAIRS)
    before = compute(rows, [series(CORE, {"A": PAIRS["A"], "B": ["Cl[*:1]"]})])
    after = compute(rows, [series(CORE, PAIRS)])
    check_repair(before, after, ["B"])
    with pytest.raises(ValueError, match="已回拼"):
        check_repair(before, after, ["A", "B"])
    with pytest.raises(ValueError, match="原有正确结果"):
        check_repair(before, {**after, "verified_ids": ["B"]}, ["B"])
    with pytest.raises(ValueError, match="完整性"):
        check_repair(before, compute(rows, [series(CORE, PAIRS, [PAIRS["A"]])]), ["B"])


def test_ai_cannot_recut_a_verified_input_even_when_both_products_are_unchanged():
    from markush.stage1_repair import evaluate_repair

    rows = import_csv(b"id,SMILES\nA,CCCO\nB,CCCO\n")
    rules = Revision(batch_id="b", title="test", stage=1, groups=[
        series(CHAIN, {"A": SHORT, "B": ["CCC[*:1]"]}),
    ]).model_dump()
    before = calculate(rows, rules, [], lambda _: None)
    assert before["verified_ids"] == ["A"] and rebuild(CHAIN, LONG) == rebuild(CHAIN, SHORT)
    with pytest.raises(ValueError, match="已回拼"):
        evaluate_repair(rules, rows, before, "G", {"A": LONG, "B": LONG}, ["B"])
    assert rules["groups"][0]["assignments"]["A"] == SHORT


def test_repair_isolates_an_unlisted_choice_and_rechecks_the_rest():
    from markush.stage1_repair import preview_repair

    rows = import_csv(inputs(CORE, PAIRS))
    partial = {key: parts[:1] for key, parts in PAIRS.items()}
    rules = Revision(batch_id="b", title="test", stage=1, groups=[
        series(CORE, partial, [PAIRS["A"]]),
    ]).model_dump()
    before = calculate(rows, rules, [], lambda _: None)
    proposals = {"assignments": PAIRS, "recommendations": [{"ids": ["A"]}, {"ids": ["B"]}],
                 "remaining_groups": 0}
    checked = preview_repair(rules, rows, before, rules["groups"][0], proposals)
    report = checked["repair_preview"]
    assert report["can_apply"] and report["after"] == 1 and report["withheld_ids"] == ["B"]
    assert checked["assignments"] == {"A": PAIRS["A"]} and checked["remaining_groups"] == 1
    assert checked["recommendations"] == [{"ids": ["A"]}]
    assert rules["groups"][0]["assignments"] == partial


def test_graph_repair_checks_the_full_batch_and_migrates_only_the_selected_limit(project_client, monkeypatch):
    from markush import workbuddy_sdk

    client, project = project_client
    old = "Fc1nc([*:3])ccc1[*:8]"
    core = "Fc1nc([*:3][*:9])ccc1[*:8][*:12]"
    parts = {"A": ["CO[*:3]", "CN[*:8]"], "B": ["CCO[*:3]", "CN[*:8]"],
             "C": ["CCS[*:3]", "CN[*:8]"]}
    batch = upload(client, project, inputs(old, parts))
    rev, _ = save_rules(client, project, batch, [series(old, parts, list(parts.values()))])
    edited = good(core_edit(client, f"{project}/revisions/{rev}/core", json={"group": "G", "replacement": core}))
    assert wait_job(client, project, edited["job_id"])["verified_ids"] == ["A"]
    path = f"{project}/revisions/{edited['revision_id']}"
    group, = good(client.get(path))["revision"]["data"]["groups"]
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **kw: ('{"choices":{"F1":1,"F2":true}}', {}))
    advised = good(client.post(path + "/linked-r-splits", json={
        "group": "G", "ai_assign": True, "review_exceptions": True,
    }))
    report = advised["repair_preview"]
    assert report["can_apply"], report["reason"]
    assert (report["before"], report["after"], report["remaining"], report["total"]) == (1, 2, 1, 3)
    choice, = advised["recommendations"]
    assert choice["kind"] == "graph_cut" and choice["ids"] == ["B"]
    candidate = {**group, "assignments": {**group["assignments"], **advised["assignments"]}}
    saved = good(client.post(path + "/linked-r-splits/save-repair", json={"group": candidate, "repair_ids": ["B"]}))
    result = wait_job(client, project, saved["job_id"])
    assert set(result["verified_ids"]) == {"A", "B"} and not clean_stage1(result)
    after, = good(client.get(f"{project}/revisions/{saved['revision_id']}"))["revision"]["data"]["groups"]
    assert after["assignments"]["A"] == group["assignments"]["A"]
    assert after["assignments"]["C"] == parts["C"]
    assert after["combinations"] == list(after["assignments"].values())


def test_repeated_figure_keeps_separate_sources_in_each_formula():
    parts = ["c1ncccc1[*:1]"]
    groups = [series("O[*:1]", {"A": parts}, name="one"), series("N[*:1]", {"B": parts}, name="two")]
    rules = Revision(batch_id="b", stage=1, title="test", groups=groups).model_dump()
    body = stage1_claim_body(rules, stage1_draft(rules))["body"]
    sources = [(block["fragment_edit"]["group"], source["input_ids"])
               for block in body for source in block.get("fragment_sources", {}).values()]
    assert sources == [("one", ["A"]), ("two", ["B"])]


def test_symmetric_child_sites_do_not_silently_inherit_the_first_match():
    original = "Fc1cccc(Cl)c1[*:2]"
    group = series("N[*:2]", {"A": [original]})
    rules = Revision(batch_id="b", stage=1, title="test", groups=[group]).model_dump()
    definition = preview_fragment_split(rules, original, "[*:2]c1c([*:1])cccc1[*:3]",
                                        group_name="G", replacement_format="smiles")["definition"]
    group["sub_definitions"] = [definition]
    result = compute(inputs(group["core"], group["assignments"]), [group])
    assert result["exact"] and not clean_stage1(result)
    issue, = result["validation"]["issues"]
    assert issue["code"] == "mapping_sub_definition" and issue["id"] == "A" and issue["line"] == 2
    assert result["validation"]["fragments"][0]["pending_ids"] == ["A"]


def test_trace_ignores_equivalent_smiles_but_retains_a_real_recut():
    row, = import_csv(b"id,SMILES\nA,CCCO\n")
    current = {"groups": [series(CHAIN, {"A": SHORT})]}
    equivalent = {"groups": [series(CHAIN, {"A": ["R2=[*:3]CC", "R1=[*:1]C[*:3]"]})]}
    assert "previous_assignment" not in input_assignment_trace(row, current, equivalent)
    previous = {"groups": [series(CHAIN, {"A": LONG})]}
    trace = input_assignment_trace(row, current, previous)
    assert [t["term"] for t in trace["previous_assignment"]["terms"]] == LONG


def test_bridge_partition_reconsiders_overlapping_automatic_ring_family():
    core = "Fc1ccc([*:1])cc1"
    values = {str(i): [f"[*:1]{link}{tail}"] for i, (link, tail) in enumerate(
        (link, tail) for link in ("C", "CC", "COC") for tail in ("c1ccccn1", "c1ccc(Cl)cc1"))}
    rows = import_csv(inputs(core, values))
    singletons = chemistry.fixed_candidates(rows)
    ring = {"id": "R", "core": core, "method": "shared_ring_system", "alternatives": [], "pending": [],
            "groups": [series(core, {key: values[key] for key in ("0", "1", "2")})],
            "input_ids": ["0", "1", "2"]}
    observed = chemistry.bridge_candidates(rows, [ring, *singletons[3:]])
    expected = chemistry.bridge_candidates(rows, singletons)
    assert len(observed) == len(expected) == 2
    assert {frozenset(c["input_ids"]) for c in observed} == {frozenset(c["input_ids"]) for c in expected}
    assert all(item["method"] == "shared_bridge_core" for item in observed)
    chemistry.validate_candidates(rows, observed)
    assert ring["groups"][0]["assignments"]["0"] == values["0"]
    ring["alternatives"] = [{"id": "R-B"}]
    assert ring in chemistry.bridge_candidates(rows, [ring, *singletons[3:]])

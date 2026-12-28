from tests.support.stage1_test_actions import confirm_change, core_edit, restore_revision
import csv
import io
import json
import re
import time
from tests.support.offline_cases import historical_input
from threading import Event

import pytest
from docx import Document
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from rdkit import Chem

from markush import ai_preview, linked_r_batch, workbuddy_sdk
from markush.app import create_app
from markush.chemistry import decompose, identity, molecule, rebuild, serialize_draft_mol
from markush.linked_r_batch import (
    CHAIN_AI_SETTING,
    ai_split_linked_r,
    apply_position_split,
    apply_review_cut,
    auto_split_linked_r,
    batch_split,
    chain_candidates,
    chain_split_plan,
    classify_chain_cuts,
    exceptional_cut_matches,
    linked_r_chain,
    linked_r_graph,
    pending_ring_exceptions,
    preview_similar_chain_cuts,
    segment_fragment_units,
    split_connection,
)
from markush.linked_r_graph import graph_split_plan
from tests.support.workflow import HEADERS, PASSWORD, good, login, wait_job


def test_two_unit_heterogeneous_fragments_split_deterministically():
    """When every compound has 2 sub-fragments (even completely different groups!), Unit 1 -> R1 and Unit 2 -> R2."""
    core = "[*:2][*:1]c1ncccc1"
    conn = split_connection(molecule(core))
    rows = [
        ("M1", "Oc1ccccn1"),               # -O-H (1 heavy atom + H)
        ("M2", "CCOc1ccccn1"),             # -O- | -CH2CH3 (acyclic 2 units)
        ("M3", "Nc1ccccn1"),               # -NH-H
        ("M4", "c1ccc(Nc2ccccn2)cc1"),     # -NH- | -Ph (linker + ring, 2 units)
        ("M5", "c1ccc(Oc2ccccn2)cc1"),     # -O- | -Ph (DIFFERENT linker + ring, 2 units)
        ("M6", "c1ccc(Cc2ccccn2)cc1"),     # -CH2- | -Ph (DIFFERENT linker + ring, 2 units)
    ]
    records = [{"id": mid, "key": identity(molecule(smi)), "problems": []} for mid, smi in rows]
    dec = decompose(records, "[*:1]c1ncccc1")
    group = {**dec["groups"][0], "core": core}

    catalog = batch_split(group, records)
    assert catalog["unit_stats"]["two_unit"] == 6
    assert catalog["unit_stats"]["multi_unit"] == 0
    assert len(catalog["position_strategies"]) == 1
    assert catalog["position_strategies"][0]["id"] == "two_unit_exact"
    assert catalog["position_strategies"][0]["matching"] == 6
    # Near position collects 3 DIFFERENT linkers (-O-, -NH-, -CH2-) in one shot!
    assert catalog["position_strategies"][0]["unique_near_count"] == 3

    applied = apply_position_split(group, records, "two_unit_exact")
    assert len(applied["assignments"]) == 6
    assert not applied["pending"]
    for mid, parts in applied["assignments"].items():
        expected = next(r["key"] for r in records if r["id"] == mid)
        assert rebuild(core, parts) == expected


def test_multi_unit_position_strategies_and_ai_assign_unify_heterogeneous_rings(monkeypatch):
    """Different linkers (-NH-, -O-) and different rings (piperidine, F-piperidine, spiro) at the same position unify into R3."""
    core = "Cc1ncc([*:3][*:5])cc1"
    rows = [
        ("A1", "Cc1ncc(NC2CCN(S(=O)(=O)C)CC2)cc1"),                  # -NH- | piperidine | -SO2Me
        ("A2", "Cc1ncc(OC2CCN(S(=O)(=O)C)CC2)cc1"),                  # -O-  | piperidine | -SO2Me
        ("A3", "Cc1ncc(N[C@H]2CCN(S(=O)(=O)c3ccccc3)C[C@H]2F)cc1"),  # -NH- | 3-F-piperidine | -SO2-Ph
        ("A4", "Cc1ncc(NC2CC3(CCN(C(=O)C4CC4)CC3)C2)cc1"),           # -NH- | spiro | -CO-cPr
        ("A5", "Cc1ncc(NC2CCS(=O)(=O)CC2)cc1"),                      # -NH- | cyclic-sulfone (2 units!)
    ]
    records = [{"id": mid, "key": identity(molecule(smi)), "problems": []} for mid, smi in rows]
    dec = decompose(records, "Cc1ncc([*:3])cc1")
    group = {**dec["groups"][0], "core": core}

    catalog = batch_split(group, records)
    strat_by_id = {s["id"]: s for s in catalog["position_strategies"]}
    assert "after_first_ring" in strat_by_id
    assert "after_unit_1" in strat_by_id
    assert strat_by_id["after_first_ring"]["matching"] == 4
    assert strat_by_id["after_first_ring"]["unique_near_count"] == 4
    assert strat_by_id["after_unit_1"]["matching"] == 5
    # Near position gathers BOTH -NH- and -O- in one click!
    assert strat_by_id["after_unit_1"]["unique_near_count"] == 2

    repeated = {**group, "assignments": {**group["assignments"], "A6": group["assignments"]["A5"]}}
    repeated_records = [*records, {**records[-1], "id": "A6"}]
    strict = apply_position_split(repeated, repeated_records, "after_first_ring")
    assert set(strict["assignments"]) == {"A1", "A2", "A3", "A4"}
    pending_group, = strict["pending_groups"]
    assert pending_group["ids"] == ["A5", "A6"]
    candidate, = [cut for cut in pending_group["cuts"] if cut.get("kind") != "ring_hydrogen"]
    assert any(cut.get("kind") == "ring_hydrogen" for cut in pending_group["cuts"])
    selected = {**repeated, "assignments": {mid: repeated["assignments"][mid] for mid in pending_group["ids"]}}
    invalid = apply_review_cut(selected, repeated_records, (candidate["near"], "C"))
    assert not invalid["assignments"]
    applied = apply_review_cut(selected, repeated_records, (candidate["near"], candidate["far"]))
    assert set(applied["assignments"]) == {"A5", "A6"}
    assert not applied["pending_groups"]

    # AI assign: 2-unit molecule A5 deterministic + 3+ unit A1..A4 assigned cleanly with 100% rebuild exactness.
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    ai_res = ai_split_linked_r(group, records, instruction="连接基和第一个环归 R3，外侧基团归 R5")
    assert len(ai_res["assignments"]) == 5
    assert not ai_res["pending"]
    assert ai_res["stats"]["two_unit"] == 1
    assert ai_res["stats"]["multi_unit"] == 4
    assert ai_res["stats"]["local"] == 4 and ai_res["stats"]["model"] == 0
    for mid, parts in ai_res["assignments"].items():
        expected = next(r["key"] for r in records if r["id"] == mid)
        assert rebuild(core, parts) == expected


def _wait_job_long(client, project, job_id, timeout_s=60):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = good(client.get(f"{project}/jobs/{job_id}"))
        if value["status"] in {"done", "failed"}:
            assert value["status"] == "done", value
            return value["result"]
        time.sleep(0.1)
    raise AssertionError("后台任务超时")


def test_edit_linked_figure_by_group_and_site_keeps_other_references(tmp_path):
    app = create_app(tmp_path)
    core, other_core = "Oc1ccc([*:3][*:8])cc1", "Fc1ccc([*:3][*:8])cc1"
    parts = ["R3=O([*:1])[*:3]", "R8=CC[*:1]"]
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "相连片段画布编辑"}))["id"]
        rows = "id,SMILES\n" + "".join(f"{identifier},{rebuild(scaffold, parts)}\n"
                                      for identifier, scaffold in (("A", core), ("B", core), ("C", other_core)))
        batch = good(client.post(project + "/imports", files={"file": ("chain.csv", rows.encode())}))["batch_id"]
        saved = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "链", "groups": [
                {"name": "甲", "core": core, "assignments": {"A": parts, "B": parts}, "combinations": [parts]},
                {"name": "乙", "core": other_core, "assignments": {"C": parts}},
            ],
        }))
        assert _wait_job_long(client, project, saved["job_id"])["exact"]
        path = project + "/revisions/" + saved["revision_id"]
        initial = good(client.get(path))
        assert {block["fragment_edit"]["group"] for block in initial["stage1_draft"]["body"]
                if block.get("fragment_edit", {}).get("linked_site") == 3} == {"甲", "乙"}

        old = parts[0].split("=", 1)[1]
        body = {"group": "甲", "linked_site": 3, "original": old, "replacement": "S([*:1])[*:3]"}
        assert client.post(path + "/fragment", json={**body, "replacement": "S[*:3]"}).status_code == 400
        assert client.post(path + "/fragment", json={**body, "replacement": "[*:1]C([*:3])[*:4]"}).status_code == 400
        conflict = client.post(path + "/fragment", json={**body, "replacement": "[*:1]C([*:3])[*:8]"})
        assert conflict.status_code == 409
        assert [item["name"] for item in conflict.json()["detail"]["conflicts"]] == ["R8"]
        assert client.post(path + "/fragment", json={**body, "linked_site": 8}).status_code == 404
        edited = good(confirm_change(client, client.post(path + "/fragment", json=body)))
        result = _wait_job_long(client, project, edited["job_id"])
        assert result["verified_ids"] == ["C"]
        assert result["missing_ids"] == ["A", "B"] and len(result["extras"]) == 1
        current = good(client.get(project + "/revisions/" + edited["revision_id"]))
        one, other = current["revision"]["data"]["groups"]
        assert one["assignments"]["A"] == one["assignments"]["B"] == one["combinations"][0]
        assert one["assignments"]["A"][0].startswith("R3=S")
        assert other["assignments"] == {"C": parts}
        assert current["stage1_draft"]["text_audit"]["ok"]
        assert client.post(path + "/fragment", json=body).status_code == 409


def test_chain_split_keeps_stereochemistry_and_refuses_wrong_assignment():
    core = "c1ccccc1[*:3][*:7][*:8][*:9]"
    edges = linked_r_chain(molecule(core))
    assert len(edges) == 3
    assert not linked_r_chain(molecule("c1ccccc1[*:3]([*:7])[*:8]"))
    recorded = "c1ccccc1O[C@](F)(Cl)CN"
    group = {"core": core, "assignments": {"A": ["[*:3]O[C@](F)(Cl)CN"]}}
    records = [{"id": "A", "key": identity(molecule(recorded)), "problems": []}]
    plan = chain_split_plan(group, records, edges)
    if plan["pending_groups"]:
        pending, = plan["pending_groups"]
        assert len(pending["cuts"]) > 1
        plan = chain_split_plan(group, records, edges, review_cut=pending["cuts"][0])
    assert rebuild(core, plan["assignments"]["A"]) == records[0]["key"]
    inverted = {**records[0], "key": identity(molecule(recorded.replace("[C@]", "[C@@]")))}
    result = chain_split_plan(group, [inverted], edges)
    assert not result["assignments"] and not result["pending_groups"][0]["cuts"]


def test_chain_ai_applies_one_class_to_distinct_structures_and_checks_every_assignment(monkeypatch):
    core = "Oc1ccc([*:3][*:5][*:6])cc1"
    edges = linked_r_chain(molecule(core))
    join = edges[0].join
    group = {"core": core, "assignments": {
        "private-A": [f"R3=O([*:3])[*:{join}]", f"R5=CCN[*:{join}]"],
        "private-B": [f"R3=O([*:3])[*:{join}]", f"R5=CCCN[*:{join}]"],
    }}
    records = [
        {"id": identifier, "key": identity(molecule(smiles)), "problems": []}
        for identifier, smiles in (("private-A", "Oc1ccc(ONCC)cc1"), ("private-B", "Oc1ccc(ONCCC)cc1"))
    ]
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: False)
    local = classify_chain_cuts(group, records, edges)
    assert local["source"] == "local" and len(local["classes"]) == 1
    assert set(local["classes"][0]["ids"]) == {"private-A", "private-B"}
    example = local["classes"][0]["examples"][0]
    reference_id = example["ids"][0]
    manual = preview_similar_chain_cuts(group, records, edges, reference_id, example["cut"])
    assert manual["source_ids"] == [reference_id]
    assert set(manual["similar_ids"]) == set(group["assignments"]) - {reference_id}
    assert manual["assignments"] == local["assignments"]
    assert manual["examples"][0]["ids"] == manual["similar_ids"]
    unrelated_id = "private-C"
    extended_group = {**group, "assignments": {
        **group["assignments"], unrelated_id: [f"R3=O([*:3])[*:{join}]", f"R5=CCO[*:{join}]"],
    }}
    unrelated = {"id": unrelated_id, "key": identity(molecule("Oc1ccc(OOCC)cc1")), "problems": []}
    assert preview_similar_chain_cuts(extended_group, [*records, unrelated], edges, reference_id,
                                      example["cut"])["assignments"] == manual["assignments"]
    with pytest.raises(ValueError, match="选择需要复用的切法"):
        preview_similar_chain_cuts(group, records, edges, reference_id, ("C", "O"))
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)

    def complete(prompt, **kwargs):
        assert "R5 保留 N" in prompt and "private-" not in prompt
        assert '"family":"P1"' in prompt and '"count":2' in prompt
        assert kwargs["priority"] == workbuddy_sdk.PRIORITY_INTERACTIVE
        assert kwargs["timeout"] == 120 and 0 < kwargs["deadline"] - time.monotonic() <= 120
        assert kwargs["profile"] == "standard" and kwargs["retries"] == 0 and kwargs.get("thinking") is None
        return '{"classes":[{"families":["P1","P99"],"label":"保留氮","reason":"从氮旁切开"}]}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    checkpoints = []
    result = classify_chain_cuts(group, records, edges, "R5 保留 N",
                                 progress=lambda stage, **counts: checkpoints.append((stage, counts)))
    assert result["source"] == "workbuddy" and result["remaining_groups"] == 0
    assignment, = result["classes"]
    assert set(assignment["ids"]) == {"private-A", "private-B"}
    assert len(result["recommendations"]) == 2
    assert checkpoints[1] == ("正在等待 WorkBuddy 返回归类建议", {})
    assert [counts for _, counts in checkpoints[2:]] == [
        {"completed": 0, "total": 2}, {"completed": 1, "total": 2}, {"completed": 2, "total": 2},
    ]
    assert all(rebuild(core, result["assignments"][item["id"]]) == item["key"] for item in records)
    assert all(len(parts) == 2 for parts in group["assignments"].values())


@pytest.mark.parametrize("cancel", [True, False])
def test_workbuddy_failure_never_resends_to_another_provider(monkeypatch, cancel):
    preview = ai_preview.Preview()
    calls = []

    def fail(prompt, **kwargs):
        calls.append(kwargs)
        if cancel:
            preview.stopped.set()
        raise workbuddy_sdk.WorkBuddySDKError("unavailable")

    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "complete", fail)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    monkeypatch.setattr(linked_r_batch.httpx, "post", lambda *a, **kw: pytest.fail("unexpected fallback"))
    rows = [{"id": "A", "key": identity(molecule("Cc1ncc(NC2CCN(S(=O)(=O)C)CC2)cc1")), "problems": []}]
    group = {**decompose(rows, "Cc1ncc([*:3])cc1")["groups"][0], "core": "Cc1ncc([*:3][*:5])cc1"}
    with ai_preview.bind(preview):
        if cancel:
            with pytest.raises(ai_preview.PreviewCancelled):
                ai_split_linked_r(group, rows)
        else:
            result = ai_split_linked_r(group, rows)
            assert result["ai_source"] == "model_error" and not result["assignments"]
            assert result["pending"][0]["id"] == "A"
    call, = calls
    assert call["profile"] == "standard" and call["retries"] == 0
    assert call["timeout"] == 120 and 0 < call["deadline"] - time.monotonic() <= 120
    assert call.get("thinking") is None


def test_direct_provider_requires_absent_workbuddy_credentials(monkeypatch):
    # This routing check uses fake keys only. It must not inherit the server's policy.
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "0")
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    monkeypatch.setattr(workbuddy_sdk, "api_keys", lambda: ["configured-but-unavailable"])
    assert not linked_r_batch._ai_model_available()
    monkeypatch.setattr(workbuddy_sdk, "api_keys", lambda: [])
    assert linked_r_batch._ai_model_available()
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    assert not linked_r_batch._ai_model_available()


def test_chain_calculation_stops_between_candidates_and_does_not_cancel_other_requests(monkeypatch):
    core = "Oc1ccc([*:3][*:5][*:6])cc1"
    edges = linked_r_chain(molecule(core))
    join = edges[0].join
    group = {"core": core, "assignments": {"A": [f"R3=O([*:3])[*:{join}]", f"R5=CCN[*:{join}]"]}}
    rows = [{"id": "A", "key": identity(molecule("Oc1ccc(ONCC)cc1")), "problems": []}]
    preview = ai_preview.Preview()
    calls = []

    def first(*args, **kwargs):
        calls.append(1)
        preview.stopped.set()
        return rebuild(*args, **kwargs)

    monkeypatch.setattr(linked_r_batch, "rebuild", first)
    with ai_preview.bind(preview), pytest.raises(ai_preview.PreviewCancelled):
        chain_split_plan(group, rows, edges)
    assert len(calls) == 1
    result = chain_split_plan(group, rows, edges)
    assert len(result["pending_groups"][0]["cuts"]) > 1


@pytest.mark.parametrize(("site_count", "kind", "expected"), [
    (2, "ring_hydrogen_cuts", ["B"]),
    (3, "ring_hydrogen_cuts", ["B"]),
    (3, "optional_bond_cuts", ["B", "C"]),
])
def test_reuse_exception_requires_a_unique_port_alignment(site_count, kind, expected):
    core = "Oc1ccc([*:3][*:8])cc1" if site_count == 2 else "Oc1ccc([*:3][*:8][*:9])cc1"
    edges = linked_r_chain(molecule(core))
    connection = edges[-1]
    examples = {
        "A": "C2CCCC2",
        "B": "C2CC(=O)CC2",
        "C": "C2C(=O)CCC2",  # Two equally valid orientations at the second ring carbon.
        "D": "C2CCOCC2",
        "E": "C2CCC2",
    }
    prefix = ["R3=O([*:3])[*:1]"] if site_count == 3 else []
    label = "R8=" if prefix else ""
    assignments = {identifier: [*prefix, f"{label}[*:{connection.anchor}]{smiles}"]
                   for identifier, smiles in examples.items()}
    records = [{"id": identifier, "key": identity(molecule(f"Oc1ccc({'O' if prefix else ''}{smiles})cc1")),
                "problems": []} for identifier, smiles in examples.items()]
    group = {"core": core, "assignments": assignments}
    pending = (pending_ring_exceptions(group, records, edges) if site_count == 2
               else chain_split_plan(group, records, edges)["pending_groups"])
    source = next(row for row in pending if row["ids"] == ["A"])
    if kind == "optional_bond_cuts":
        cut, = source[kind]
    else:
        # Use the ring H two bonds away from the original attachment.
        def distance(smiles):
            fragment = molecule(smiles)
            ports = [a.GetIdx() for a in fragment.GetAtoms() if not a.GetAtomicNum()]
            return len(Chem.GetShortestPath(fragment, *ports)) - 3

        cut, = [candidate for candidate in source[kind] if distance(candidate[0]) == 2]
        ambiguous = next(row for row in pending if row["ids"] == ["C"])
        assert sum(exceptional_cut_matches(cut, candidate, kind) for candidate in ambiguous[kind]) == 2
    preview = preview_similar_chain_cuts(group, records, edges, "A", cut)
    assert preview["kind"] == kind
    assert preview["source_ids"] == ["A"] and preview["similar_ids"] == expected
    assert preview["pending_count"] == len(records) - 1 - len(expected)
    keys = {row["id"]: row["key"] for row in records}
    for identifier, parts in preview["assignments"].items():
        assert parts[:len(prefix)] == prefix
        assert rebuild(core, parts) == keys[identifier]
    assert group["assignments"] == assignments


def test_branch_decomposition_keeps_ambiguity_for_different_leaf_assignments():
    core = "Oc1ccc([*:14]([*:22])[*:31]([*:42])[*:53])cc1"
    source = "Oc1ccc(C(F)C(Cl)Br)cc1"
    key = identity(molecule(source))
    rows = [{"id": "A", "key": key, "problems": []}]
    graph = linked_r_graph(molecule(core))
    assert len(graph.edges) == 4 and not linked_r_chain(molecule(core))
    parts = ["[*:14]C(F)C(Cl)Br"]
    group = {"core": core, "assignments": {"A": parts}}
    plan = graph_split_plan(group, rows, graph)
    option, = plan["pending_groups"]
    assert not plan["assignments"] and len(option["cuts"]) == 2
    for cut in option["cuts"]:
        reviewed = graph_split_plan(group, rows, graph, review_cut=cut)
        assert rebuild(core, reviewed["assignments"]["A"]) == key
    invalid = graph_split_plan(group, rows, graph, review_cut=("C",) * 5)
    assert invalid["assignments"] == {}
    assert decompose(rows, core)["pending"][0]["id"] == "A"


def test_branch_core_edit_splits_unique_rows_and_reviews_ambiguous_rows_through_word(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "支链分组"}))["id"]
        csv = b"id,SMILES\nA,Oc1ccc(C(F)F)cc1\nB,Oc1ccc(C(F)Cl)cc1\nC,Oc1ccc(C(Cl)F)cc1\n"
        batch = good(client.post(project + "/imports", files={"file": ("branch.csv", csv)}))["batch_id"]
        group = {"name": "series", "core": "Oc1ccc([*:14])cc1",
                 "assignments": {"A": ["[*:14]C(F)F"], "B": ["[*:14]C(F)Cl"], "C": ["[*:14]C(Cl)F"]}}
        group["combinations"] = list(group["assignments"].values())
        claims = [{"id": "base"}, {"id": "child", "parent": "base",
                                  "combinations": {"series": [group["assignments"]["B"]]}}]
        initial = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "原片段", "groups": [group], "claims": claims,
        }))
        assert _wait_job_long(client, project, initial["job_id"])["exact"]
        new_core = molecule("Oc1ccc([*:14]([*:22])[*:31])cc1")
        for atom in new_core.GetAtoms():
            if atom.GetAtomMapNum() in (14, 22, 31):
                atom.SetProp("atomLabel", {14: "L", 22: "Ra", 31: "Rb"}[atom.GetAtomMapNum()])
        edited = good(core_edit(client, f"{project}/revisions/{initial['revision_id']}/core", json={
            "group": "series", "replacement": serialize_draft_mol(new_core),
        }))
        outcome = _wait_job_long(client, project, edited["job_id"])
        assert outcome["verified_ids"] == ["A"] and outcome["missing_ids"] == ["B", "C"]
        revision = f"{project}/revisions/{edited['revision_id']}"
        path = revision + "/linked-r-splits"
        summary = good(client.post(path, json={"group": "series", "summary_only": True}))
        assert summary["choices"] == 2 and summary["manual"] == 0
        before = good(client.get(revision))
        block = next(item for item in before["stage1_draft"]["body"] if item.get("kind") == "formula")
        assert block["linked_graph"] and block["linked_r_pending"] and block["linked_sites"] == ["L", "Ra", "Rb"]
        plan = good(client.post(path, json={"group": "series"}))
        pending, = plan["pending_groups"]
        assert pending["ids"] == ["B", "C"] and len(pending["cuts"]) == 2
        cut = next(option for option in pending["cuts"] if option[1].startswith("F"))
        confirmed = good(client.post(path, json={"group": "series", "review_cut": cut}))
        assert set(confirmed["assignments"]) == {"B", "C"}
        assert _wait_job_long(client, project, edited["job_id"])["verified_ids"] == ["A"]
        rules = before["revision"]["data"]
        rules["groups"][0]["assignments"].update(confirmed["assignments"])
        saved = good(confirm_change(client, client.post(project + "/revisions", json={
            **rules, "parent_id": edited["revision_id"], "write_combination_limits": True,
        })))
        result = _wait_job_long(client, project, saved["job_id"])
        assert result["exact"] and result["draft_scope"]["complete"]
        assert result["draft_scope"]["covered_ids"] == ["A", "B", "C"]
        final = f"{project}/revisions/{saved['revision_id']}"
        final_rules = good(client.get(final))["revision"]["data"]
        final_group, = final_rules["groups"]
        assert final_group["combinations"] == list(final_group["assignments"].values())
        assert final_rules["claims"][1]["combinations"]["series"] == [final_group["assignments"]["B"]]
        trace = good(client.get(final + "/input-traces/3"))
        terms = {item["sites"][0]: item for item in trace["assignments"][0]["terms"]}
        assert trace["status"] == "rebuilt" and terms["Ra"]["value"].startswith("F")
        word_response = client.get(final + "/word")
        assert word_response.status_code == 200
        word = Document(io.BytesIO(word_response.content))
        assert any("Ra" in p.text and "Rb" in p.text and "波浪线" in p.text for p in word.paragraphs)


def test_multi_anchor_graph_splits_a_bridge_and_keeps_explicit_combinations(tmp_path):
    old_core = "c1nccc([*:22])c1[*:14]"
    new_core = "c1nccc2c1[*:14][*:22]2"
    originals = {"A": ["[*:14]OC[*:22]"], "B": ["[*:14]NC[*:22]"]}
    records = [{"id": identifier, "key": rebuild(old_core, parts), "problems": []}
               for identifier, parts in originals.items()]
    proposal = decompose(records, new_core)
    group, = proposal["groups"]
    assert not proposal["pending"] and set(group["assignments"]) == {"A", "B"}
    assert linked_r_graph(molecule(new_core)) and not linked_r_chain(molecule(new_core))

    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "桥接拆分"}))["id"]
        csv = "id,SMILES\n" + "\n".join(f"{row['id']},{row['key']}" for row in records)
        batch = good(client.post(project + "/imports", files={"file": ("bridge.csv", csv.encode())}))["batch_id"]
        initial = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "双端桥接", "write_combination_limits": True,
            "groups": [{"name": "series", "core": old_core, "assignments": originals,
                        "combinations": list(originals.values())}],
        }))
        assert _wait_job_long(client, project, initial["job_id"])["exact"]
        edited = good(core_edit(client, f"{project}/revisions/{initial['revision_id']}/core", json={
            "group": "series", "replacement": new_core,
        }))
        outcome = _wait_job_long(client, project, edited["job_id"])
        assert outcome["exact"] and outcome["draft_scope"]["complete"]
        assert outcome["draft_scope"]["covered_ids"] == ["A", "B"]
        assert outcome["draft_scope"]["limited_groups"] == ["series"]
        path = f"{project}/revisions/{edited['revision_id']}"
        detail = good(client.get(path))
        updated, = detail["revision"]["data"]["groups"]
        assert updated["combinations"] == list(updated["assignments"].values())
        for row in records:
            assignments = updated["assignments"][row["id"]]
            assert rebuild(updated["core"], assignments) == row["key"]
            assert "[*:14]" in assignments[0] and "[*:22]" in assignments[1]
        exported = client.get(path + "/word")
        assert exported.status_code == 200
        body = "\n".join(paragraph.text for paragraph in Document(io.BytesIO(exported.content)).paragraphs)
        assert "R14" in body and "R22" in body and "本式各变量的取值须符合下列任一组限定" in body


def test_cycle_graph_rejects_acyclic_input_and_preserves_ring_stereochemistry():
    old_core = "Oc1ccc([*:14])cc1"
    new_core = "Oc1ccc([*:14]2[*:22][*:31]2)cc1"
    originals = {"A": ["[*:14]C2CC2"], "B": ["[*:14][C@H]2CO2"], "C": ["[*:14]CCC"]}
    records = [{"id": identifier, "key": rebuild(old_core, parts), "problems": []}
               for identifier, parts in originals.items()]
    graph = linked_r_graph(molecule(new_core))
    assert graph.closure and not linked_r_chain(molecule(new_core))
    assert len(linked_r_graph(molecule("Oc1ccc([*:14]23[*:22]([*:31]2)[*:42]3)cc1")).closures) == 2
    group = {"core": new_core, "assignments": originals}
    plan = graph_split_plan(group, records, graph)
    assert set(plan["assignments"]) == {"A"}
    chiral, acyclic = plan["pending_groups"]
    assert chiral["ids"] == ["B"] and len(chiral["cuts"]) == 2
    assert acyclic["ids"] == ["C"] and not acyclic["cuts"] and "环键" in acyclic["reason"]
    for cut in chiral["cuts"]:
        chosen = graph_split_plan(group, records, graph, review_cut=cut)
        assert rebuild(new_core, chosen["assignments"]["B"]) == records[1]["key"]
        assert "C" not in chosen["assignments"]
    wrong = {**records[1], "key": rebuild(old_core, ["[*:14][C@@H]2CO2"])}
    assert records[1]["key"] != wrong["key"]
    assert not graph_split_plan(group, [wrong], graph, review_cut=chiral["cuts"][0])["assignments"]
    direct = decompose(records, new_core)
    assert direct["groups"][0]["assignments"] == plan["assignments"]
    assert {item["id"] for item in direct["pending"]} == {"B", "C"}


def test_cycle_graph_can_keep_a_branch_on_a_specified_ring_variable():
    core = "Oc1ccc([*:3]2[*:8]([*:5])[*:9][*:10]2)cc1"
    key = rebuild("Oc1ccc([*:3])cc1", ["[*:3]C2C(F)CC2"])
    rows = [{"id": "A", "key": key, "problems": []}]
    result = decompose(rows, core)
    group, = result["groups"]
    assert not result["pending"]
    parts = group["assignments"]["A"]
    assert len(parts) == 5 and any(part.startswith("R5=F") for part in parts)
    assert rebuild(group["core"], parts) == key


def test_cycle_core_edit_and_review_preserve_custom_limits_and_word_endpoints(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "变量闭环核对"}))["id"]
        csv = b"id,SMILES\nA,Oc1ccc(C2CC2)cc1\nB,Oc1ccc(C2CO2)cc1\nC,Oc1ccc(C2CO2)cc1\n"
        batch = good(client.post(project + "/imports", files={"file": ("cycle.csv", csv)}))["batch_id"]
        group = {"name": "series", "core": "Oc1ccc([*:14])cc1",
                 "assignments": {"A": ["[*:14]C2CC2"], "B": ["[*:14]C2CO2"], "C": ["[*:14]C2CO2"]},
                 "combinations": [["[*:14]C2CC2"], ["[*:14]C2CO2"]]}
        initial = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "原环状片段", "groups": [group], "write_combination_limits": True,
        }))
        assert _wait_job_long(client, project, initial["job_id"])["exact"]
        edited = good(core_edit(client, f"{project}/revisions/{initial['revision_id']}/core", json={
            "group": "series", "replacement": "Oc1ccc([*:14]2[*:22][*:31]2)cc1",
        }))
        assert _wait_job_long(client, project, edited["job_id"])["verified_ids"] == ["A"]
        path = f"{project}/revisions/{edited['revision_id']}"
        split_path = path + "/linked-r-splits"
        summary = good(client.post(split_path, json={"group": "series", "summary_only": True}))
        assert summary["choices"] == 2 and summary["manual"] == 0
        pending, = good(client.post(split_path, json={"group": "series"}))["pending_groups"]
        assert pending["ids"] == ["B", "C"] and len(pending["cuts"]) == 2
        confirmed = good(client.post(split_path, json={"group": "series", "review_cut": pending["cuts"][0]}))
        assert set(confirmed["assignments"]) == {"B", "C"}
        before = good(client.get(path))["revision"]["data"]
        before["groups"][0]["assignments"].update(confirmed["assignments"])
        saved = good(client.post(project + "/revisions", json={**before, "parent_id": edited["revision_id"]}))
        outcome = _wait_job_long(client, project, saved["job_id"])
        assert outcome["exact"] and outcome["draft_scope"]["complete"]
        assert outcome["draft_scope"]["covered_ids"] == ["A", "B", "C"]
        assert not outcome["draft_scope"]["extra_examples"]
        final = f"{project}/revisions/{saved['revision_id']}"
        detail = good(client.get(final))
        rules = detail["revision"]["data"]
        assert len(rules["groups"][0]["combinations"]) == 2 and detail["stage1_draft"]["text_audit"]["ok"]
        trace = good(client.get(final + "/input-traces/3"))
        assert trace["status"] == "rebuilt" and trace["draft_coverage"] == "covered"
        exported = client.get(final + "/word")
        assert exported.status_code == 200
        body = "\n".join(paragraph.text for paragraph in Document(io.BytesIO(exported.content)).paragraphs)
        assert "图中波浪线端自左至右依次连接R22、骨架、R31" in body
        assert "本式各变量的取值须符合下列任一组限定" in body


def test_extending_a_chain_to_a_branch_keeps_confirmed_prefix_after_port_renumbering(tmp_path):
    old_core = "Oc1ccc([*:3][*:8])cc1"
    new_core = "Oc1ccc([*:3][*:8]([*:1])[*:9])cc1"
    originals = {"A": ["R3=O([*:3])[*:1]", "R8=FC(F)[*:1]"],
                 "B": ["R3=O([*:3])[*:1]", "R8=FC(Cl)[*:1]"]}
    records = [{"id": identifier, "key": rebuild(old_core, parts), "problems": []}
               for identifier, parts in originals.items()]
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "保留已确认的前段"}))["id"]
        csv = "id,SMILES\n" + "\n".join(f"{row['id']},{row['key']}" for row in records)
        batch = good(client.post(project + "/imports", files={"file": ("extension.csv", csv.encode())}))["batch_id"]
        initial = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "原串联稿",
            "groups": [{"name": "series", "core": old_core, "assignments": originals}],
        }))
        assert _wait_job_long(client, project, initial["job_id"])["exact"]
        edited = good(core_edit(client, f"{project}/revisions/{initial['revision_id']}/core", json={
            "group": "series", "replacement": new_core,
        }))
        assert _wait_job_long(client, project, edited["job_id"])["verified_ids"] == ["A"]
        path = f"{project}/revisions/{edited['revision_id']}"
        detail = good(client.get(path))
        updated, = detail["revision"]["data"]["groups"]
        port = linked_r_graph(molecule(updated["core"])).edges[0].join
        assert port != 1
        expected = "R3=" + Chem.MolToSmiles(molecule(f"O([*:3])[*:{port}]"))
        assert updated["assignments"]["A"][0] == updated["assignments"]["B"][0] == expected
        assert len(updated["assignments"]["A"]) == 4 and len(updated["assignments"]["B"]) == 2
        split_path = path + "/linked-r-splits"
        plan = good(client.post(split_path, json={"group": "series"}))
        pending, = plan["pending_groups"]
        assert pending["ids"] == ["B"] and len(pending["cuts"]) == 2
        confirmed = good(client.post(split_path, json={"group": "series", "review_cut": pending["cuts"][0]}))
        picked = confirmed["assignments"]["B"]
        assert picked[0] == expected and rebuild(updated["core"], picked) == records[1]["key"]


def test_extend_existing_chain_preserves_first_cut_groups_ambiguity_and_exports(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "串联拆分隔离项目"}))["id"]
        csv_data = b"id,SMILES\nA,Oc1ccc(OCN)cc1\nB,Oc1ccc(OCCN)cc1\nC,Oc1ccc(OCCN)cc1\n"
        batch = good(client.post(project + "/imports", files={"file": ("chain.csv", csv_data, "text/csv")}))["batch_id"]
        mapped = "Oc1ccc([*:3][*:8])cc1"
        old_edge, = linked_r_chain(molecule(mapped))
        old_join = old_edge.join
        prior = {"A": [f"R3=O([*:3])[*:{old_join}]", f"R8=NC[*:{old_join}]"],
                 "B": [f"R3=O([*:3])[*:{old_join}]", f"R8=NCC[*:{old_join}]"]}
        prior["C"] = prior["B"]
        saved = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "双变量基础稿",
            "groups": [{"name": "式 I", "core": mapped, "assignments": prior}],
        }))
        assert _wait_job_long(client, project, saved["job_id"])["exact"]
        base = f"{project}/revisions/{saved['revision_id']}"
        # Use internal R1 for the new site to exercise remapping of the old join number.
        replacement = "Oc1ccc([*:3][*:8][*:1])cc1"
        core = molecule(replacement)
        for atom in core.GetAtoms():
            if atom.GetAtomMapNum() in (8, 1):
                atom.SetProp("atomLabel", {8: "R3a", 1: "R3b"}[atom.GetAtomMapNum()])
        edited = good(core_edit(client, base + "/core", json={"group": "式 I", "replacement": serialize_draft_mol(core)}))
        assert _wait_job_long(client, project, edited["job_id"])["verified_ids"] == ["A"]
        path = f"{project}/revisions/{edited['revision_id']}"
        detail = good(client.get(path))
        issue, = detail["stage1_draft"]["text_audit"]["issues"]
        assert issue.endswith("请定义 R3b 的取值和连接端点。")
        rules = detail["revision"]["data"]
        group, = rules["groups"]
        edges = linked_r_chain(molecule(group["core"]))
        assert edges[0].join != old_join
        assert all(f"R3=O([*:{edges[0].join}])[*:3]" in parts for parts in group["assignments"].values())
        catalog = good(client.post(path + "/linked-r-splits", json={"group": "式 I"}))
        pending, = catalog["pending_groups"]
        assert catalog["preserved"] == 1 and pending["ids"] == ["B", "C"]
        assert pending["sites"] == ["R8", "R1"] and len(pending["cuts"]) == 2
        counts = good(client.post(path + "/linked-r-splits", json={"group": "式 I", "summary_only": True}))
        assert counts == {"pending": 2, "choices": 2, "manual": 0, "ready": 0, "missing_sites": ["R1"]}
        ai_request = {"group": "式 I", "ai_assign": True, "instruction": "R3a 保留一个碳"}
        monkeypatch.setattr(workbuddy_sdk, "available", lambda: False)
        assert client.post(path + "/linked-r-splits", json=ai_request).status_code == 400
        monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)

        def make_suggestion(prompt, **kwargs):
            assert '"sites":["R3a","R3b"]' in prompt and "R3a 保留一个碳" in prompt
            assert '"ids"' not in prompt
            return '{"choices":{"F1":1,"unused":999},"summary":"同类片段统一保留骨架侧一段。"}', {}

        monkeypatch.setattr(workbuddy_sdk, "complete", make_suggestion)
        suggested = good(client.post(path + "/linked-r-splits", json=ai_request))
        assert set(suggested["assignments"]) == {"B", "C"}
        assert suggested["remaining_groups"] == 0 and len(suggested["recommendations"]) == 1
        assert good(client.get(path))["revision"]["data"] == rules
        monkeypatch.setattr(workbuddy_sdk, "complete", lambda *args, **kwargs: ('{"choices":{"F1":999}}', {}))
        rejected = good(client.post(path + "/linked-r-splits", json=ai_request))
        assert not rejected["assignments"] and rejected["remaining_groups"] == 1
        request = {"group": "式 I", "assignments": {key: group["assignments"][key] for key in pending["ids"]}}
        invalid = good(client.post(path + "/linked-r-splits", json={**request, "review_cut": ["C", "N"]}))
        assert not invalid["assignments"]
        confirmed = good(client.post(path + "/linked-r-splits", json={**request, "review_cut": pending["cuts"][0]}))
        assert set(confirmed["assignments"]) == {"B", "C"}
        group["assignments"].update(confirmed["assignments"])
        final = good(client.post(project + "/revisions", json={**rules, "parent_id": edited["revision_id"]}))
        outcome = _wait_job_long(client, project, final["job_id"])
        assert outcome["exact"] and outcome["verified_ids"] == ["A", "B", "C"]
        final_path = f"{project}/revisions/{final['revision_id']}"
        reopened = good(client.get(final_path))["stage1_draft"]
        assert reopened["text_audit"]["ok"], reopened["text_audit"]
        assert next(block for block in reopened["body"] if block["kind"] == "formula")["linked_sites"] == ["R3", "R3a", "R3b"]
        word = client.get(final_path + "/word")
        assert word.status_code == 200, word.text
        document = Document(io.BytesIO(word.content))
        assert all(any(f"，{site}" in p.text for p in document.paragraphs) for site in ("R3", "R3a", "R3b"))
        normal = document.styles["Normal"]
        assert normal.font.name == "Times New Roman" and normal.font.size.pt == 12
        assert normal.element.rPr.rFonts.get(qn("w:eastAsia")) == "宋体"
        assert normal.paragraph_format.line_spacing == 1.25
        for variable in ("R3", "R3a", "R3b"):
            mention = re.compile(rf"(?<![A-Za-z0-9]){variable}(?![A-Za-z0-9])")
            assert any(mention.search(paragraph.text) and
                       any(run.text == variable[1:] and run.font.superscript for run in paragraph.runs)
                       for paragraph in document.paragraphs)


@pytest.mark.parametrize("scenario", ["applied", "failed", "stale"])
def test_save_automatically_resolves_chain_without_overwriting_newer_draft(tmp_path, monkeypatch, scenario):
    (tmp_path / CHAIN_AI_SETTING).touch()
    started, resume = Event(), Event()
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)

    def complete(prompt, **kwargs):
        assert kwargs["before_send"]()
        started.set()
        assert resume.wait(10)
        assert kwargs["before_send"]() is (scenario != "stale")
        assert kwargs["priority"] == workbuddy_sdk.PRIORITY_BACKGROUND
        assert kwargs["timeout"] == 300 and 0 < kwargs["deadline"] - time.monotonic() <= 300
        assert kwargs["profile"] == "standard" and kwargs["retries"] == 0
        if scenario == "failed":
            raise workbuddy_sdk.WorkBuddySDKError("模型暂时不可用。")
        return '{"classes":[{"families":["P1"],"label":"近端碳后","reason":"按连接位置统一切开"}]}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "自动归属隔离项目"}))["id"]
        inputs = b"id,SMILES\nA,Oc1ccc(OCN)cc1\nB,Oc1ccc(OCCN)cc1\nC,Oc1ccc(OCCN)cc1\n"
        batch = good(client.post(project + "/imports", files={"file": ("auto.csv", inputs, "text/csv")}))["batch_id"]
        first = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "原双变量稿", "groups": [{
                "name": "式 I", "core": "Oc1ccc([*:3][*:8])cc1", "assignments": {
                    "A": ["R3=O([*:1])[*:3]", "R8=NC[*:1]"],
                    "B": ["R3=O([*:1])[*:3]", "R8=NCC[*:1]"],
                    "C": ["R3=O([*:1])[*:3]", "R8=NCC[*:1]"],
                },
            }],
        }))
        assert _wait_job_long(client, project, first["job_id"])["exact"]
        base = f"{project}/revisions/{first['revision_id']}"
        try:
            saved = good(core_edit(client, base + "/core", allow_external=True, json={"group": "式 I", "replacement": "Oc1ccc([*:3][*:8][*:9])cc1"}))
            assert started.wait(5)
            model_job = good(client.get(f"{project}/jobs/{saved['chain_ai_job_id']}"))
            assert model_job["progress"] == "正在等待 WorkBuddy 返回归类建议"
            assert model_job["timing"]["completed"] == model_job["timing"]["total"] == 0
            source = f"{project}/revisions/{saved['revision_id']}"
            assert _wait_job_long(client, project, saved["job_id"])["verified_ids"] == ["A"]
            assert good(client.get(project))["project"]["head_id"] == saved["revision_id"]
            if scenario == "stale":
                newer = good(restore_revision(client, base + "/restore"))
                assert _wait_job_long(client, project, newer["job_id"])["exact"]
        finally:
            resume.set()

        if scenario == "failed":
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                job = good(client.get(f"{project}/jobs/{saved['chain_ai_job_id']}"))
                if job["status"] == "failed":
                    break
                time.sleep(.05)
            assert job["status"] == "failed" and job["error"] == "模型暂时不可用。"
            assert good(client.get(project))["project"]["head_id"] == saved["revision_id"]
        else:
            result = _wait_job_long(client, project, saved["chain_ai_job_id"])
            head = good(client.get(project))["project"]["head_id"]
            if scenario == "applied":
                assert result["status"] == "ready" and result["assigned"] == 2
                model_job = good(client.get(f"{project}/jobs/{saved['chain_ai_job_id']}"))
                assert model_job["timing"]["completed"] == model_job["timing"]["total"] == 2
                assert head == saved["revision_id"]
                ready = good(client.get(source))["linked_chain_report"]
                assert len(ready["classes"]) == 1 and set(ready["classes"][0]["ids"]) == {"B", "C"}
                path = source + "/linked-r-splits/apply-ai"
                assert client.post(path, json={"job_id": saved["chain_ai_job_id"], "class_ids": ["unknown"]}).status_code == 400
                adopted = good(client.post(path, json={"job_id": saved["chain_ai_job_id"]}))
                assert _wait_job_long(client, project, adopted["job_id"])["exact"]
                head = good(client.get(project))["project"]["head_id"]
                current = good(client.get(f"{project}/revisions/{head}"))
                assert head == adopted["revision_id"]
                assert current["linked_chain_report"]["status"] == "applied"
                assert current["revision"]["parent_id"] == saved["revision_id"]
                assert current["job"]["result"]["verified_ids"] == ["A", "B", "C"]
                assert client.post(path, json={"job_id": saved["chain_ai_job_id"]}).status_code == 409
            else:
                assert head == newer["revision_id"] and result["status"] == "stale" and result["assigned"] == 0
        assert good(client.get(source))["job"]["result"]["verified_ids"] == ["A"]


def test_chain_retains_ring_as_a_second_formula_and_fills_unique_terminal_hydrogen(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "原通式保留验证"}))["id"]
        csv_data = b"id,SMILES\nA,Oc1ccc(OCN)cc1\nB,Oc1ccc(OC)cc1\nC,Oc1ccc(OC2CC2)cc1\n"
        batch = good(client.post(project+"/imports", files={"file": ("old.csv", csv_data, "text/csv")}))["batch_id"]
        core = "Oc1ccc([*:3][*:8])cc1"
        first = good(client.post(project+"/revisions", json={
            "batch_id": batch, "stage": 1, "title": "原双变量稿", "groups": [{
                "name": "式 I", "core": core, "assignments": {
                    "A": ["R3=O([*:1])[*:3]", "R8=NC[*:1]"],
                    "B": ["R3=O([*:1])[*:3]", "R8=C[*:1]"],
                    "C": ["R3=O([*:1])[*:3]", "R8=C1CC1[*:1]"],
                },
            }],
        }))
        assert _wait_job_long(client, project, first["job_id"])["exact"]
        edited = good(core_edit(client, f"{project}/revisions/{first['revision_id']}/core", json={
            "group": "式 I", "replacement": "Oc1ccc([*:3][*:8][*:9])cc1",
        }))
        outcome = _wait_job_long(client, project, edited["job_id"])
        assert outcome["verified_ids"] == ["A", "B"] and outcome["missing_ids"] == ["C"]
        path = f"{project}/revisions/{edited['revision_id']}"
        hydrogen = good(client.get(path + "/input-traces/3"))
        assert hydrogen["status"] == "rebuilt"
        assert hydrogen["listed_coverage"] == "covered"
        term, = [item for item in hydrogen["assignments"][0]["terms"] if item["sites"] == ["R9"]]
        assert term["kind"] == "hydrogen" and term["alignment"] == "unique"
        source = molecule(hydrogen["source"]["raw"])
        anchor, = term["attachment_atoms"]
        assert source.GetAtomWithIdx(anchor).GetAtomicNum() == 6

        partial = good(client.get(path + "/input-traces/4"))
        assert partial["source"]["id"] == "C" and partial["status"] == "rebuild_failed"
        assert partial["listed_coverage"] == "not_listed"
        assert partial["assignments"][0]["missing_sites"] == ["R9"]
        old_fragment, = [part for part in partial["previous_assignment"]["terms"] if part["sites"] == ["R8"]]
        assert molecule(old_fragment["value"]).GetRingInfo().NumRings() == 1
        assert old_fragment["alignment"] == "unique" and len(old_fragment["atom_indices"]) == 3
        assert partial["previous_assignment"]["revision_id"] == first["revision_id"]
        assert client.get(path + "/input-traces/5").status_code == 404
        split_path = path + "/linked-r-splits"
        summary = good(client.post(split_path, json={"group": "式 I", "summary_only": True}))
        assert summary["retainable"] == 1
        plan = good(client.post(split_path, json={"group": "式 I"}))
        ring_group, = plan["pending_groups"]
        assert ring_group["ids"] == ["C"] and not ring_group["cuts"]
        assert len(ring_group["ring_hydrogen_cuts"]) > 1
        chosen = good(client.post(split_path, json={
            "group": "式 I", "review_cut": ring_group["ring_hydrogen_cuts"][0],
        }))
        assert set(chosen["assignments"]) == {"C"} and not chosen["pending_groups"]
        assert any(part.startswith("R9=[H]") for part in chosen["assignments"]["C"])
        monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
        monkeypatch.setattr(workbuddy_sdk, "complete", lambda *_args, **_kwargs: ('{"choices":{"F1":1}}', {}))
        advice = good(client.post(split_path, json={"group": "式 I", "ai_assign": True, "review_exceptions": True}))
        assert advice["assignments"] == chosen["assignments"]
        assert advice["recommendations"][0]["kind"] == "ring_hydrogen"
        expected_prefix = next(part for part in partial["assignments"][0]["terms"] if part["sites"] == ["R3"])
        assert expected_prefix["term"] in chosen["assignments"]["C"]
        result = plan["retained_formula"]
        assert set(result["extended"]["assignments"]) == {"A", "B"}
        assert set(result["original"]["assignments"]) == {"C"}
        assert any(part.startswith("R9=[H]") for part in result["extended"]["assignments"]["B"])
        rules = good(client.get(path))["revision"]["data"]
        confirmed = good(client.post(project+"/revisions", json={
            **rules, "parent_id": edited["revision_id"], "groups": [result["extended"], result["original"]],
        }))
        assert _wait_job_long(client, project, confirmed["job_id"])["exact"]
        assert good(client.get(f"{project}/revisions/{confirmed['revision_id']}"))["stage1_draft"]["text_audit"]["ok"]


def test_chain_offers_middle_single_bond_and_traces_the_saved_choice(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "可省略连接基"}))["id"]
        csv_data = b"id,SMILES\nA,Oc1ccc(CF)cc1\nB,Oc1ccc(CF)cc1\n"
        batch = good(client.post(project + "/imports", files={"file": ("optional.csv", csv_data)}))["batch_id"]
        core = "Oc1ccc([*:3][*:8])cc1"
        edge, = linked_r_chain(molecule(core))
        parts = [f"R3=C([*:{edge.anchor}])[*:{edge.join}]", f"R8=F[*:{edge.join}]"]
        first = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "原通式", "groups": [{
                "name": "式 I", "core": core, "assignments": {"A": parts, "B": parts},
            }],
        }))
        assert _wait_job_long(client, project, first["job_id"])["exact"]
        path = f"{project}/revisions/{first['revision_id']}"
        edited = good(core_edit(client, path + "/core", json={
            "group": "式 I", "replacement": "Oc1ccc([*:3][*:8][*:9])cc1",
        }))
        assert not _wait_job_long(client, project, edited["job_id"])["verified_ids"]
        path = f"{project}/revisions/{edited['revision_id']}"
        preview = good(client.post(path + "/linked-r-splits", json={"group": "式 I"}))
        assert not preview["assignments"]
        pending, = preview["pending_groups"]
        assert pending["ids"] == ["A", "B"] and pending["sites"] == ["R8", "R9"]
        cut, = pending["optional_bond_cuts"]
        assert cut[1].startswith("F")
        request = {"group": "式 I", "ai_assign": True, "review_exceptions": True}
        monkeypatch.setattr(workbuddy_sdk, "available", lambda: False)
        assert client.post(path + "/linked-r-splits", json=request).status_code == 400
        monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)

        def suggest_optional_bond(prompt, **kwargs):
            assert '"candidate_kinds":["single_bond"]' in prompt
            assert '"reason":"候选可用单键代替相连变量' in prompt
            assert '"ids"' not in prompt
            return '{"choices":{"F1":1,"F999":99},"summary":"保留前段并核对单键"}', {}

        monkeypatch.setattr(workbuddy_sdk, "complete", suggest_optional_bond)
        suggested = good(client.post(path + "/linked-r-splits", json=request))
        advice, = suggested["recommendations"]
        assert advice["kind"] == "single_bond" and advice["cut"] == cut
        assert set(suggested["assignments"]) == {"A", "B"}
        assert not _wait_job_long(client, project, edited["job_id"])["verified_ids"]
        monkeypatch.setattr(workbuddy_sdk, "complete", lambda *_args, **_kwargs: ('{"choices":{"F1":2}}', {}))
        assert not good(client.post(path + "/linked-r-splits", json=request))["assignments"]
        invalid = good(client.post(path + "/linked-r-splits", json={
            "group": "式 I", "review_cut": [cut[0].replace("-", "="), cut[1]],
        }))
        assert not invalid["assignments"]
        picked = good(client.post(path + "/linked-r-splits", json={"group": "式 I", "review_cut": cut}))
        assert set(picked["assignments"]) == {"A", "B"}
        draft = good(client.get(path))["revision"]["data"]
        original = draft["groups"][0]["assignments"]["A"]
        assert picked["assignments"]["A"][0] == original[0]
        draft["groups"][0]["assignments"] = picked["assignments"]
        saved = good(client.post(project + "/revisions", json={
            **draft, "parent_id": edited["revision_id"], "write_combination_limits": True,
        }))
        outcome = _wait_job_long(client, project, saved["job_id"])
        assert outcome["exact"] and outcome["draft_scope"]["covered_ids"] == ["A", "B"]
        assert outcome["draft_scope"]["limited_groups"] == ["式 I"]
        final_path = f"{project}/revisions/{saved['revision_id']}"
        trace = good(client.get(final_path + "/input-traces/2"))
        direct, = [term for term in trace["assignments"][0]["terms"] if term["kind"] == "single_bond"]
        source = molecule(trace["source"]["raw"])
        bond = source.GetBondWithIdx(direct["bond_indices"][0])
        assert sorted(atom.GetAtomicNum() for atom in (bond.GetBeginAtom(), bond.GetEndAtom())) == [6, 9]
        assert direct["attachment_atoms"] == sorted([bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()])
        word = Document(io.BytesIO(client.get(final_path + "/word").content))
        assert any("R8为单键" in paragraph.text for paragraph in word.paragraphs)
        assert any(paragraph.text.startswith("1）") and "R8为单键，R9为氟" in paragraph.text
                   for paragraph in word.paragraphs)


def test_ai_terminal_hydrogen_rule_builds_a_new_cut_and_checks_every_input(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "末端环新切法"}))["id"]
        source = "Oc1ccc(OC2CCCCC2)cc1"
        csv = f"id,SMILES\nprivate-A,{source}\nprivate-B,{source}\n".encode()
        batch = good(client.post(project + "/imports", files={"file": ("ring.csv", csv)}))["batch_id"]
        initial = good(client.post(project + "/revisions", json={
            "batch_id": batch, "stage": 1, "title": "原通式",
            "groups": [{"name": "series", "core": "Oc1ccc([*:3])cc1",
                        "assignments": {identifier: ["[*:3]OC2CCCCC2"] for identifier in ("private-A", "private-B")}}],
        }))
        assert _wait_job_long(client, project, initial["job_id"])["exact"]
        core = "Oc1ccc([*:3][*:8][*:9])cc1"
        edited = good(core_edit(client, f"{project}/revisions/{initial['revision_id']}/core", json={
            "group": "series", "replacement": core,
        }))
        assert not _wait_job_long(client, project, edited["job_id"])["verified_ids"]
        current = f"{project}/revisions/{edited['revision_id']}"
        path = current + "/linked-r-splits"
        monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
        catalog = good(client.post(path, json={"group": "series"}))
        assert catalog["terminal_rule_available"]
        row, = catalog["pending_groups"]
        assert not row["cuts"] and not row.get("ring_hydrogen_cuts") and row["optional_bond_cuts"]

        def propose(prompt, **kwargs):
            assert "private-A" not in prompt and "private-B" not in prompt
            entry, = [json.loads(line) for line in prompt.splitlines() if line.startswith('{"group"')]
            assert set(entry["candidate_kinds"]) == {"single_bond"}
            terminal, = entry["terminal_paths"]
            return json.dumps({"rules": {entry["group"]: {
                "path": terminal["path"], "atom": terminal["ring_atoms"][0],
            }}}), {}

        monkeypatch.setattr(workbuddy_sdk, "complete", propose)
        request = {"group": "series", "ai_assign": True, "review_exceptions": True}
        advice = good(client.post(path, json=request))
        recommendation, = advice["recommendations"]
        assert recommendation["kind"] == "terminal_ring_hydrogen"
        assert recommendation["cut"] not in row["optional_bond_cuts"]
        assert recommendation["cut"][2] == "[H][*:2]"
        assert advice["remaining_groups"] == 0
        assert set(advice["assignments"]) == {"private-A", "private-B"}
        assert all(rebuild(core, parts) == identity(molecule(source)) for parts in advice["assignments"].values())
        assert not _wait_job_long(client, project, edited["job_id"])["verified_ids"]

        for invalid in (
            {"path": True, "atom": 2}, {"path": 1, "atom": 999}, {"path": 1, "atom": 2, "smiles": "O"},
        ):
            monkeypatch.setattr(workbuddy_sdk, "complete", lambda *_args, **_kwargs: (
                json.dumps({"rules": {"F1": invalid}}), {},
            ))
            rejected = good(client.post(path, json=request))
            assert not rejected["assignments"] and rejected["remaining_groups"] == 1

        distinct = good(client.get(current))["revision"]["data"]
        distinct["groups"][0]["assignments"] = advice["assignments"]
        saved = good(client.post(project + "/revisions", json={**distinct, "parent_id": edited["revision_id"]}))
        outcome = _wait_job_long(client, project, saved["job_id"])
        assert outcome["exact"] and outcome["draft_scope"]["covered_ids"] == ["private-A", "private-B"]
        final_path = f"{project}/revisions/{saved['revision_id']}"
        assert good(client.get(final_path))["stage1_draft"]["text_audit"]["ok"]
        exported = client.get(final_path + "/word")
        assert exported.status_code == 200
        word = Document(io.BytesIO(exported.content))
        assert any("R9" in paragraph.text and ("H" in paragraph.text or "氢" in paragraph.text)
                   for paragraph in word.paragraphs)
        assert client.post(path, json=request).status_code == 409


def test_consecutive_optional_linkers_preserve_chirality_and_reject_double_bond_skips():
    core = "N[C@@H](C)[*:3][*:8][*:9][*:10]"
    first, second, third = linked_r_chain(molecule(core))
    parts = [
        f"R3=[*:{first.anchor}]-[*:{first.join}]",
        f"R8=[*:{second.anchor}]-[*:{second.join}]",
        f"R9=[*:{third.anchor}]O[*:{third.join}]",
        f"R10=C[*:{third.join}]",
    ]
    assert rebuild(core, parts) == identity(molecule("N[C@@H](C)OC"))

    double_core = "Oc1ccc([*:3][*:8]=[*:9])cc1"
    _, edge = linked_r_chain(molecule(double_core))
    cuts, _ = chain_candidates(f"F[*:{edge.anchor}]", (edge,), optional_bond=True)
    assert not cuts


def test_hzx_146_position_split_covers_all_146_in_one_click_and_rewrites_draft(tmp_path, monkeypatch):
    """On real datasets/HZX_146.csv, position-based splitting covers 146/146 with heterogeneous rings unified in 1 click."""
    csv_path = historical_input("HZX_146.csv")
    with csv_path.open(encoding="utf-8-sig") as handle:
        raw_rows = list(csv.DictReader(handle))
    assert len(raw_rows) == 146

    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "HZX Position Split"}))["id"]
        imported = good(client.post(
            f"{project}/imports",
            files={"file": ("HZX_146.csv", csv_path.read_bytes(), "text/csv")},
        ))
        batch_id = imported["batch_id"]

        # Build the exact 146-molecule total formula group (X1=CH/N, X2=O/S, R1..R4).
        total_core = "C(#C[*:1])c1c([*:2])c2cnc([*:3])[cH:1]c2n([*:4])c1=[O:2]"
        concrete_cores = [
            ("C(#C[*:1])c1c([*:2])c2cnc([*:3])cc2n([*:4])c1=O", ["X1=CH", "X2=O"]),
            ("C(#C[*:1])c1c([*:2])c2cnc([*:3])nc2n([*:4])c1=O", ["X1=N", "X2=O"]),
            ("C(#C[*:1])c1c([*:2])c2cnc([*:3])cc2n([*:4])c1=S", ["X1=CH", "X2=S"]),
            ("C(#C[*:1])c1c([*:2])c2cnc([*:3])nc2n([*:4])c1=S", ["X1=N", "X2=S"]),
        ]
        recs = [{"id": r.get("no.") or r.get("id") or str(i),
                 "key": identity(molecule(r["SMILES"])), "problems": []}
                for i, r in enumerate(raw_rows, 1)]
        assignments = {}
        for core_c, x_parts in concrete_cores:
            dec = decompose(recs, core_c)
            for grp in dec["groups"]:
                for mid, parts in grp["assignments"].items():
                    assignments[mid] = [*x_parts, *parts]
        assert len(assignments) == 146

        saved = good(client.post(f"{project}/revisions", json={
            "batch_id": batch_id,
            "stage": 1,
            "title": "HZX 基础总通式",
            "scope": "finite",
            "groups": [{
                "name": "式 I",
                "core": total_core,
                "x_sites": 2,
                "atom_choices": {"X1": ["CH", "N"], "X2": ["O", "S"]},
                "assignments": assignments,
            }],
        }))
        assert _wait_job_long(client, project, saved["job_id"])["exact"]
        rev1 = saved["revision_id"]

        # Both "after first unit" and "before last unit" cover all 146.
        # Coverage cannot decide the 142 conflicting assignments.
        linked_core = molecule("C(#C[*:1])c1c([*:2])c2cnc([*:3][*:5])[cH:1]c2n([*:4])c1=[O:2]")
        new_site = next(atom for atom in linked_core.GetAtoms() if atom.GetAtomMapNum() == 5)
        new_site.SetProp("atomLabel", "R3a")
        edited = good(core_edit(client, f"{project}/revisions/{rev1}/core", json={
            "group": "式 I",
            "replacement": serialize_draft_mol(linked_core),
            "format": "smiles",
        }))
        initial = _wait_job_long(client, project, edited["job_id"])
        assert not initial["exact"] and len(initial["verified_ids"]) == 4
        assert len(initial["missing_ids"]) == 142
        pending_path = f"{project}/revisions/{edited['revision_id']}"
        pending = good(client.post(pending_path + "/linked-r-splits", json={"group": "式 I"}))
        assert pending["preserved"] == 4 and pending["remaining"] == 142
        assert {key for row in pending["pending_groups"] for key in row["ids"]} == set(initial["missing_ids"])
        by_strategy = {r["id"]: r["matching"] for r in pending["position_strategies"]}
        assert by_strategy["after_unit_1"] == by_strategy["after_first_ring"] == 142
        # Exactly one equal-weight fork has two distinct distal cuts. It must
        # remain undecided, while the proximal cut below stays unambiguous.
        assert by_strategy["before_last_unit"] == 141
        distal = good(client.post(pending_path + "/linked-r-splits", json={
            "group": "式 I", "strategy": "before_last_unit",
        }))
        unresolved, = distal["pending"]
        assert "等重" in unresolved["reason"]
        assert unresolved["id"] not in distal["assignments"]
        assert set(distal["assignments"]) | {unresolved["id"]} == set(initial["missing_ids"])
        selected = good(client.post(pending_path + "/linked-r-splits", json={
            "group": "式 I", "strategy": "after_unit_1",
        }))
        assert set(selected["assignments"]) == set(initial["missing_ids"])
        rules = good(client.get(pending_path))["revision"]["data"]
        original, = rules["groups"]
        chosen = {**original, "assignments": {**original["assignments"], **selected["assignments"]}}
        adoption = client.post(project + "/revisions", json={
            **rules, "parent_id": edited["revision_id"], "groups": [chosen],
        })
        assert adoption.status_code == 409
        assert adoption.json()["detail"]["strict"]["after"] == 146
        adopted = good(confirm_change(client, adoption))
        job2 = _wait_job_long(client, project, adopted["job_id"])
        assert job2["exact"] and len(job2["verified_ids"]) == 146, job2
        rev2 = adopted["revision_id"]

        # Catalog on already-split rev2 still exposes all position strategies for 1-click switching!
        catalog = good(client.post(f"{project}/revisions/{rev2}/linked-r-splits", json={"group": "式 I"}))
        assert catalog["preserved"] == 146
        assert catalog["remaining"] == 0
        strat_ids = [s["id"] for s in catalog["position_strategies"]]
        assert "after_first_ring" in strat_ids
        assert "after_unit_1" in strat_ids
        assert "before_last_unit" in strat_ids
        ring_strat = next(s for s in catalog["position_strategies"] if s["id"] == "after_first_ring")
        assert ring_strat["matching"] == 142
        assert 15 <= ring_strat["unique_near_count"] <= 40  # ~26 distinct [linker + ring 1] structures!
        assert 50 <= ring_strat["unique_far_count"] <= 100  # ~82 distinct distal substituents!

        # 1-click switch to after_unit_1 via remerge=True + strategy="after_unit_1"
        switched = good(client.post(f"{project}/revisions/{rev2}/linked-r-splits", json={
            "group": "式 I",
            "remerge": True,
            "strategy": "after_unit_1",
        }))
        assert len(switched["assignments"]) == 146
        assert not switched["pending"]
        assert switched["stats"]["unique_near"] == 4  # -NH-, -O-, -NH-CH2-, -NH-C(=O)-

        strict = good(client.post(f"{project}/revisions/{rev2}/linked-r-splits", json={
            "group": "式 I", "remerge": True, "strategy": "after_first_ring",
        }))
        pending_ids = {mid for row in strict["pending_groups"] for mid in row["ids"]}
        assert len(pending_ids) == 4
        assert pending_ids.isdisjoint(strict["assignments"])
        assert len(strict["assignments"]) == 142
        assert set(strict["assignments"]) | pending_ids == assignments.keys()

        # Exercise explicit selection only. Several ring positions round-trip;
        # this fixture checks that every candidate retains the same molecule.
        complete_assignments = dict(strict["assignments"])
        for pending_group in strict["pending_groups"]:
            hydrogen_cuts = [cut for cut in pending_group["cuts"] if cut.get("kind") == "ring_hydrogen"]
            assert len(hydrogen_cuts) > 1
            assert pending_group["original"]
            original_assignments = {identifier: strict["merged_assignments"][identifier]
                                    for identifier in pending_group["ids"]}
            for index, cut in enumerate(hydrogen_cuts):
                assert cut["far"].startswith("[H]")
                reviewed = good(client.post(f"{project}/revisions/{rev2}/linked-r-splits", json={
                    "group": "式 I", "assignments": original_assignments, "review_cut": [cut["near"], cut["far"]],
                }))
                assert reviewed["assignments"].keys() == original_assignments.keys()
                assert not reviewed["pending_groups"]
                if index == 0:
                    complete_assignments.update(reviewed["assignments"])

        def choose_ring_candidates(prompt, **kwargs):
            options = [json.loads(line) for line in prompt.splitlines() if line.startswith('{"group"')]
            assert len(options) == len(strict["pending_groups"])
            distances, = [json.loads(line)["anchor_bonds"] for line in prompt.splitlines()
                          if line.startswith('{"anchor_bonds"')]
            for row in options:
                assert set(row["candidate_kinds"]) == {"ring_hydrogen"}
                expected = []
                for near, _ in row["candidates"]:
                    mol = molecule(near)
                    a, b = [atom.GetNeighbors()[0].GetIdx() for atom in mol.GetAtoms() if not atom.GetAtomicNum()]
                    expected.append(len(Chem.GetShortestPath(mol,a,b))-1 if a != b else 0)
                assert distances[row["group"]] == expected
                assert "ids" not in row
            return json.dumps({"choices": {row["group"]: 1 for row in options}}), {}

        monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
        monkeypatch.setattr(workbuddy_sdk, "complete", choose_ring_candidates)
        advice = good(client.post(f"{project}/revisions/{rev2}/linked-r-splits", json={
            "group": "式 I", "ai_assign": True, "review_exceptions": True,
            "assignments": {mid: strict["merged_assignments"][mid] for mid in pending_ids},
        }))
        assert advice["assignments"] == {mid: complete_assignments[mid] for mid in pending_ids}
        assert advice["remaining_groups"] == 0

        # Verify draft & Word export on rev2.
        detail = good(client.get(f"{project}/revisions/{rev2}"))
        draft = detail["stage1_draft"]
        assert draft["text_audit"]["ok"], draft["text_audit"]
        texts = [b["text"] for b in draft["body"] if b["kind"] == "text"]
        assert any("R3选自" in t for t in texts)
        assert any("R3a选自" in t for t in texts)

        word = client.get(f"{project}/revisions/{rev2}/word")
        assert word.status_code == 200
        doc = Document(io.BytesIO(word.content))
        body_text = "\n".join(p.text for p in doc.paragraphs)
        assert "R3选自" in body_text and "R3a选自" in body_text

        # Test a single finite draft assembled from explicit trial choices.
        # The round-trip check does not select the intended patent positions.
        rules = detail["revision"]["data"]
        checked = good(confirm_change(client, client.post(project+"/revisions", json={
            **rules, "parent_id": rev2, "groups": [{**rules["groups"][0], "assignments": complete_assignments}],
        })))
        coverage = _wait_job_long(client, project, checked["job_id"])
        assert coverage["exact"] and len(coverage["verified_ids"]) == 146
        assert len(coverage["draft_scope"]["covered_ids"]) == 146
        assert coverage["draft_scope"]["extra_examples"]
        completed = good(client.get(f"{project}/revisions/{checked['revision_id']}"))["stage1_draft"]
        assert len(completed["structures"]) == 1 and completed["text_audit"]["ok"]

        constrained = good(client.post(project+"/revisions", json={
            **rules, "parent_id": checked["revision_id"], "write_combination_limits": True,
            "groups": [{**rules["groups"][0], "assignments": complete_assignments}],
        }))
        strict = _wait_job_long(client, project, constrained["job_id"])["draft_scope"]
        assert strict["complete"] and strict["limited_groups"] == ["式 I"]
        assert len(strict["covered_ids"]) == 146 and not strict["extra_examples"]
        constrained_path = f"{project}/revisions/{constrained['revision_id']}"
        authored = good(client.get(constrained_path))["stage1_draft"]
        assert authored["text_audit"]["ok"]
        assert any(block.get("role") == "choice" and "R3a" in block["text"] for block in authored["body"])

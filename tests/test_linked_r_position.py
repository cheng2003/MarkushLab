import csv
import io
import time
from pathlib import Path
from threading import Event

import pytest
from docx import Document
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

from markush import workbuddy_sdk
from markush.app import create_app
from markush.chemistry import decompose, identity, molecule, rebuild, serialize_draft_mol
from markush.linked_r_batch import (
    CHAIN_AI_SETTING,
    ai_split_linked_r,
    apply_position_split,
    apply_review_cut,
    auto_split_linked_r,
    batch_split,
    chain_split_plan,
    classify_chain_cuts,
    linked_r_chain,
    segment_fragment_units,
    split_connection,
)
from test_workflow import HEADERS, PASSWORD, good, login, wait_job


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


def test_multi_unit_position_strategies_and_ai_assign_unify_heterogeneous_rings():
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
    candidate, = pending_group["cuts"]
    selected = {**repeated, "assignments": {mid: repeated["assignments"][mid] for mid in pending_group["ids"]}}
    invalid = apply_review_cut(selected, repeated_records, (candidate["near"], "C"))
    assert not invalid["assignments"]
    applied = apply_review_cut(selected, repeated_records, (candidate["near"], candidate["far"]))
    assert set(applied["assignments"]) == {"A5", "A6"}
    assert not applied["pending_groups"]

    # AI assign: 2-unit molecule A5 deterministic + 3+ unit A1..A4 assigned cleanly with 100% rebuild exactness.
    ai_res = ai_split_linked_r(group, records, instruction="连接基和第一个环归 R3，外侧基团归 R5")
    assert len(ai_res["assignments"]) == 5
    assert not ai_res["pending"]
    assert ai_res["stats"]["two_unit"] == 1
    assert ai_res["stats"]["multi_unit"] == 4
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
        assert client.post(path + "/fragment", json={**body, "linked_site": 8}).status_code == 404
        edited = good(client.post(path + "/fragment", json=body))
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
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)

    def complete(prompt, **kwargs):
        assert "R5 保留 N" in prompt and "private-" not in prompt
        assert '"family":"P1"' in prompt and '"count":2' in prompt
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
        edited = good(client.post(base + "/core", json={"group": "式 I", "replacement": serialize_draft_mol(core)}))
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
            paragraph = next(item for item in document.paragraphs if f"，{variable}" in item.text)
            assert any(run.text == "3" and run.font.superscript for run in paragraph.runs)


@pytest.mark.parametrize("scenario", ["applied", "failed", "stale"])
def test_save_automatically_resolves_chain_without_overwriting_newer_draft(tmp_path, monkeypatch, scenario):
    (tmp_path / CHAIN_AI_SETTING).touch()
    started, resume = Event(), Event()
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)

    def complete(prompt, **kwargs):
        started.set()
        assert resume.wait(10)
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
            saved = good(client.post(base + "/core", json={"group": "式 I", "replacement": "Oc1ccc([*:3][*:8][*:9])cc1"}))
            assert started.wait(5)
            model_job = good(client.get(f"{project}/jobs/{saved['chain_ai_job_id']}"))
            assert model_job["progress"] == "正在等待 WorkBuddy 返回归类建议"
            assert model_job["timing"]["completed"] == model_job["timing"]["total"] == 0
            source = f"{project}/revisions/{saved['revision_id']}"
            assert _wait_job_long(client, project, saved["job_id"])["verified_ids"] == ["A"]
            assert good(client.get(project))["project"]["head_id"] == saved["revision_id"]
            if scenario == "stale":
                newer = good(client.post(base + "/restore"))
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


def test_chain_retains_ring_as_a_second_formula_and_fills_unique_terminal_hydrogen(tmp_path):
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
        edited = good(client.post(f"{project}/revisions/{first['revision_id']}/core", json={
            "group": "式 I", "replacement": "Oc1ccc([*:3][*:8][*:9])cc1",
        }))
        outcome = _wait_job_long(client, project, edited["job_id"])
        assert outcome["verified_ids"] == ["A", "B"] and outcome["missing_ids"] == ["C"]
        path = f"{project}/revisions/{edited['revision_id']}"
        split_path = path + "/linked-r-splits"
        summary = good(client.post(split_path, json={"group": "式 I", "summary_only": True}))
        assert summary["retainable"] == 1
        result = good(client.post(split_path, json={"group": "式 I"}))["retained_formula"]
        assert set(result["extended"]["assignments"]) == {"A", "B"}
        assert set(result["original"]["assignments"]) == {"C"}
        assert any(part.startswith("R9=[H]") for part in result["extended"]["assignments"]["B"])
        rules = good(client.get(path))["revision"]["data"]
        confirmed = good(client.post(project+"/revisions", json={
            **rules, "parent_id": edited["revision_id"], "groups": [result["extended"], result["original"]],
        }))
        assert _wait_job_long(client, project, confirmed["job_id"])["exact"]
        assert good(client.get(f"{project}/revisions/{confirmed['revision_id']}"))["stage1_draft"]["text_audit"]["ok"]


def test_hzx_146_position_split_covers_all_146_in_one_click_and_rewrites_draft(tmp_path):
    """On real datasets/HZX_146.csv, position-based splitting covers 146/146 with heterogeneous rings unified in 1 click."""
    csv_path = Path(__file__).resolve().parents[1] / "datasets" / "HZX_146.csv"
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

        # Attaching a displayed R3a to R3 covers the entire batch with one position rule.
        linked_core = molecule("C(#C[*:1])c1c([*:2])c2cnc([*:3][*:5])[cH:1]c2n([*:4])c1=[O:2]")
        new_site = next(atom for atom in linked_core.GetAtoms() if atom.GetAtomMapNum() == 5)
        new_site.SetProp("atomLabel", "R3a")
        edited = good(client.post(f"{project}/revisions/{rev1}/core", json={
            "group": "式 I",
            "replacement": serialize_draft_mol(linked_core),
            "format": "smiles",
        }))
        job2 = _wait_job_long(client, project, edited["job_id"])
        assert job2["exact"] and len(job2["verified_ids"]) == 146, job2
        rev2 = edited["revision_id"]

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

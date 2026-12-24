"""Comprehensive regressions for standalone multi-port sites, validation_summary contract,
direct multiple bonds, nested sub-variables, candidate cut risks, and Word export consistency."""
from tests.support.stage1_test_actions import confirm_change, core_edit, restore_revision

import io
import zipfile

import pytest
from docx import Document

from markush import standalone_sites
from markush.assignment_trace import input_assignment_trace
from markush.candidate_comparison import assess_candidates
from markush.chemistry import decompose, import_csv, molecule, rebuild
from markush.contracts import Revision
from markush.export import draft_docx, stage1_claim_body, stage1_draft
from markush.fragment_split import preview_fragment_split
from markush.stage1_validation import clean_stage1
from markush.work import calculate
from tests.support.stage1_integrity import compute, inputs, series, upload
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import good, wait_job


# ---------------------------------------------------------------------------
# 1. Standalone multi-port variable automatic matching (standalone_sites.py)
# ---------------------------------------------------------------------------


def test_standalone_divalent_linker_and_direct_single_double_triple_bonds():
    core = "Fc1ccccc1C[*:1]Cc2ccncc2"
    csv = (
        b"id,SMILES\n"
        b"single,Fc1ccccc1CCc2ccncc2\n"
        b"double,Fc1ccccc1C=Cc2ccncc2\n"
        b"triple,Fc1ccccc1C#Cc2ccncc2\n"
        b"ether,Fc1ccccc1COCc2ccncc2\n"
        b"ez_trans,Fc1ccccc1/C=C/c2ccncc2\n"
    )
    records = import_csv(csv, retain_unspecified=True)
    result = decompose(records, core, name="linker")
    assert len(result["groups"]) == 1
    group = result["groups"][0]
    assert set(group["assignments"]) == {"single", "double", "triple", "ether"}
    by_id = {r["id"]: r["key"] for r in records}
    for identifier, parts in group["assignments"].items():
        assert rebuild(group["core"], parts) == by_id[identifier]
    # Direct double/triple bonds must preserve exact bond type; E/Z stereo must NOT be silently dropped.
    assert any("=" in p for p in group["assignments"]["double"])
    assert any("#" in p for p in group["assignments"]["triple"])
    assert [p["id"] for p in result["pending"]] == ["ez_trans"]


def test_standalone_mixed_ordinary_and_multiport_including_hydrogen_and_direct_bond():
    core = "[*:2]c1ccc([*:1]c2ccncc2)cc1"
    csv = (
        b"id,SMILES\n"
        b"A,Fc1ccc(Oc2ccncc2)cc1\n"
        b"B,c1ccc(-c2ccncc2)cc1\n"
        b"C,Clc1ccc(Nc2ccncc2)cc1\n"
        b"D,c1ccc(COc2ccncc2)cc1\n"
    )
    records = import_csv(csv, retain_unspecified=True)
    result = decompose(records, core, name="mixed")
    assert not result["pending"]
    group, = result["groups"]
    by_id = {r["id"]: r["key"] for r in records}
    assert set(group["assignments"]) == {"A", "B", "C", "D"}
    for identifier, parts in group["assignments"].items():
        assert rebuild(group["core"], parts) == by_id[identifier]
    assert "[H][*:2]" in group["assignments"]["B"]
    assert any(p.startswith("R1=") and "[*:3][*:4]" in p for p in group["assignments"]["B"])
    assert "F[*:2]" in group["assignments"]["A"]
    assert "Cl[*:2]" in group["assignments"]["C"]


def test_standalone_fused_aromatic_spiro_bridged_trivalent_and_multi_site_topologies():
    cases = [
        ("fused", "Fc1ccc2c(c1)[*:1]2",
         b"id,SMILES\n1,Fc1ccc2[nH]ccc2c1\n2,Fc1ccc2occc2c1\n3,Fc1ccc2c(c1)COC2\n4,Fc1ccc2c(c1)CC2\n",
         {"1", "2", "3", "4"}, set()),
        ("spiro", "C1CC2(CC1)CC[*:1]2",
         b"id,SMILES\n1,C1CC2(CC1)CCOC2\n2,C1CC2(CC1)CCC2\n",
         {"1"}, {"2"}),
        ("bridged", "C1CC2CC([*:1]2)C1",
         b"id,SMILES\n1,C1CC2CC(O2)C1\n2,C1CC2CC(CC2)C1\n",
         {"1", "2"}, set()),
        ("trivalent", "c1ccccc1[*:1](c2ccncc2)c3ccoc3",
         b"id,SMILES\n1,c1ccccc1N(c2ccncc2)c3ccoc3\n2,c1ccccc1C(C)(c2ccncc2)c3ccoc3\n",
         {"1", "2"}, set()),
        ("two_sites", "c1ccccc1[*:1]c2ccc([*:2]c3ccncc3)cc2",
         b"id,SMILES\n1,c1ccccc1Oc2ccc(Nc3ccncc3)cc2\n2,c1ccccc1-c2ccc(-c3ccncc3)cc2\n",
         {"1", "2"}, set()),
        ("double_port", "CC=[*:1]c1ccncc1",
         b"id,SMILES\n1,CC=Nc1ccncc1\n2,CC=NNc1ccncc1\n3,CC=Cc1ccncc1\n",
         {"1", "2", "3"}, set()),
    ]
    for name, core, csv, expected_ok, expected_pending in cases:
        records = import_csv(csv, retain_unspecified=True)
        result = decompose(records, core, name=name)
        assg = result["groups"][0]["assignments"] if result["groups"] else {}
        assert set(assg) == expected_ok, name
        assert {p["id"] for p in result["pending"]} == expected_pending, name
        by_id = {r["id"]: r["key"] for r in records}
        for identifier, parts in assg.items():
            assert rebuild(result["groups"][0]["core"], parts) == by_id[identifier], (name, identifier)


def test_standalone_preserves_chiral_linkers_anchors_and_custom_labels():
    chiral_linker_core = "Fc1ccccc1[*:1]c2ccncc2 |$;;;;;;;L1;;;;;;$|"
    csv = (
        b"id,SMILES\n"
        b"R_iso,Fc1ccccc1[C@H](C)Oc2ccncc2\n"
        b"S_iso,Fc1ccccc1[C@@H](C)Oc2ccncc2\n"
    )
    records = import_csv(csv, retain_unspecified=True)
    result = decompose(records, chiral_linker_core)
    assert not result["pending"]
    group, = result["groups"]
    assert "L1" in group["core"]
    assert group["assignments"]["R_iso"] != group["assignments"]["S_iso"]
    for row in records:
        assert rebuild(group["core"], group["assignments"][row["id"]]) == row["key"]

    anchor_core = "F[C@H](C)[*:1]c1ccncc1"
    anchor_csv = (
        b"id,SMILES\n"
        b"match,F[C@H](C)Oc1ccncc1\n"
        b"opposite,F[C@@H](C)Oc1ccncc1\n"
    )
    anchor_recs = import_csv(anchor_csv, retain_unspecified=True)
    anchor_res = decompose(anchor_recs, anchor_core)
    assert set(anchor_res["groups"][0]["assignments"]) == {"match"}
    assert [p["id"] for p in anchor_res["pending"]] == ["opposite"]


def test_standalone_ambiguity_search_limit_and_partial_fragment_preservation(monkeypatch):
    # Symmetric core with asymmetric linker -> multiple valid orientations -> must stay pending.
    sym_core = "c1ccccc1[*:1]c2ccccc2"
    sym_recs = import_csv(b"id,SMILES\nether,c1ccccc1Oc2ccccc2\nasym,c1ccccc1OCCc2ccccc2\n")
    sym_res = decompose(sym_recs, sym_core)
    assert set(sym_res["groups"][0]["assignments"]) == {"ether"}
    asym_pending, = sym_res["pending"]
    assert asym_pending["id"] == "asym"
    assert asym_pending.get("fragments") == []
    assert len(asym_pending.get("candidate_groups", [])) == 2
    assert len(asym_pending.get("atoms", [])) == 2

    # Symmetric fused core on naphthalene -> two equivalent ring mappings -> must stay pending.
    nap_recs = import_csv(b"id,SMILES\nnap,c1ccc2ccccc2c1\n")
    nap_res = decompose(nap_recs, "c1ccc2c(c1)[*:1]2")
    assert not nap_res["groups"]
    assert nap_res["pending"][0]["id"] == "nap" and len(nap_res["pending"][0]["atoms"]) == 2

    # Partial failure preserves uniquely identified ordinary site fragment.
    partial_core = "[*:2]c1ccc([*:1]=C(C)c2ccncc2)cc1"
    # Wait: test a valid core where ordinary R2 matches F[*:2] while R1 cannot match (double bond vs single).
    partial_core = "[*:2]c1ccc(C=[*:1]c2ccncc2)cc1"
    partial_recs = import_csv(b"id,SMILES\nbad,Fc1ccc(COc2ccncc2)cc1\n")
    partial_res = decompose(partial_recs, partial_core)
    assert not partial_res["groups"]
    assert partial_res["pending"][0]["id"] == "bad"
    assert "F[*:2]" in partial_res["pending"][0].get("fragments", [])

    # Search limit triggers clean pending with code="search_limited" instead of partial acceptance.
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 1)
    lim_recs = import_csv(b"id,SMILES\nA,Fc1ccc(Oc2ccncc2)cc1\n")
    lim_res = decompose(lim_recs, "[*:2]c1ccc([*:1]c2ccncc2)cc1")
    assert not lim_res["groups"]
    assert lim_res["pending"][0]["code"] == "search_limited"


def test_standalone_core_edit_validation_scope_and_word_export(project_client):
    client, project = project_client
    csv = (
        b"id,SMILES\n"
        b"A,Fc1ccc(C=Cc2ccncc2)cc1\n"
        b"B,Clc1ccc(C#Cc2ccncc2)cc1\n"
        b"C,Fc1ccc(COCc2ccncc2)cc1\n"
    )
    batch = upload(client, project, csv)
    old_core = "[*:2]c1ccc([*:1])cc1"
    old_assignments = {
        "A": ["F[*:2]", "C(=Cc1ccncc1)[*:1]"],
        "B": ["Cl[*:2]", "C(#Cc1ccncc1)[*:1]"],
        "C": ["F[*:2]", "C(OCc1ccncc1)[*:1]"],
    }
    rev, res = save_rules(client, project, batch, [series(old_core, old_assignments)])
    assert res["exact"]

    new_core = "[*:2]c1ccc(C[*:1]Cc2ccncc2)cc1"
    edited = good(core_edit(client, f"{project}/revisions/{rev}/core", json={"group": "G", "replacement": new_core}))
    after = wait_job(client, project, edited["job_id"])
    assert after["exact"] and set(after["verified_ids"]) == {"A", "B", "C"}
    assert not after["validation"]["issues"]

    # The three examples fit in the preview and the entire domain can be audited.
    assert after["validation"]["status"] == "expanded"
    assert after["draft_scope"]["complete"]
    assert len(after["draft_scope"]["extra_examples"]) >= 1

    # Trace confirms double_bond and triple_bond kinds.
    trace_a = good(client.get(f"{project}/revisions/{edited['revision_id']}/input-traces/2"))
    trace_b = good(client.get(f"{project}/revisions/{edited['revision_id']}/input-traces/3"))
    assert any(t["kind"] == "double_bond" for t in trace_a["assignments"][0]["terms"])
    assert any(t["kind"] == "triple_bond" for t in trace_b["assignments"][0]["terms"])

    # Program checks pass. The draft has not yet received a human review.
    view = good(client.get(f"{project}/revisions/{edited['revision_id']}"))
    data = view["revision"]["data"]
    limited = good(client.post(project + "/revisions", json={
        **data, "parent_id": edited["revision_id"], "write_combination_limits": True,
    }))
    final_outcome = wait_job(client, project, limited["job_id"])
    assert clean_stage1(final_outcome)
    assert final_outcome["validation"]["status"] == "verified"

    docx_bytes = client.get(f"{project}/revisions/{limited['revision_id']}/word").content
    doc = Document(io.BytesIO(docx_bytes))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "待核对稿" in full_text and "程序核验通过。尚未人工确认。" in full_text
    assert "双键" in full_text and "三键" in full_text
    assert "本式各变量的取值须符合下列任一组限定" in full_text
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as archive:
        media = [name for name in archive.namelist() if name.startswith("word/media/")]
        assert len(media) >= 1


# ---------------------------------------------------------------------------
# 2. Backend-frontend validation_summary data contract
# ---------------------------------------------------------------------------


def test_validation_summary_exposes_compact_abnormal_rows_without_per_atom_data(project_client):
    client, project = project_client
    csv = b"id,SMILES\nA,Fc1ccccc1\nB,Clc1ncccc1\nC,CCc1ncccc1\n"
    batch = upload(client, project, csv)
    rev, _ = save_rules(client, project, batch, [
        series("[*:1]c1ccccc1", {"A": ["F[*:1]"]}, name="G1"),
        series("[*:2]c1ncccc1", {"B": ["F[*:2]"], "C": ["CC[*:2]"]}, name="G2"),
    ])
    view = good(client.get(f"{project}/revisions/{rev}"))
    validation = view["job"]["result"]["validation"]
    assert "rows" not in validation
    assert "abnormal_rows" in validation
    abnormal, = validation["abnormal_rows"]
    assert abnormal["id"] == "B" and abnormal["line"] == 3
    assert abnormal["status"] == "rebuild_mismatch"
    assert abnormal["assignments"] == [
        {"group": "G2", "status": "rebuild_mismatch", "reason": "按编号回拼不一致。"}
    ]
    # No per-atom payloads leak into the revision summary response.
    assert "terms" not in abnormal["assignments"][0]
    assert "atom_indices" not in str(validation["abnormal_rows"])

    # Correcting only the invalid row restores a clean draft without a second confirmation.
    clean_saved = good(client.post(project + "/revisions", json={
        "batch_id": batch, "parent_id": rev, "stage": 1, "title": "clean",
        "groups": [
            series("[*:1]c1ccccc1", {"A": ["F[*:1]"]}, name="G1"),
            series("[*:2]c1ncccc1", {"B": ["Cl[*:2]"], "C": ["CC[*:2]"]}, name="G2"),
        ],
    }))
    wait_job(client, project, clean_saved["job_id"])
    clean_view = good(client.get(f"{project}/revisions/{clean_saved['revision_id']}"))
    clean_val = clean_view["job"]["result"]["validation"]
    assert "rows" not in clean_val and "abnormal_rows" not in clean_val


# ---------------------------------------------------------------------------
# 3. Sub-variables: paired vs independent scope, nested positioning & completeness
# ---------------------------------------------------------------------------


def test_paired_vs_independent_subdefinition_scope_and_completeness():
    core = "c1ccncc1[*:1]"
    assignments = {
        "A": ["Fc1cc(C)ccc1[*:1]"],
        "B": ["Clc1cc(CC)ccc1[*:1]"],
    }
    group = series(core, assignments)
    rules = Revision(batch_id="b", stage=1, title="sub-mode", groups=[group]).model_dump()
    template = "[*:1]c1ccc([*:2])cc1[*:3]"

    ind_preview = preview_fragment_split(
        rules, assignments["A"][0], template, group_name="G",
        replacement_format="smiles", display_mode="independent",
    )
    ind_group = {**group, "sub_definitions": [ind_preview["definition"]]}
    ind_result = compute(inputs(core, assignments), [ind_group])
    # Independent mode allows cross-product (F+Et, Cl+Me) -> extra structures detected!
    assert ind_result["validation"]["status"] == "expanded"
    assert len(ind_result["draft_scope"]["extra_examples"]) >= 1
    assert ind_result["draft_scope"]["child_combinations"] >= 2

    paired_preview = preview_fragment_split(
        rules, assignments["A"][0], template, group_name="G",
        replacement_format="smiles", display_mode="paired",
    )
    paired_group = {**group, "sub_definitions": [paired_preview["definition"]]}
    paired_result = compute(inputs(core, assignments), [paired_group])
    assert clean_stage1(paired_result)
    assert paired_result["validation"]["status"] == "verified"
    assert not paired_result["draft_scope"]["extra_examples"]

    # Sub-variable completeness report includes all child values with parent linkage and emitted=True.
    child_entries = [f for f in paired_result["validation"]["fragments"] if f.get("parent") == "R1"]
    assert len(child_entries) == 4
    assert all(entry["emitted"] and not entry["pending_ids"] for entry in child_entries)


def test_nested_two_level_subdefinition_atom_positions_and_word_export():
    core = "N[*:1]"
    assignments = {
        "A": ["Fc1ccc(OCC(=O)N2CCOCC2)cc1[*:1]"],
        "B": ["Clc1ccc(OCC(=O)N2CCCCC2)cc1[*:1]"],
    }
    group = series(core, assignments)
    rules = Revision(batch_id="b", stage=1, title="nested", groups=[group]).model_dump()
    level1 = preview_fragment_split(
        rules, assignments["A"][0], "[*:1]c1cc([*:2])ccc1[*:3]",
        group_name="G", replacement_format="smiles", display_mode="paired",
    )["definition"]
    group["sub_definitions"] = [level1]
    rules["groups"] = [group]

    # Split R1a (port 2, the alkoxy-amide side chain) into level-2 nested sub-variable.
    r1a_val = None
    for opt in level1["options"]:
        if any(f["smiles"] == assignments["A"][0] for f in opt["fragments"]):
            r1a_val = opt["values"][0]
            break
    level2 = preview_fragment_split(
        rules, r1a_val, "[*:2]OCC(=O)[*:4]",
        group_name="G", replacement_format="smiles", parent_id=level1["id"],
    )["definition"]
    group["sub_definitions"] = [level1, level2]

    data = inputs(core, assignments)
    result = compute(data, [group])
    assert clean_stage1(result), result["validation"]["issues"]

    for row in import_csv(data, retain_unspecified=True):
        trace = input_assignment_trace(row, {"groups": [group]})
        subs = trace["assignments"][0]["sub_definitions"]
        assert len(subs) == 2
        for sub in subs:
            assert sub["status"] == "verified"
            assert all(pos["alignment"] == "unique" and pos["atom_indices"] for pos in sub["positions"])

    # Word export renders both top-level paired definition and nested definition without error.
    docx = draft_docx({"name": "nested-test"}, {"id": "rev1", "stage": 1},
                      Revision(batch_id="b", stage=1, title="nested", groups=[group]).model_dump(),
                      result, [])
    doc = Document(io.BytesIO(docx))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "待核对稿" in text and "程序核验通过。尚未人工确认。" in text
    assert "其中子变量符合下列任一组取值" in text
    assert "在上述" in text


# ---------------------------------------------------------------------------
# 4. Candidate comparison: ring-bond and functional-group cut risk scoring
# ---------------------------------------------------------------------------


def test_candidate_assessment_prefers_intact_amide_and_ring_over_cut_boundaries():
    # Two molecules differing only at the terminal substituent on an amide nitrogen:
    # Candidate A keeps the amide C(=O)-N bond intact (cuts N-R);
    # Candidate B cuts right through the amide C(=O)-N bond!
    csv = b"id,SMILES\n1,c1ccccc1C(=O)NC\n2,c1ccccc1C(=O)NCC\n"
    rows = import_csv(csv, retain_unspecified=True)

    intact_amide = {
        "id": "C1-intact",
        "input_ids": ["1", "2"],
        "groups": [series("c1ccccc1C(=O)N[*:1]", {"1": ["C[*:1]"], "2": ["CC[*:1]"]})],
        "alternatives": [],
    }
    cut_amide = {
        "id": "C1-cut-amide",
        "input_ids": ["1", "2"],
        "groups": [series("c1ccccc1C(=O)[*:1]", {"1": ["CN[*:1]"], "2": ["CCN[*:1]"]})],
        "alternatives": [],
    }
    candidate = {**cut_amide, "alternatives": [intact_amide]}
    assess_candidates(rows, [candidate], calculate)

    assert intact_amide["assessment"]["functional_cuts"] == 0
    assert candidate["assessment"]["functional_cuts"] == 2
    assert intact_amide["assessment"]["rank"] < candidate["assessment"]["rank"]

    # Ring-cut comparison: cutting a ring bond reports ring_cuts == 2.
    ring_csv = b"id,SMILES\n1,Fc1ccc2c(c1)COC2\n2,Fc1ccc2c(c1)CSC2\n"
    ring_rows = import_csv(ring_csv, retain_unspecified=True)
    ring_cut = {
        "id": "C2-ring-cut",
        "input_ids": ["1", "2"],
        "groups": [series("Fc1ccc2c(c1)[*:1]2", {"1": ["R1=[*:2]COC[*:3]"], "2": ["R1=[*:2]CSC[*:3]"]})],
        "alternatives": [],
    }
    ring_cut2 = {
        "id": "C2-ring-cut-2",
        "input_ids": ["1", "2"],
        "groups": [series("Fc1ccc2c(c1)C[*:1]C2", {"1": ["R1=[*:2]O[*:3]"], "2": ["R1=[*:2]S[*:3]"]})],
        "alternatives": [],
    }
    ring_cand = {**ring_cut, "alternatives": [ring_cut2]}
    assess_candidates(ring_rows, [ring_cand], calculate)
    assert ring_cand["assessment"]["ring_cuts"] == 2
    assert ring_cut2["assessment"]["ring_cuts"] == 2


# ---------------------------------------------------------------------------
# 5. Sub-variable edit, undo, rename & stereochemistry / input error checks
# ---------------------------------------------------------------------------


def test_subdefinition_edit_undo_and_custom_rename_flow(project_client):
    client, project = project_client
    core = "c1ccncc1[*:1]"
    assignments = {
        "A": ["Fc1ccc(C)cc1[*:1]"],
        "B": ["Clc1ccc(C)cc1[*:1]"],
    }
    batch = upload(client, project, inputs(core, assignments))
    rev, res = save_rules(client, project, batch, [series(core, assignments)])
    assert res["exact"]

    # Apply manual sub-variable split with custom variable name Ra.
    template = "[*:1]c1cc(C)ccc1[*:2] |$;;;;;;;;Ra$|"
    split = good(client.post(f"{project}/revisions/{rev}/fragment-split", json={
        "original": assignments["A"][0],
        "template": template,
        "format": "smiles",
        "group": "G",
        "display_mode": "paired",
    }))
    split_outcome = wait_job(client, project, split["job_id"])
    assert clean_stage1(split_outcome)
    split_view = good(client.get(f"{project}/revisions/{split['revision_id']}"))
    sub_def = split_view["revision"]["data"]["groups"][0]["sub_definitions"][0]
    assert sub_def["variables"] == ["Ra"]
    assert any("Ra" in block.get("text", "") for block in split_view["stage1_draft"]["body"])

    # Edit one child value via /fragment with split_id (e.g. change F[*:2] -> Br[*:2]) and verify propagation.
    child_value = next(
        opt["value"] for opt in sub_def["options"]
        if any(f["smiles"] == assignments["A"][0] for f in opt["fragments"])
    )
    edited = good(confirm_change(client, client.post(f"{project}/revisions/{split['revision_id']}/fragment", json={
        "original": child_value,
        "replacement": "Br[*:2]",
        "format": "smiles",
        "group": "G",
        "split_id": sub_def["id"],
    })))
    edited_outcome = wait_job(client, project, edited["job_id"])
    # Molecule A's input was F, so editing its substituent to Br creates a mismatch (caught by validation!).
    assert not clean_stage1(edited_outcome)
    assert "A" not in edited_outcome["verified_ids"] and "B" in edited_outcome["verified_ids"]

    # Restore back to the split revision, then undo the sub-variable split cleanly.
    restored = good(restore_revision(client, f"{project}/revisions/{split['revision_id']}/restore"))
    restored_outcome = wait_job(client, project, restored["job_id"])
    assert clean_stage1(restored_outcome)

    removed = good(confirm_change(client, client.post(f"{project}/revisions/{restored['revision_id']}/fragment-split/remove", json={
        "split_id": sub_def["id"],
        "group": "G",
    })))
    removed_outcome = wait_job(client, project, removed["job_id"])
    assert clean_stage1(removed_outcome)
    after_view = good(client.get(f"{project}/revisions/{removed['revision_id']}"))
    assert after_view["revision"]["data"]["groups"][0]["sub_definitions"] == []


def test_input_errors_and_unspecified_stereo_handling_in_stage1(project_client):
    client, project = project_client
    csv = (
        b"id,SMILES\n"
        b"OK1,FC(Cl)c1ccccc1\n"
        b"OK2,ClC(Br)c1ccccc1\n"
        b"BAD_SMI,not-a-smiles\n"
        b"SALT,Fc1ccccc1.Cl\n"
        b"DUP,Fc1ccccc1\n"
        b"DUP,Clc1ccccc1\n"
    )
    batch = upload(client, project, csv)
    records = good(client.get(f"{project}/batches/{batch}"))["records"]
    by_line = {r["line"]: r for r in records}
    assert "unspecified_stereo" in by_line[2]["warnings"]
    assert "invalid_smiles" in by_line[4]["problems"]
    assert "multiple_components" in by_line[5]["problems"]
    assert "duplicate_id" in by_line[6]["problems"] and "duplicate_id" in by_line[7]["problems"]

    rev, res = save_rules(client, project, batch, [
        series("[*:1]c1ccccc1", {"OK1": ["FC(Cl)[*:1]"], "OK2": ["ClC(Br)[*:1]"]}),
    ])
    # Input errors must block clean Stage 1 verification and show up in abnormal_rows.
    assert not clean_stage1(res)
    assert res["validation"]["checks"]["inputs"] is False
    assert set(res["unspecified_stereo_ids"]) == {"OK1", "OK2"}
    view = good(client.get(f"{project}/revisions/{rev}"))
    abnormal_lines = {row["line"] for row in view["job"]["result"]["validation"].get("abnormal_rows", [])}
    assert {4, 5, 6, 7} <= abnormal_lines


def test_standalone_core_edit_with_x_sites(project_client):
    client, project = project_client
    csv = (
        b"id,SMILES\n"
        b"A,Fc1cc(Cl)c(Oc2ccncc2)cc1\n"
        b"B,Fc1nc(Cl)c(Oc2ccncc2)cc1\n"
        b"C,Fc1nc(Cl)c(-c2ccncc2)cc1\n"
    )
    batch = upload(client, project, csv)
    old_core = "Fc1[cH:1]c(Cl)c([*:1])cc1"
    old_assignments = {
        "A": ["X1=CH", "O(c1ccncc1)[*:1]"],
        "B": ["X1=N", "O(c1ccncc1)[*:1]"],
        "C": ["X1=N", "[*:1]c1ccncc1"],
    }
    rev, res = save_rules(client, project, batch, [{
        "name": "G", "core": old_core, "x_sites": 1, "atom_choices": {"X1": ["CH", "N"]},
        "assignments": old_assignments,
    }])
    assert res["exact"]

    new_core = "Fc1[cH:1]c(Cl)c([*:1]c2ccncc2)cc1"
    edited = good(core_edit(client, f"{project}/revisions/{rev}/core", json={"group": "G", "replacement": new_core}))
    after = wait_job(client, project, edited["job_id"])
    assert after["exact"] and set(after["verified_ids"]) == {"A", "B", "C"}
    assert not after["validation"]["issues"]


def test_independent_stage1_scheme_tracks_switch_and_edit(project_client):
    client, project = project_client
    csv = (
        b"id,SMILES\n"
        b"A,Fc1ccc(Cc2ccccn2)cc1\n"
        b"B,Clc1ccc(Cc2ccccn2)cc1\n"
        b"C,Fc1ccc(CCc2ccccn2)cc1\n"
        b"D,Clc1ccc(CCc2ccccn2)cc1\n"
    )
    batch = upload(client, project, csv)
    grouped_groups = [
        {
            "name": "G1",
            "core": "[*:1]c1ccc(Cc2ccccn2)cc1",
            "assignments": {"A": ["[*:1]F"], "B": ["[*:1]Cl"]},
            "combinations": None,
        },
        {
            "name": "G2",
            "core": "[*:1]c1ccc(CCc2ccccn2)cc1",
            "assignments": {"C": ["[*:1]F"], "D": ["[*:1]Cl"]},
            "combinations": None,
        },
    ]
    g1, g1_res = save_rules(client, project, batch, grouped_groups)
    assert g1_res["exact"]

    # Compute total formula on grouped draft, then switch to unique scheme -> materializes independent unique draft.
    total_job = good(client.post(f"{project}/revisions/{g1}/total-formula"))
    wait_job(client, project, total_job["job_id"])
    switched = good(client.post(f"{project}/stage1-scheme/switch", json={"scheme": "unique"}))
    assert switched["created"] is True
    assert switched["scheme"] == "unique"
    u1 = switched["revision_id"]
    assert u1 != g1

    u1_view = good(client.get(f"{project}/revisions/{u1}"))
    assert u1_view["stage1_schemes"]["active"] == "unique"
    assert u1_view["stage1_schemes"]["unique"]["revision_id"] == u1
    assert u1_view["stage1_schemes"]["grouped"]["revision_id"] == g1
    # Unique track supports full trace and full rule editing independently.
    trace = good(client.get(f"{project}/revisions/{u1}/input-traces/2"))
    assert trace["status"] == "rebuilt"

    u1_rules = u1_view["revision"]["data"]
    u2_saved = good(client.post(f"{project}/revisions", json={
        **u1_rules,
        "parent_id": u1,
        "write_combination_limits": True,
        "reason": "唯一通式独立开启关联限定",
    }))
    u2 = u2_saved["revision_id"]
    wait_job(client, project, u2_saved["job_id"])

    # Switch back to grouped track -> returns untouched g1 without recreating.
    back = good(client.post(f"{project}/stage1-scheme/switch", json={"scheme": "grouped"}))
    assert back["created"] is False
    assert back["revision_id"] == g1

    g1_view = good(client.get(f"{project}/revisions/{g1}"))
    assert g1_view["stage1_schemes"]["active"] == "grouped"
    assert g1_view["stage1_schemes"]["unique"]["revision_id"] == u2
    assert g1_view["revision"]["data"]["write_combination_limits"] is False

    # Edit grouped track independently -> creates g2 without affecting u2.
    g2_saved = good(client.post(f"{project}/revisions", json={
        **g1_view["revision"]["data"],
        "parent_id": g1,
        "title": "分组通式独立修订",
        "reason": "分组通式独立修改",
    }))
    g2 = g2_saved["revision_id"]
    wait_job(client, project, g2_saved["job_id"])

    # Switch back to unique -> lands on u2 with its own edits intact; grouped pointer is now g2.
    reenter = good(client.post(f"{project}/stage1-scheme/switch", json={"scheme": "unique"}))
    assert reenter["created"] is False
    assert reenter["revision_id"] == u2
    u2_view = good(client.get(f"{project}/revisions/{u2}"))
    assert u2_view["revision"]["data"]["write_combination_limits"] is True
    assert u2_view["stage1_schemes"]["grouped"]["revision_id"] == g2


@pytest.mark.parametrize("expired", [False, True])
def test_suggest_chain_cuts_retries_rejected_group_once_and_preserves_round1(monkeypatch, expired):
    from markush import linked_r_batch, workbuddy_sdk
    from markush.chemistry import molecule
    linked_r_chain = linked_r_batch.linked_r_chain

    core = "c1ccccc1[*:1][*:2][*:3]"
    assignments = {
        "A": ["[*:1]Cc1ccncc1CO"],
        "B": ["[*:1]CCc1ccncc1CO"],
    }
    group = {"name": "G", "core": core, "assignments": assignments, "combinations": None}
    records = import_csv(b"id,SMILES\nA,c1ccccc1Cc2ccncc2CO\nB,c1ccccc1CCc2ccncc2CO\n")
    edges = linked_r_chain(molecule(core))
    plan = linked_r_batch.chain_split_plan(group, records, edges)
    assert len(plan["pending_groups"]) == 2

    prompts = []
    # Round 1: F1 valid option 1, F2 invalid out-of-range option 99 -> triggers round 2 for F2 only.
    # Round 2: F2 fixed to valid option 1.
    responses = [
        '{"choices":{"F1":1,"F2":99},"summary":"第一轮尝试"}',
        '{"choices":{"F2":1},"summary":"第二轮修正 F2"}',
    ]

    clock = [10.0]
    monkeypatch.setattr(linked_r_batch, "monotonic", lambda: clock[0])

    def fake_complete(prompt, **kwargs):
        assert kwargs["profile"] == "standard" and kwargs.get("thinking") is None
        assert kwargs["retries"] == 0 and kwargs["priority"] == workbuddy_sdk.PRIORITY_INTERACTIVE
        assert kwargs["timeout"] == 120 and kwargs["deadline"] == 130
        clock[0] += 120 if expired else 10
        prompts.append(prompt)
        return responses[len(prompts) - 1], {}

    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "complete", fake_complete)

    res = linked_r_batch.suggest_chain_cuts(group, records, edges)
    if expired:
        assert len(prompts) == res["rounds"] == 1 and res["retried_groups"] == 0
        assert set(res["assignments"]) == {"A"} and res["remaining_groups"] == 1
        return
    assert res["rounds"] == 2
    assert res["retried_groups"] == 1
    assert len(prompts) == 2
    assert "previous_round_rejected" in prompts[1]
    assert "F2" in prompts[1]
    assert set(res["assignments"]) == {"A", "B"}
    assert res["remaining_groups"] == 0


def test_suggest_chain_cuts_does_not_force_retry_when_ai_omits_ambiguous_group(monkeypatch):
    from markush import linked_r_batch, workbuddy_sdk
    from markush.chemistry import molecule
    linked_r_chain = linked_r_batch.linked_r_chain

    core = "c1ccccc1[*:1][*:2][*:3]"
    assignments = {"A": ["[*:1]Cc1ccncc1CO"]}
    group = {"name": "G", "core": core, "assignments": assignments, "combinations": None}
    records = import_csv(b"id,SMILES\nA,c1ccccc1Cc2ccncc2CO\nB,c1ccccc1CCc2ccncc2CO\n")
    edges = linked_r_chain(molecule(core))

    calls = 0

    def fake_complete(prompt, **kwargs):
        nonlocal calls
        calls += 1
        return '{"choices":{},"summary":"存在多个合理切法，交由人工确认"}', {}

    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "complete", fake_complete)

    res = linked_r_batch.suggest_chain_cuts(group, records, edges)
    assert calls == 1
    assert res["rounds"] == 1
    assert res["retried_groups"] == 0
    assert res["assignments"] == {}
    assert res["remaining_groups"] == 1




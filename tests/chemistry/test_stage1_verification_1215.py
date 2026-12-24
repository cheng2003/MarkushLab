"""Comprehensive Stage 1 verification tests covering local symmetry, row-level isolation,
standalone partial evidence, readonly scheme preview/adoption guards, and 2x2 combination limits.
"""
from tests.support.stage1_test_actions import core_edit, restore_revision
import io
import json

import pytest
from docx import Document

from markush import assignment_trace, standalone_sites, workbuddy_sdk
from markush.assignment_trace import input_assignment_trace
from markush.chemistry import import_csv, molecule, rebuild
from markush.contracts import Revision
from markush.linked_r_batch import CHAIN_AI_JOB, linked_r_chain
from markush.partial_evidence import read_partial_evidence
from markush.stage1_validation import VERSION as VALIDATION_VERSION, clean_stage1
from markush.storage import encode, now, uid
from markush.total_formula import ALIGNMENT_VERSION
from markush.work import calculate
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import good, wait_job


def _upload(client, project, csv_bytes):
    return good(client.post(project + "/imports", files={"file": ("synthetic.csv", csv_bytes, "text/csv")}))["batch_id"]


def _series(core, assignments, combinations=None, name="G", **extra):
    return {"name": name, "core": core, "assignments": assignments, "combinations": combinations, **extra}


def _compute(csv_bytes, groups, **options):
    records = import_csv(csv_bytes, retain_unspecified=True)
    rules = Revision(batch_id="b", stage=1, title="test", groups=groups, **options).model_dump()
    return calculate(records, rules, [], lambda _: None)


# =============================================================================
# Item 2: Local branch symmetry equivalence vs forbidden widenings
# =============================================================================

def test_local_symmetry_allows_identical_pendant_branches_on_same_anchor():
    """Two identical methyls on the same S(=O) anchor (one inside R8, one as R9) must be
    proved locally equivalent without altering the core or non-branch atoms.
    """
    core = "c1ccccc1[*:1][*:2]"
    # Molecule: c1ccccc1-N-S(=O)(C)(C)  where R1=N-S(=O)(C)- and R2=C
    parts = ["R1=N([*:1])S(=O)(C)[*:3]", "R2=C[*:3]"]
    smi = rebuild(core, parts)
    csv = f"id,SMILES\nM1,{smi}\n".encode()
    res = _compute(csv, [_series(core, {"M1": parts})])
    assert res["exact"]
    assert res["validation"]["status"] == "verified"
    assert res["validation"]["issues"] == []
    assert res["validation"]["equivalent_ids"] == ["M1"]

    row = res["validation"]["rows"][0]
    terms = {tuple(t["sites"]): t for t in row["assignments"][0]["terms"]}
    for site in (("R1",), ("R2",)):
        assert terms[site]["alignment"] == "equivalent"
        assert terms[site]["equivalence_reason"] == "local_branch"
        assert terms[site]["mapping_count"] == 2
        assert len(terms[site]["mapping_examples"]) == 2
    # Swapped methyl atoms are distinct heavy atoms attached to the same sulfur anchor
    r2_ex = terms[("R2",)]["mapping_examples"]
    assert r2_ex[0]["attachment_atoms"] == r2_ex[1]["attachment_atoms"]
    assert r2_ex[0]["atom_indices"] != r2_ex[1]["atom_indices"]


def test_local_symmetry_blocks_biphenyl_core_swap():
    """Swapping a symmetric 4,4'-biphenyl core (moving variables across different core anchors)
    must remain ambiguous and never be widened by local_symmetry.
    """
    core_bi = "[*:3]c1ccc(-c2ccc([*:1][*:2])cc2)cc1"
    parts = ["R1=C([*:1])[*:4]", "R2=C[*:4]", "CC[*:3]"]
    smi = rebuild(core_bi, parts)
    assert smi == "CCc1ccc(-c2ccc(CC)cc2)cc1"
    res = _compute(f"id,SMILES\nBI,{smi}\n".encode(), [_series(core_bi, {"BI": parts})])
    assert res["exact"]
    assert res["validation"]["status"] == "needs_correction"
    codes = {i["code"] for i in res["validation"]["issues"]}
    assert "mapping_ambiguous" in codes
    assert "BI" not in res["validation"]["equivalent_ids"]


def test_local_symmetry_blocks_different_anchors_isotope_stereo_limit_subdef_and_chainlen(monkeypatch):
    """Different anchors, isotope difference, stereo difference (R/S and E/Z and specified vs unspecified),
    alignment limit truncation, sub_definitions, and chain_length variables must NOT be widened.
    """
    # 1. Different anchors: meta-dimethylbenzene where one methyl is linked R1-R2 (R1=CH2, R2=H)
    # and the other is R3=CH3 -> swapping requires rotating the benzene core (different anchors).
    core_diff = "c1cc([*:1][*:2])cc([*:3])c1"
    parts_diff = ["R1=C([*:1])[*:4]", "R2=[H][*:4]", "C[*:3]"]
    res_diff = _compute(f"id,SMILES\nDIFF,{rebuild(core_diff, parts_diff)}\n".encode(),
                        [_series(core_diff, {"DIFF": parts_diff})])
    assert res_diff["validation"]["status"] == "needs_correction"
    assert "mapping_ambiguous" in {i["code"] for i in res_diff["validation"]["issues"]}

    # 2. Isotope difference: [13CH3] vs CH3 on same S(=O) anchor -> actually unique mapping (not ambiguous),
    # and local_symmetry._branch_swap must return None if queried directly.
    from rdkit import Chem
    from markush.local_symmetry import _branch_swap, _mapped_smiles
    m_iso = Chem.MolFromSmiles("c1ccccc1S(C)([13CH3])=O")
    ref_iso = _mapped_smiles(m_iso, list(range(m_iso.GetNumAtoms())))
    s_idx = next(a.GetIdx() for a in m_iso.GetAtoms() if a.GetAtomicNum() == 16)
    me_idxs = [n.GetIdx() for n in m_iso.GetAtomWithIdx(s_idx).GetNeighbors() if n.GetAtomicNum() == 6]
    assert _branch_swap(m_iso, s_idx, {me_idxs[0]}, {me_idxs[1]}, ref_iso) is None

    # 3. Stereo differences on same anchor:
    # 3a. R vs S enantiomeric branches
    m_rs = Chem.MolFromSmiles("c1ccccc1C([C@H](F)Cl)[C@@H](F)Cl")
    ref_rs = _mapped_smiles(m_rs, list(range(m_rs.GetNumAtoms())))
    anc_rs = next(a.GetIdx() for a in m_rs.GetAtoms() if a.GetAtomicNum() == 6 and not a.GetIsAromatic() and a.GetDegree() == 3)
    assert _branch_swap(m_rs, anc_rs, {7, 8, 9}, {10, 11, 12}, ref_rs) is None

    # 3b. E vs Z double bond branches
    m_ez = Chem.MolFromSmiles(r"c1ccccc1C(/C=C/F)/C=C\F")
    ref_ez = _mapped_smiles(m_ez, list(range(m_ez.GetNumAtoms())))
    assert _branch_swap(m_ez, 6, {7, 8, 9}, {10, 11, 12}, ref_ez) is None

    # 3c. Specified vs unspecified chiral branch
    m_spec = Chem.MolFromSmiles("c1ccccc1C([C@H](F)Cl)C(F)Cl")
    ref_spec = _mapped_smiles(m_spec, list(range(m_spec.GetNumAtoms())))
    assert _branch_swap(m_spec, 6, {7, 8, 9}, {10, 11, 12}, ref_spec) is None

    # 4. Alignment search limit truncation -> mapping_limit, NOT equivalent
    core_eq = "c1ccccc1[*:1][*:2]"
    parts_eq = ["R1=N([*:1])S(=O)(C)[*:3]", "R2=C[*:3]"]
    smi_eq = rebuild(core_eq, parts_eq)
    monkeypatch.setattr(assignment_trace, "MAX_ALIGNMENTS", 1)
    res_lim = _compute(f"id,SMILES\nLIM,{smi_eq}\n".encode(), [_series(core_eq, {"LIM": parts_eq})])
    assert res_lim["validation"]["status"] == "needs_correction"
    assert "mapping_limit" in {i["code"] for i in res_lim["validation"]["issues"]}
    assert "LIM" not in res_lim["validation"]["equivalent_ids"]
    monkeypatch.undo()

    # 5. Sub-definitions disable local branch swaps
    from markush.fragment_split import preview_fragment_split
    core_sub = "[*:5]c1ccc([*:1][*:2])cc1"
    parts_sub = ["R1=N([*:1])S(=O)(C)[*:3]", "R2=C[*:3]", "[*:5]Oc1ccccc1"]
    smi_sub = rebuild(core_sub, parts_sub)
    base_group = _series(core_sub, {"SUB": parts_sub})
    base_rules = Revision(batch_id="b", stage=1, title="test", groups=[base_group]).model_dump()
    sub_def = preview_fragment_split(
        base_rules, "[*:5]Oc1ccccc1", "[*:5]Oc1ccc([*:6])cc1",
        group_name="G", replacement_format="smiles",
    )["definition"]
    res_sub = _compute(
        f"id,SMILES\nSUB,{smi_sub}\n".encode(),
        [_series(core_sub, {"SUB": parts_sub}, sub_definitions=[sub_def])],
    )
    assert "mapping_ambiguous" in {i["code"] for i in res_sub["validation"]["issues"]}
    assert "SUB" not in res_sub["validation"]["equivalent_ids"]

    # 6. Chain-length variable disables local branch swaps
    from markush.chemistry import chain_length_sites, linked_r_layout, normalize_markush_smiles
    cl_core = normalize_markush_smiles("O[C1-C2]c1ccc([*:1][*:2])cc1")
    cl_sites = chain_length_sites(molecule(cl_core))
    assert cl_sites, f"Expected chain_length_sites in {cl_core}"
    layout = linked_r_layout(molecule(cl_core))
    cl_num = next(iter(cl_sites))
    cl_key = f"R{cl_num}"
    cl_ports = [p["port"] for p in layout[cl_key]]
    r1_ports = [p["port"] for p in layout["R1"]]
    r2_ports = [p["port"] for p in layout["R2"]]
    cl_parts = [
        f"{cl_key}=C([*:{cl_ports[0]}])[*:{cl_ports[1]}]",
        f"R1=N([*:{r1_ports[0]}])S(=O)(C)[*:{r1_ports[1]}]",
        f"R2=C[*:{r2_ports[0]}]",
    ]
    smi_cl = rebuild(cl_core, cl_parts)
    res_cl = _compute(f"id,SMILES\nCL,{smi_cl}\n".encode(), [_series(cl_core, {"CL": cl_parts})])
    assert res_cl["exact"]
    assert "mapping_ambiguous" in {i["code"] for i in res_cl["validation"]["issues"]}
    assert "CL" not in res_cl["validation"]["equivalent_ids"]


def _setup_chain_job_project(client, project):
    """Create a synthetic R1-R2-R3 project with:
    - KEEP: already valid on the extended core (protected!)
    - BAD: genuine core-flip ambiguity (biphenyl core flip -> must be isolated)
    - GOOD1: clean non-ambiguous split in the same class as BAD (with BAD as initial example!)
    - GOOD2: clean non-ambiguous split in a second class
    """
    # Core: c1ccc([*:1][*:2][*:3])cc1-c2ccc([*:4])cc2
    # Wait: if R4=CC and R1-R2-R3 produces CC (R1=C, R2=C, R3=H), biphenyl flips!
    # For GOOD1, R4=F (asymmetric biphenyl!), so NO core flip.
    # For GOOD2, R4=Cl (asymmetric biphenyl!), different linker class.
    # For KEEP, already split on extended core with R4=Br.
    old_core = "[*:4]c1ccc(-c2ccc([*:1])cc2)cc1"
    new_core = "[*:4]c1ccc(-c2ccc([*:1][*:2][*:3])cc2)cc1"
    edges = linked_r_chain(molecule(new_core))
    assert len(edges) == 2
    p_anchor, p_j1, p_j2 = edges[0].anchor, edges[0].join, edges[1].join

    keep_parts = [
        f"R1=O([*:{p_anchor}])[*:{p_j1}]",
        f"R2=C([*:{p_j1}])[*:{p_j2}]",
        f"R3=C[*:{p_j2}]",
        "Br[*:4]",
    ]
    # BAD: R1-R2-R3 = -C-C-H (ethyl) and R4 = -CC (ethyl) on symmetric biphenyl -> biphenyl core flip!
    bad_old = ["CC[*:1]", "CC[*:4]"]
    bad_new = [
        f"R1=C([*:{p_anchor}])[*:{p_j1}]",
        f"R2=C([*:{p_j1}])[*:{p_j2}]",
        f"R3=[H][*:{p_j2}]",
        "CC[*:4]",
    ]
    # GOOD1: R1-R2-R3 = -C-C-H (same R1-R2-R3 cut as BAD!) but R4 = F -> NO core flip!
    good1_old = ["CC[*:1]", "F[*:4]"]
    good1_new = [
        f"R1=C([*:{p_anchor}])[*:{p_j1}]",
        f"R2=C([*:{p_j1}])[*:{p_j2}]",
        f"R3=[H][*:{p_j2}]",
        "F[*:4]",
    ]
    # GOOD2: R1-R2-R3 = -C-C-O, R4 = Cl -> clean second class
    good2_old = ["[*:1]CCO", "Cl[*:4]"]
    good2_new = [
        f"R1=C([*:{p_anchor}])[*:{p_j1}]",
        f"R2=C([*:{p_j1}])[*:{p_j2}]",
        f"R3=O[*:{p_j2}]",
        "Cl[*:4]",
    ]

    rows_data = {
        "KEEP": rebuild(new_core, keep_parts),
        "BAD": rebuild(old_core, bad_old),
        "GOOD1": rebuild(old_core, good1_old),
        "GOOD2": rebuild(old_core, good2_old),
    }
    csv = ("id,SMILES\n" + "".join(f"{k},{v}\n" for k, v in rows_data.items())).encode()
    batch = _upload(client, project, csv)

    # Save revision directly on new_core where KEEP is already valid and BAD/GOOD1/GOOD2 still hold old R1 fragments
    initial_assignments = {
        "KEEP": keep_parts,
        "BAD": bad_old,
        "GOOD1": good1_old,
        "GOOD2": good2_old,
    }
    rev, res = save_rules(client, project, batch, [_series(new_core, initial_assignments, name="S1")])
    assert set(res["verified_ids"]) == {"KEEP"}

    # Insert a saved ready linked_chain_ai job where BAD and GOOD1 are in the SAME class,
    # and BAD is the initial representative example!
    pid = project.rsplit("/", 1)[-1]
    job_id = uid()
    rec_bad = {"ids": ["BAD"], "original": "CC[*:1]", "sites": ["R1", "R2", "R3"], "cut": bad_new[:3]}
    rec_good1 = {"ids": ["GOOD1"], "original": "CC[*:1]", "sites": ["R1", "R2", "R3"], "cut": good1_new[:3]}
    rec_good2 = {"ids": ["GOOD2"], "original": "CCO[*:1]", "sites": ["R1", "R2", "R3"], "cut": good2_new[:3]}
    job_result = {
        "status": "ready",
        "group": "S1",
        "source": "workbuddy",
        "assigned": 3,
        "remaining_groups": 0,
        "skipped_families": 0,
        "assignments": {"BAD": bad_new, "GOOD1": good1_new, "GOOD2": good2_new},
        "recommendations": [rec_bad, rec_good1, rec_good2],
        "classes": [
            {"label": "乙基切法类", "reason": "相同乙基切法", "ids": ["BAD", "GOOD1"], "examples": [rec_bad]},
            {"label": "羟乙基切法类", "reason": "羟乙基切法", "ids": ["GOOD2"], "examples": [rec_good2]},
        ],
    }
    with client.app.state.store.connection(write=True) as db:
        db.execute(
            """INSERT INTO jobs(id,project_id,kind,target,payload,status,progress,result,error,created,request_key,timing)
               VALUES(?,?,?,?,?,?,?,?,NULL,?,?,NULL)""",
            (job_id, pid, CHAIN_AI_JOB, rev, encode({"group": "S1"}), "done", "已完成",
             encode(job_result), now(), f"{CHAIN_AI_JOB}:{rev}"),
        )
    return rev, job_id, {"KEEP": keep_parts, "BAD": bad_old, "GOOD1": good1_old, "GOOD2": good2_old}, job_result


def test_preview_isolates_only_ambiguous_row_and_updates_representative(project_client):
    """Mixing a genuinely ambiguous row (BAD) into the same class as GOOD1 must:
    1) isolate only BAD into withheld_ids, keeping GOOD1 and GOOD2 selectable;
    2) update class representative example from BAD to GOOD1;
    3) preserve KEEP and BAD's old assignment when applying selected_ids;
    4) store deferred_classes/deferred_assignments for BAD on the applied revision.
    """
    client, project = project_client
    rev, job_id, initial, _ = _setup_chain_job_project(client, project)
    base = f"{project}/revisions/{rev}/linked-r-splits"

    preview_res = good(client.post(base + "/preview-ai", json={"job_id": job_id}))
    rp = preview_res["repair_preview"]
    assert rp["can_apply"] is True
    assert rp["before"] == 1 and rp["after"] == 3 and rp["protected"] == 1
    assert rp["withheld_ids"] == ["BAD"]
    assert rp["remaining_ids"] == ["BAD"]

    # Class 1 must drop BAD, keep GOOD1, and replace its example representative with GOOD1
    cls1 = next(c for c in preview_res["classes"] if c["label"] == "乙基切法类")
    assert cls1["ids"] == ["GOOD1"]
    assert len(cls1["examples"]) == 1
    assert cls1["examples"][0]["ids"] == ["GOOD1"]

    # Apply only the surviving selected_ids
    selected = [cid for cls in preview_res["classes"] for cid in cls["ids"]]
    assert selected == ["GOOD1", "GOOD2"]
    applied = good(client.post(base + "/apply-ai", json={"job_id": job_id, "selected_ids": selected}))
    new_rev = applied["revision_id"]
    view = good(client.get(f"{project}/revisions/{new_rev}"))
    assert set(view["job"]["result"]["verified_ids"]) == {"KEEP", "GOOD1", "GOOD2"}
    saved_asg = view["revision"]["data"]["groups"][0]["assignments"]
    assert saved_asg["KEEP"] == initial["KEEP"]
    assert saved_asg["BAD"] == initial["BAD"]
    report = view["linked_chain_report"]
    assert report["status"] == "applied"
    assert "BAD" in report["deferred_assignments"]
    assert [c["ids"] for c in report["deferred_classes"]] == [["BAD"]]


def test_repair_and_apply_ai_reject_all_invalid_mutations_and_support_class_ids(project_client):
    """Test both selected_ids and legacy class_ids inputs, plus mandatory rejections:
    duplicate/forged IDs, both inputs at once, modifying verified ID, global/explicit combo failure,
    stale job, and concurrent review.
    """
    client, project = project_client
    rev, job_id, initial, job_result = _setup_chain_job_project(client, project)
    base = f"{project}/revisions/{rev}/linked-r-splits"

    # Reject simultaneous class_ids and selected_ids
    assert client.post(base + "/preview-ai", json={
        "job_id": job_id, "class_ids": ["GOOD2"], "selected_ids": ["GOOD2"],
    }).status_code == 400
    # Reject duplicate selected_ids and duplicate class_ids
    assert client.post(base + "/apply-ai", json={"job_id": job_id, "selected_ids": ["GOOD2", "GOOD2"]}).status_code == 400
    assert client.post(base + "/apply-ai", json={"job_id": job_id, "class_ids": ["GOOD2", "GOOD2"]}).status_code == 400
    # Reject forged IDs
    assert client.post(base + "/apply-ai", json={"job_id": job_id, "selected_ids": ["FORGED"]}).status_code == 400
    assert client.post(base + "/apply-ai", json={"job_id": job_id, "class_ids": ["FORGED"]}).status_code == 400
    # Reject applying BAD directly (ambiguous) via apply-ai
    assert client.post(base + "/apply-ai", json={"job_id": job_id, "selected_ids": ["BAD"]}).status_code == 400

    # Reject modifying an already verified row (KEEP) via save-repair
    grp = good(client.get(f"{project}/revisions/{rev}"))["revision"]["data"]["groups"][0]
    bad_keep = {**grp, "assignments": {**grp["assignments"], "KEEP": initial["GOOD1"]}}
    assert client.post(base + "/save-repair", json={"group": bad_keep, "repair_ids": ["KEEP"]}).status_code == 400
    # Reject breaking KEEP while claiming to repair GOOD2
    break_keep = {**grp, "assignments": {**grp["assignments"], "KEEP": ["Br[*:4]"], "GOOD2": job_result["assignments"]["GOOD2"]}}
    assert client.post(base + "/save-repair", json={"group": break_keep, "repair_ids": ["GOOD2"]}).status_code == 400

    # Legacy class_ids input: select only class 2 (GOOD2), cancelling class 1 -> succeeds and defers BAD & GOOD1
    applied = good(client.post(base + "/apply-ai", json={"job_id": job_id, "class_ids": ["GOOD2"]}))
    new_rev = applied["revision_id"]
    view = good(client.get(f"{project}/revisions/{new_rev}"))
    assert set(view["job"]["result"]["verified_ids"]) == {"KEEP", "GOOD2"}
    assert set(view["linked_chain_report"]["deferred_assignments"]) == {"BAD", "GOOD1"}

    # Stale job / non-head revision must be rejected with 409
    assert client.post(base + "/apply-ai", json={"job_id": job_id, "selected_ids": ["GOOD1"]}).status_code == 409
    assert client.post(f"{project}/revisions/{new_rev}/linked-r-splits/apply-ai", json={
        "job_id": job_id, "selected_ids": ["GOOD1"],
    }).status_code == 409

    # Concurrent review blocks repair/apply on a reviewed revision
    good(client.post(f"{project}/revisions/{new_rev}/review", json={"acknowledge_differences": True}))
    grp2 = good(client.get(f"{project}/revisions/{new_rev}"))["revision"]["data"]["groups"][0]
    assert client.post(f"{project}/revisions/{new_rev}/linked-r-splits/save-repair", json={
        "group": {**grp2, "assignments": {**grp2["assignments"], "GOOD1": job_result["assignments"]["GOOD1"]}},
        "repair_ids": ["GOOD1"],
    }).status_code == 409


def test_repair_blocks_invalidated_explicit_combinations(project_client):
    """If a group has explicit combinations that do not allow the repaired assignment,
    save-repair and preview must reject it instead of silently bypassing explicit combinations.
    """
    client, project = project_client
    old_core = "Oc1ccc([*:3][*:8])cc1"
    ext_core = "Oc1ccc([*:3][*:8][*:9])cc1"
    edge, = linked_r_chain(molecule(old_core))
    parts_a = [f"R3=C([*:{edge.anchor}])[*:{edge.join}]", f"R8=F[*:{edge.join}]"]
    parts_b = [f"R3=C([*:{edge.anchor}])[*:{edge.join}]", f"R8=Cl[*:{edge.join}]"]
    csv = f"id,SMILES\nA,{rebuild(old_core, parts_a)}\nB,{rebuild(old_core, parts_b)}\n".encode()
    batch = _upload(client, project, csv)
    e1, e2 = linked_r_chain(molecule(ext_core))
    ext_a = [f"R3=C([*:{e1.anchor}])[*:{e1.join}]", f"R8=[*:{e1.join}][*:{e2.join}]", f"R9=F[*:{e2.join}]"]
    ext_b = [f"R3=C([*:{e1.anchor}])[*:{e1.join}]", f"R8=[*:{e1.join}][*:{e2.join}]", f"R9=Cl[*:{e2.join}]"]
    # Save on ext_core with explicit combinations allowing ONLY ext_a (missing ext_b!)
    rev, res = save_rules(client, project, batch, [_series(ext_core, {"A": ext_a, "B": parts_b}, combinations=[ext_a])])
    assert set(res["verified_ids"]) == {"A"}
    grp = good(client.get(f"{project}/revisions/{rev}"))["revision"]["data"]["groups"][0]
    candidate = {**grp, "assignments": {**grp["assignments"], "B": ext_b}}
    resp = client.post(f"{project}/revisions/{rev}/linked-r-splits/save-repair", json={
        "group": candidate, "repair_ids": ["B"],
    })
    assert resp.status_code == 400


# =============================================================================
# Item 4: Multi-port standalone core edit & partial_evidence lifecycle
# =============================================================================

def test_standalone_core_edit_partial_evidence_lifecycle(project_client, monkeypatch):
    """Cover ordinary R, X variable, multi-solution with intersection, multi-solution without intersection,
    search limit, reload, restore/undo, forged partial_evidence rejection, and stale evidence eviction.
    """
    client, project = project_client
    # 4 molecules:
    # - OK: symmetric ether linker -> unique standalone match
    # - INTERSECT: symmetric diphenyl core with ordinary F on one ring? Wait:
    #   Make a core with ordinary R2 + standalone multi-port R1:
    #   Core: [*:2]c1ccc([*:1]c2ccccc2)cc1 (asymmetric core because R2 is only on left phenyl!)
    #   Wait: for multi-solution WITH intersection, R2=F is fixed on ALL solutions, while R1 has 2 valid cuts?
    #   Or use core c1ccccc1[*:1]c2ccccc2 (symmetric) for NO intersection, and
    #   core [*:2]c1ccc([*:1]c2ccc([*:3])cc2)cc1 for WITH intersection (e.g., R2=F, R3=F? No, R1 itself has 2 cuts).
    # Let's build a clean multi-solution WITH intersection:
    # Core: [*:2]c1ccc(C(=O)[*:1]c2ccccc2)cc1 ? Wait: standalone_sites returns multiple solutions when
    # a multi-port R1 has >1 valid placement/direction OR scaffold has >1 placement.
    # For asymmetric linker on symmetric core c1ccccc1[*:1]c2ccccc2 -> 2 solutions, NO common fragments.
    # For WITH intersection: symmetric core with SAME ordinary substituent on both rings:
    # [*:2]c1ccc([*:1]c2ccc([*:3])cc2)cc1 -> molecule: Fc1ccc(OCCc2ccc(F)cc2)cc1
    #   Placement 1: R2=F, R3=F, R1=O-C-C ; Placement 2: R2=F, R3=F, R1=C-C-O!
    #   Intersection = ["F[*:2]", "F[*:3]"] (non-empty!) AND candidate_groups has 2 full candidates!
    # For NO intersection: molecule Fc1ccc(OCCc2ccc(Cl)cc2)cc1 -> wait, F vs Cl breaks symmetry?
    #   No, symmetric core [*:2]c1ccc([*:1]c2ccc([*:3])cc2)cc1 matches BOTH orientations:
    #   (R2=F, R3=Cl, R1=OCC) vs (R2=Cl, R3=F, R1=CCO) -> Intersection = [] (EMPTY!) AND 2 candidate_groups!
    old_core = "c1ccccc1[*:9]"
    # Start from a valid ordinary core (e.g. fixed groups or simple 1-port) so every molecule has original_terms
    mol_ok = "Fc1ccc(Oc2ccc(F)cc2)cc1"
    mol_inter = "Fc1ccc(OCCc2ccc(F)cc2)cc1"
    mol_disjoint = "Fc1ccc(OCCc2ccc(Cl)cc2)cc1"
    csv = (
        "id,SMILES\n"
        f"OK,{mol_ok}\n"
        f"INTER,{mol_inter}\n"
        f"DISJOINT,{mol_disjoint}\n"
    ).encode()
    batch = _upload(client, project, csv)
    base_core = "Fc1ccc([*:9])cc1"
    base_asg = {
        "OK": ["[*:9]Oc1ccc(F)cc1"],
        "INTER": ["[*:9]OCCc1ccc(F)cc1"],
        "DISJOINT": ["[*:9]OCCc1ccc(Cl)cc1"],
    }
    rev1, res1 = save_rules(client, project, batch, [_series(base_core, base_asg, name="S")])
    assert res1["exact"]

    new_core = "[*:2]c1ccc([*:1]c2ccc([*:3])cc2)cc1"
    edited = good(core_edit(client, f"{project}/revisions/{rev1}/core", json={"group": "S", "replacement": new_core}))
    rev2 = edited["revision_id"]
    res2 = wait_job(client, project, edited["job_id"])
    assert set(res2["verified_ids"]) == {"OK"}

    # Reload revision and check partial_evidence separation
    v2 = good(client.get(f"{project}/revisions/{rev2}"))
    pe = v2["revision"]["data"]["groups"][0]["partial_evidence"]
    assert "OK" not in pe
    assert set(pe.keys()) == {"INTER", "DISJOINT"}

    # INTER: multi-solution WITH intersection
    e_inter = pe["INTER"]
    assert e_inter["raw_structure"] == mol_inter
    assert e_inter["original_terms"] == base_asg["INTER"]
    assert set(e_inter["fragments"]) == {"F[*:2]", "F[*:3]"}
    assert len(e_inter["candidate_groups"]) == 2
    assert e_inter["candidates_truncated"] is False
    assert e_inter["reason"]

    # DISJOINT: multi-solution WITHOUT intersection -> fragments MUST be empty, candidates separate
    e_dis = pe["DISJOINT"]
    assert e_dis["raw_structure"] == mol_disjoint
    assert e_dis["original_terms"] == base_asg["DISJOINT"]
    assert e_dis["fragments"] == []
    assert len(e_dis["candidate_groups"]) == 2
    assert e_dis["reason"]

    # Check input-traces expose partial_evidence cleanly
    tr_inter = good(client.get(f"{project}/revisions/{rev2}/input-traces/3"))
    assert tr_inter["source"]["id"] == "INTER"
    assert tr_inter["partial_evidence"][0]["raw_structure"] == mol_inter
    assert len(tr_inter["partial_evidence"]) == 1
    assert tr_inter["partial_evidence"][0]["fragments"] == e_inter["fragments"]
    assert len(tr_inter["partial_evidence"][0]["candidate_groups"]) == 2

    # Check search limit case on a fresh core edit
    monkeypatch.setattr(standalone_sites, "MAX_PORT_STATES", 1)
    # Restore rev1 first so we can re-run core edit with search limit
    restored = good(restore_revision(client, f"{project}/revisions/{rev1}/restore"))
    rev3 = restored["revision_id"]
    res3 = wait_job(client, project, restored["job_id"])
    assert res3["exact"]
    assert good(client.get(f"{project}/revisions/{rev3}"))["revision"]["data"]["groups"][0].get("partial_evidence", {}) == {}

    edited_lim = good(core_edit(client, f"{project}/revisions/{rev3}/core", json={"group": "S", "replacement": new_core}))
    rev4 = edited_lim["revision_id"]
    wait_job(client, project, edited_lim["job_id"])
    pe_lim = good(client.get(f"{project}/revisions/{rev4}"))["revision"]["data"]["groups"][0]["partial_evidence"]
    assert "OK" in pe_lim and pe_lim["OK"]["fragments"] == [] and pe_lim["OK"]["candidates_truncated"] is True
    monkeypatch.undo()

    # Forged partial_evidence submitted via POST /revisions MUST be ignored
    v2_rules = good(client.get(f"{project}/revisions/{rev2}"))["revision"]["data"]
    forged_rules = {
        **v2_rules,
        "parent_id": rev4,
        "groups": [{
            **v2_rules["groups"][0],
            "assignments": {**v2_rules["groups"][0]["assignments"], "INTER": e_inter["candidate_groups"][0]},
            "partial_evidence": {
                "OK": {
                    "core_snapshot": new_core,
                    "assignment_snapshot": "0" * 64,
                    "original_terms": ["FORGED[*:9]"],
                    "raw_structure": "C",
                    "fragments": ["FORGED[*:2]"],
                    "candidate_groups": [],
                    "reason": "forged",
                    "candidates_truncated": False,
                }
            },
        }],
    }
    saved_forged = good(client.post(project + "/revisions", json=forged_rules))
    rev5 = saved_forged["revision_id"]
    wait_job(client, project, saved_forged["job_id"])
    pe5 = good(client.get(f"{project}/revisions/{rev5}"))["revision"]["data"]["groups"][0]["partial_evidence"]
    # Forged OK must NOT exist; INTER assignment changed so stale INTER evidence must be cleared!
    assert "OK" not in pe5
    assert "INTER" not in pe5


def test_standalone_core_edit_with_x_variable_preserves_partial_evidence(project_client):
    """Standalone core edit on a group carrying an X atom variable must record partial_evidence
    for pending rows and evict stale evidence once core changes again.
    """
    client, project = project_client
    # Molecule with pyridine/benzene X1 + symmetric linker vs asymmetric linker
    # X1=N on one ring, core has X1 + standalone R1:
    # Actually make a symmetric core with X1 at para-like position? If X1=C, c1ccccc1[*:1]c2ccccc2 is symmetric!
    csv = b"id,SMILES\nSYM,c1ccccc1Oc2ccccc2\nASYM,c1ccccc1OCCc2ccccc2\n"
    batch = _upload(client, project, csv)
    # Initial core with X1=C on one ring (using atom_choices) and ordinary R9
    init_core = "[cH:1]1ccccc1[*:9]"
    init_asg = {
        "SYM": ["X1=CH", "[*:9]Oc1ccccc1"],
        "ASYM": ["X1=CH", "[*:9]OCCc1ccccc1"],
    }
    rev1, res1 = save_rules(client, project, batch, [
        _series(init_core, init_asg, name="XS", x_sites=1, atom_choices={"X1": ["CH", "N"]})
    ])
    assert res1["exact"]

    new_core = "[cH:1]1ccccc1[*:1]c2ccccc2"
    edited = good(core_edit(client, f"{project}/revisions/{rev1}/core", json={"group": "XS", "replacement": new_core}))
    rev2 = edited["revision_id"]
    res2 = wait_job(client, project, edited["job_id"])
    assert set(res2["verified_ids"]) == {"SYM"}
    pe = good(client.get(f"{project}/revisions/{rev2}"))["revision"]["data"]["groups"][0]["partial_evidence"]
    assert "ASYM" in pe
    assert pe["ASYM"]["original_terms"] == init_asg["ASYM"]
    assert pe["ASYM"]["fragments"] == []
    assert len(pe["ASYM"]["candidate_groups"]) == 2
    assert "SYM" not in pe


# =============================================================================
# Item 5: Readonly scheme preview, adoption optimistic locks, reference/text gates
# =============================================================================

def test_scheme_preview_readonly_and_adoption_guards(project_client):
    """Verify:
    1) preview_only=true and total-formula GET never change head_id or create revisions;
    2) switch checks expected_head, expected_target, expected_job;
    3) stale algorithm_version, unverified reference alignment (status / review_ids / unassessed_ids),
       and failing text_audit are all blocked from direct adoption;
    4) saved unique formula with non-consistent alignment blocks clean review and flags Word export.
    """
    client, project = project_client
    data = (
        b"id,SMILES\n"
        b"A,Fc1ccc(Cc2ccccn2)cc1\n"
        b"B,Fc1ccc(CCc2ccccn2)cc1\n"
        b"C,Fc1ccc(COCc2ccccn2)cc1\n"
    )
    batch = _upload(client, project, data)
    records = good(client.get(f"{project}/batches/{batch}"))["records"]
    groups = [{"name": row["id"], "core": row["key"], "assignments": {row["id"]: []}, "combinations": None}
              for row in records]
    rev1, _ = save_rules(client, project, batch, groups)

    # Run total-formula (programmatic)
    tf_route = f"{project}/revisions/{rev1}/total-formula"
    tf_job = good(client.post(tf_route))["job_id"]
    candidate = wait_job(client, project, tf_job)
    assert candidate["status"] == "verified"

    # Read-only viewing MUST NOT change head or create revisions
    pid = project.rsplit("/", 1)[-1]
    with client.app.state.store.connection() as db:
        count_before = db.execute("SELECT COUNT(*) FROM revisions WHERE project_id=?", (pid,)).fetchone()[0]
    good(client.get(tf_route))
    good(client.get(f"{project}/revisions/{rev1}?preview_only=true"))
    assert good(client.get(project))["project"]["head_id"] == rev1
    with client.app.state.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM revisions WHERE project_id=?", (pid,)).fetchone()[0] == count_before

    # Optimistic lock checks on switch
    assert client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "unique", "expected_head": "wrong-head", "expected_job": tf_job,
    }).status_code == 409
    assert client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "unique", "expected_head": rev1, "expected_job": "wrong-job",
    }).status_code == 409

    # Block adoption when algorithm_version is stale
    with client.app.state.store.connection(write=True) as db:
        stale = {**candidate, "algorithm_version": ALIGNMENT_VERSION - 1}
        db.execute("UPDATE jobs SET result=? WHERE id=?", (encode(stale), tf_job))
    assert client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "unique", "expected_head": rev1, "expected_job": tf_job,
    }).status_code == 409
    assert client.post(tf_route + "/save").status_code == 409

    # Block adoption when alignment has review_ids or non-consistent status
    for bad_align in (
        {"status": "needs_review", "message": "连接位置待核对"},
        {"status": "consistent", "review_ids": ["A"], "unassessed_ids": []},
        {"status": "consistent", "review_ids": [], "unassessed_ids": ["B"]},
    ):
        with client.app.state.store.connection(write=True) as db:
            db.execute("UPDATE jobs SET result=? WHERE id=?", (encode({**candidate, "alignment": bad_align}), tf_job))
        assert client.post(f"{project}/stage1-scheme/switch", json={
            "scheme": "unique", "expected_head": rev1, "expected_job": tf_job,
        }).status_code == 409
        assert client.post(tf_route + "/save").status_code == 409

    # Restore valid candidate and test model-assisted candidate preview & adoption guards too
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET result=? WHERE id=?", (encode(candidate), tf_job))
        # Seed a model-assisted candidate job with unverified alignment -> must also be blocked
        assisted_id = uid()
        bad_assisted = {**candidate, "alignment": {"status": "needs_review", "message": "模型参考位置待核对"}}
        db.execute(
            """INSERT INTO jobs(id,project_id,kind,target,payload,status,progress,result,error,created,request_key,timing)
               VALUES(?,?,?,?,?,?,?,?,NULL,?,?,NULL)""",
            (assisted_id, pid, "total_formula_assisted", rev1, encode({}), "done", "已完成",
             encode(bad_assisted), now(), f"total_formula_assisted:{rev1}"),
        )
    assert client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "unique", "assisted": True, "recreate": True,
        "expected_head": rev1, "expected_job": assisted_id,
    }).status_code == 409

    # Valid adoption with matching expected_head and expected_job succeeds
    adopted = good(client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "unique", "expected_head": rev1, "expected_job": tf_job,
    }))
    assert adopted["created"] is True
    u_rev = adopted["revision_id"]

    # Switching back to grouped checks expected_target
    assert client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "grouped", "expected_head": u_rev, "expected_target": "wrong-target",
    }).status_code == 409
    # And expected_job cannot be passed when target track already exists without recreate
    assert client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "grouped", "expected_head": u_rev, "expected_job": tf_job,
    }).status_code == 409
    back = good(client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "grouped", "expected_head": u_rev, "expected_target": rev1,
    }))
    assert back["created"] is False and back["revision_id"] == rev1

    # Switch back to u_rev and inject non-consistent alignment in coverage snapshot to verify
    # review block + Word export difference notice
    good(client.post(f"{project}/stage1-scheme/switch", json={
        "scheme": "unique", "expected_head": rev1, "expected_target": u_rev,
    }))
    with client.app.state.store.connection(write=True) as db:
        job_row = db.execute("SELECT id, result FROM jobs WHERE target=? AND kind='coverage'", (u_rev,)).fetchone()
        res = json.loads(job_row["result"])
        res["alignment"] = {"status": "consistent", "review_ids": ["A"], "unassessed_ids": []}
        res["validation"]["version"] = VALIDATION_VERSION - 1  # force re-validation preserving alignment
        db.execute("UPDATE jobs SET result=? WHERE id=?", (encode(res), job_row["id"]))

    # preview_only=true recomputes in memory without mutating DB
    u_preview = good(client.get(f"{project}/revisions/{u_rev}?preview_only=true"))
    assert u_preview["job"]["result"]["validation"]["checks"]["reference"] is False
    assert u_preview["job"]["result"]["validation"]["status"] == "needs_correction"

    # Normal review MUST be blocked (409)
    assert client.post(f"{project}/revisions/{u_rev}/review", json={}).status_code == 409

    # Word export MUST clearly mark draft as pending review and mention 通式的参考连接位置
    word_resp = client.get(f"{project}/revisions/{u_rev}/word")
    assert word_resp.status_code == 200
    doc = Document(io.BytesIO(word_resp.content))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "待核对稿" in text
    assert "通式的参考连接位置" in text

    # Acknowledge differences review succeeds while preserving non-verified validation status
    good(client.post(f"{project}/revisions/{u_rev}/review", json={
        "acknowledge_differences": True,
        "expected_result_digest": u_preview["stage1_assessment"]["current"]["result_digest"],
    }))
    u_after = good(client.get(f"{project}/revisions/{u_rev}"))
    assert u_after["job"]["result"]["validation"]["status"] == "needs_correction"


# =============================================================================
# Item 6: Synthetic pyridine 2x2 combinations, readonly preview, POST new revision, restore
# =============================================================================

def test_pyridine_2x2_combination_limits_and_review_gate(project_client, monkeypatch):
    """Synthetic pyridine 2x2 missing one cell -> 1 extra structure:
    - GET combination-limits is strictly readonly;
    - Normal review blocks extra structures & incomplete scope;
    - POST combination-limits?enable=true creates a verified revision with claim limit text & Word;
    - POST combination-limits?enable=false removes limits and restores extra structure;
    - Restore returns to the previous limited version.
    """
    client, project = project_client
    core = "[*:1]c1nccc([*:2])c1"
    # 2x2 grid (R1 in {F, Cl}, R2 in {C, CC}) missing (Cl, CC) -> 3 inputs, 1 extra structure
    asg = {
        "P1": ["F[*:1]", "C[*:2]"],
        "P2": ["F[*:1]", "CC[*:2]"],
        "P3": ["Cl[*:1]", "C[*:2]"],
    }
    csv = ("id,SMILES\n" + "".join(f"{k},{rebuild(core, v)}\n" for k, v in asg.items())).encode()
    batch = _upload(client, project, csv)
    rev1, res1 = save_rules(client, project, batch, [_series(core, asg, name="吡啶系列")])
    assert res1["exact"] is True
    assert res1["validation"]["status"] == "expanded"
    assert len(res1["draft_scope"]["extra_examples"]) == 1
    assert res1["draft_scope"]["extra_examples"][0]["fragments"] is not None

    # Normal review MUST block draft with extra structure
    assert client.post(f"{project}/revisions/{rev1}/review", json={}).status_code == 409

    # GET combination-limits?enable=true is strictly readonly
    pid = project.rsplit("/", 1)[-1]
    with client.app.state.store.connection() as db:
        revs_before = db.execute("SELECT COUNT(*) FROM revisions WHERE project_id=?", (pid,)).fetchone()[0]
    lim_preview = good(client.get(f"{project}/revisions/{rev1}/combination-limits?enable=true"))
    assert lim_preview["status"] == "verified"
    assert len(lim_preview["draft_scope"]["covered_ids"]) == 3
    assert lim_preview["draft_scope"]["extra_examples"] == []
    assert lim_preview["draft_scope"]["limited_groups"] == ["吡啶系列"]
    assert len(lim_preview["paragraphs"]) >= 1
    assert lim_preview["issues"] == []
    with client.app.state.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM revisions WHERE project_id=?", (pid,)).fetchone()[0] == revs_before
    assert good(client.get(project))["project"]["head_id"] == rev1

    # POST combination-limits?enable=true creates new verified revision
    saved_lim = client.post(f"{project}/revisions/{rev1}/combination-limits?enable=true")
    assert saved_lim.status_code == 202
    rev2 = saved_lim.json()["revision_id"]
    assert rev2 != rev1
    v2 = good(client.get(f"{project}/revisions/{rev2}"))
    assert v2["job"]["result"]["validation"]["status"] == "verified"
    assert v2["job"]["result"]["draft_scope"]["extra_examples"] == []
    assert v2["revision"]["data"]["write_combination_limits"] is True

    # Word export on limited revision includes combination limit text
    w_lim = client.get(f"{project}/revisions/{rev2}/word")
    assert w_lim.status_code == 200
    doc_lim = Document(io.BytesIO(w_lim.content))
    lim_text = "\n".join(p.text for p in doc_lim.paragraphs)
    assert any(para["text"][:10] in lim_text for para in lim_preview["paragraphs"])

    # GET & POST enable=false cancels limits
    unlim_preview = good(client.get(f"{project}/revisions/{rev2}/combination-limits?enable=false"))
    assert unlim_preview["status"] == "expanded"
    assert len(unlim_preview["draft_scope"]["extra_examples"]) == 1
    assert unlim_preview["draft_scope"]["limited_groups"] == []
    assert good(client.get(project))["project"]["head_id"] == rev2

    blocked = client.post(f"{project}/revisions/{rev2}/combination-limits?enable=false")
    assert blocked.status_code == 409 and blocked.json()["detail"]["strict"]["risks"] == unlim_preview["risks"]
    assert good(client.get(project))["project"]["head_id"] == rev2
    saved_unlim = client.post(f"{project}/revisions/{rev2}/changes/apply", json={
        "preview_id": unlim_preview["preview_id"], "choice": "strict", "confirmed": True,
    })
    assert saved_unlim.status_code == 202
    rev3 = saved_unlim.json()["revision_id"]
    v3 = good(client.get(f"{project}/revisions/{rev3}"))
    assert v3["job"]["result"]["validation"]["status"] == "expanded"
    assert client.post(f"{project}/revisions/{rev3}/review", json={}).status_code == 409

    # Restore previous version (rev2) returns to verified limited state and allows clean review
    restored = good(restore_revision(client, f"{project}/revisions/{rev2}/restore"))
    rev4 = restored["revision_id"]
    res4 = wait_job(client, project, restored["job_id"])
    assert res4["validation"]["status"] == "verified"
    assert clean_stage1(res4) is True
    good(client.post(f"{project}/revisions/{rev4}/review", json={}))

    # The example display limit is independent of the actual audit budget.
    big_asg = {
        "B1": ["F[*:1]", "C[*:2]"],
        "B2": ["Cl[*:1]", "CC[*:2]"],
        "B3": ["Br[*:1]", "CCC[*:2]"],
    }
    big_csv = ("id,SMILES\n" + "".join(f"{k},{rebuild(core, v)}\n" for k, v in big_asg.items())).encode()
    batch2 = _upload(client, project, big_csv)
    rev_full, res_full = save_rules(client, project, batch2, [_series(core, big_asg, name="吡啶3x3")])
    assert res_full["draft_scope"]["complete"] and res_full["draft_scope"]["extra_count"] == 6
    assert res_full["validation"]["status"] == "expanded"
    assert client.post(f"{project}/revisions/{rev_full}/review", json={}).status_code == 409

    # A genuinely interrupted search must also block clean review.
    from functools import partial
    from markush import stage1_validation
    monkeypatch.setattr(stage1_validation, "audit_stage1_scope", partial(stage1_validation.audit_stage1_scope, limit=4))
    batch3 = _upload(client, project, big_csv)
    rev_part, res_part = save_rules(client, project, batch3, [_series(core, big_asg, name="吡啶限额")])
    assert res_part["draft_scope"]["complete"] is False
    assert res_part["draft_scope"]["stop_reasons"] == ["budget"]
    assert res_part["validation"]["status"] == "partial"
    assert client.post(f"{project}/revisions/{rev_part}/review", json={}).status_code == 409

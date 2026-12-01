import csv
import io
import time
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient

from markush.app import create_app
from markush.chemistry import decompose, identity, molecule, rebuild
from markush.linked_r_batch import (
    ai_split_linked_r,
    apply_position_split,
    apply_review_cut,
    auto_split_linked_r,
    batch_split,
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

        # Attaching R5 to R3 picks one position rule that covers the entire batch.
        linked_core = "C(#C[*:1])c1c([*:2])c2cnc([*:3][*:5])[cH:1]c2n([*:4])c1=[O:2]"
        edited = good(client.post(f"{project}/revisions/{rev1}/core", json={
            "group": "式 I",
            "replacement": linked_core,
            "format": "smiles",
        }))
        job2 = _wait_job_long(client, project, edited["job_id"])
        assert job2["exact"], job2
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
        assert any("R5选自" in t for t in texts)

        word = client.get(f"{project}/revisions/{rev2}/word")
        assert word.status_code == 200
        doc = Document(io.BytesIO(word.content))
        body_text = "\n".join(p.text for p in doc.paragraphs)
        assert "R3选自" in body_text and "R5选自" in body_text

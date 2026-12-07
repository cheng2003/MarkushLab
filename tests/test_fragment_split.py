import io

from docx import Document
from fastapi.testclient import TestClient
from rdkit import Chem

from markush.app import create_app
from markush.chemistry import draft_figure_molfile, molecule, rebuild, substituent_variable_label
from markush.fragment_split import match_fragment_to_template, molfile_to_mapped_smiles, parse_fragment_template
from test_workflow import HEADERS, PASSWORD, good, login, wait_job


def _molfile(smiles):
    return draft_figure_molfile(molecule(smiles), 0, substituent=True)


def test_parse_and_match_fragment_template_with_multiple_sub_sites_and_hydrogen():
    original = "COc1ccc([*:2])cc1F"
    site, scaffold, sub_count = parse_fragment_template(original, _molfile("[*:2]c1ccc([*:1])c([*:3])c1"))
    assert site == 2
    assert sub_count == 2

    # Substituted on both positions
    both = match_fragment_to_template("COc1ccc([*:2])cc1F", scaffold, sub_count)
    assert both is not None
    assert all(part is not None for part in both)

    # Unsubstituted at one position -> None (H)
    one_h = match_fragment_to_template("COc1ccc([*:2])cc1", scaffold, sub_count)
    assert one_h is not None
    assert one_h.count(None) == 1

    # Unsubstituted phenyl -> both H
    both_h = match_fragment_to_template("c1ccc([*:2])cc1", scaffold, sub_count)
    assert both_h == (None, None)

    # Extra substituent at a non-variable ring carbon must NOT match
    extra = match_fragment_to_template("COc1cc(C)c([*:2])cc1F", scaffold, sub_count)
    assert extra is None

    # Different heterocycle must NOT match
    pyridine = match_fragment_to_template("Cc1ncccc1[*:2]", scaffold, sub_count)
    assert pyridine is None


def test_parse_fragment_template_rejects_duplicate_site_and_bridges():
    # Reusing the mother attachment site number for a new sub-variable
    try:
        parse_fragment_template("CCOc1ccc([*:2])cc1", "[*:2]c1ccc([*:2])cc1", replacement_format="smiles")
        assert False, "expected duplicate site error"
    except ValueError as exc:
        assert "不能与原连接端 R2 重复" in str(exc)

    # Bridging 2-site fragment is rejected gracefully
    try:
        parse_fragment_template("[*:1]CCC[*:2]", "[*:1]CC([*:3])C[*:2]", replacement_format="smiles")
        assert False, "expected bridge rejection"
    except ValueError as exc:
        assert "单个 R 位" in str(exc)


def test_molfile_to_mapped_smiles_preserves_r_ports():
    block = _molfile("[*:3]C[*:1]")
    mapped = molfile_to_mapped_smiles(block)
    mol = molecule(mapped)
    assert sorted(a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomicNum() == 0) == [1, 3]


def test_fragment_split_preview_apply_word_export_and_remove(tmp_path):
    aromatic = [
        "COc1ccc([*:2])cc1F",
        "CCOc1ccc([*:2])cc1Cl",
        "COc1ccc([*:2])cc1",
        "c1ccc([*:2])cc1Cl",
        "c1ccc([*:2])cc1",
    ]
    heterocyclic = ["Cc1ncccc1[*:2]", "CCc1ncccc1[*:2]"]
    fragments = aromatic + heterocyclic + ["Br[*:2]"]
    core = molecule("c1ccccc1[*:2]")
    assignments = {f"M{idx}": [frag] for idx, frag in enumerate(fragments, 1)}
    rows = ["id,SMILES"]
    for key, (frag,) in assignments.items():
        mol = Chem.molzip(core, molecule(frag))
        Chem.SanitizeMol(mol)
        rows.append(f"{key},{Chem.MolToSmiles(mol)}")

    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "片段拆分子位点测试"}))["id"]
        imported = good(client.post(project + "/imports", files={
            "file": ("split.csv", "\n".join(rows).encode(), "text/csv"),
        }))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "基础稿",
            "groups": [{"name": "式 I", "core": "c1ccccc1[*:2]", "assignments": assignments}],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        rev1 = saved["revision_id"]

        # 1. Preview splitting aromatic R2 fragments into R2a & R2b
        template_molfile = _molfile("[*:2]c1ccc([*:1])c([*:3])c1")
        preview = good(client.post(f"{project}/revisions/{rev1}/fragment-split/preview", json={
            "original": "COc1ccc([*:2])cc1F",
            "template": template_molfile,
            "format": "molfile",
            "display_mode": "independent",
        }))
        assert preview["site"] == 2
        assert preview["variables"] == ["R2a", "R2b"]
        assert preview["matched_count"] == 5
        assert preview["matched_molecule_count"] == 5
        assert preview["unmatched_count"] == 3
        assert {
            substituent_variable_label(a)
            for a in molecule(preview["figure"]).GetAtoms()
            if substituent_variable_label(a)
        } == {"R2a", "R2b"}

        # 2. Apply split -> new Stage 1 revision stays exact coverage + renders patent hierarchy
        applied = good(client.post(f"{project}/revisions/{rev1}/fragment-split", json={
            "original": "COc1ccc([*:2])cc1F",
            "template": template_molfile,
            "format": "molfile",
            "display_mode": "independent",
        }))
        assert wait_job(client, project, applied["job_id"])["exact"]
        rev2 = applied["revision_id"]

        detail = good(client.get(f"{project}/revisions/{rev2}"))
        draft = detail["stage1_draft"]
        assert draft["text_audit"]["ok"]
        assert len(draft["sub_definitions"]) == 1
        split_id = draft["sub_definitions"][0]["id"]
        lines = [block["text"] for block in draft["body"] if block["kind"] == "text"]
        assert any("在一些实施方案中，R2a选自" in line for line in lines)
        assert any("在一些实施方案中，R2b选自" in line for line in lines)
        assert any("上述含R2a和R2b的R2基团具体选自" in line for line in lines)
        assert any("在另一些实施方案中，R2选自" in line for line in lines)

        # 3. Export Word and verify inline sub-variable paragraphs & drawings
        word = client.get(f"{project}/revisions/{rev2}/word")
        assert word.is_success
        docx = Document(io.BytesIO(word.content))
        doc_lines = [p.text for p in docx.paragraphs]
        assert any("在一些实施方案中，R2a选自" in line for line in doc_lines)
        assert any("在一些实施方案中，R2b选自" in line for line in doc_lines)
        assert any("上述含R2a和R2b的R2基团具体选自" in line for line in doc_lines)

        # 4. Add a second parallel split on remaining heterocyclic R2 fragments -> named R2c
        py_template = _molfile("[*:2]c1cccnc1[*:1]")
        applied2 = good(client.post(f"{project}/revisions/{rev2}/fragment-split", json={
            "original": "Cc1ncccc1[*:2]",
            "template": py_template,
            "format": "molfile",
        }))
        assert wait_job(client, project, applied2["job_id"])["exact"]
        rev3 = applied2["revision_id"]
        detail3 = good(client.get(f"{project}/revisions/{rev3}"))
        assert [item["variables"] for item in detail3["stage1_draft"]["sub_definitions"]] == [["R2a", "R2b"], ["R2c"]]

        # 5. Remove the first split -> second split renumbers cleanly to R2a
        removed = good(client.post(f"{project}/revisions/{rev3}/fragment-split/remove", json={
            "split_id": split_id,
            "group": "式 I",
        }))
        assert wait_job(client, project, removed["job_id"])["exact"]
        detail4 = good(client.get(f"{project}/revisions/{removed['revision_id']}"))
        assert [item["variables"] for item in detail4["stage1_draft"]["sub_definitions"]] == [["R2a"]]


def test_edit_child_value_and_template_rebuilds_only_the_selected_sub_definition(tmp_path):
    app = create_app(tmp_path)
    groups = [
        {"name": "甲", "core": "c1ccccc1[*:4]", "assignments": {"A": ["CC[*:4]"], "B": ["CCC[*:4]"]}},
        {"name": "乙", "core": "[*:4]c1ccccn1", "assignments": {"C": ["CC[*:4]"], "D": ["CCC[*:4]"]}},
        {"name": "丙", "core": "Oc1ccc([*:2])cc1", "assignments": {"E": ["C[*:2]"]}},
    ]
    rows = "id,SMILES\n" + "".join(f"{identifier},{rebuild(group['core'], parts)}\n"
                                  for group in groups for identifier, parts in group["assignments"].items())
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "子位点画布编辑"}))["id"]
        batch = good(client.post(project + "/imports", files={"file": ("split.csv", rows.encode())}))["batch_id"]
        saved = good(client.post(project + "/revisions", json={"batch_id": batch, "stage": 1, "title": "基础稿", "groups": groups}))
        for name in ("甲", "乙"):
            assert wait_job(client, project, saved["job_id"])["exact"]
            path = project + "/revisions/" + saved["revision_id"]
            saved = good(client.post(path + "/fragment-split", json={
                "group": name, "original": "CC[*:4]", "template": "[*:4]C[*:7]", "format": "smiles",
            }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        path = project + "/revisions/" + saved["revision_id"]
        draft = good(client.get(path))["stage1_draft"]
        definitions = {item["group"]: item for item in draft["sub_definitions"]}
        first, second = definitions["甲"], definitions["乙"]
        shared = next(figure for figure in draft["fragments"] if figure["smiles"] == "C[*:2]")
        linked_blocks = [block for block in draft["body"] if any(
            ref["label"] == shared["label"] for part in block.get("display_parts", []) for ref in part.get("structures", []))]
        assert {block.get("fragment_edit", {}).get("split_id") for block in linked_blocks} == {first["id"], second["id"], None}

        request = {"group": "甲", "split_id": first["id"], "original": "C[*:2]", "replacement": "N[*:2]"}
        assert client.post(path + "/fragment", json={**request, "split_id": second["id"]}).status_code == 404
        child = good(client.post(path + "/fragment", json=request))
        coverage = wait_job(client, project, child["job_id"])
        assert coverage["missing_ids"] == ["A"] and len(coverage["extras"]) == 1
        path = project + "/revisions/" + child["revision_id"]
        detail = good(client.get(path))
        first_group, other_group, plain_group = detail["revision"]["data"]["groups"]
        assert first_group["assignments"] == {"A": ["NC[*:4]"], "B": ["CCC[*:4]"]}
        assert other_group["assignments"] == groups[1]["assignments"]
        assert plain_group["assignments"] == groups[2]["assignments"]
        assert detail["stage1_draft"]["text_audit"]["ok"]

        edited_template = good(client.post(path + "/fragment", json={
            "group": "甲", "split_id": first["id"], "original": first["figure"], "replacement": "N([*:1])[*:2]",
        }))
        coverage = wait_job(client, project, edited_template["job_id"])
        assert coverage["missing_ids"] == ["A", "B"] and len(coverage["extras"]) == 2
        newest = project + "/revisions/" + edited_template["revision_id"]
        detail = good(client.get(newest))
        first_group = detail["revision"]["data"]["groups"][0]
        assert first_group["assignments"] == {"A": ["NN[*:4]"], "B": ["CCN[*:4]"]}
        assert first_group["sub_definitions"][0]["id"] == first["id"]
        assert detail["stage1_draft"]["text_audit"]["ok"]
        assert client.get(newest + "/word").status_code == 200


def test_hzx_146_r3_r5_multi_round_split_rewrites_clean_per_site_draft(tmp_path):
    from pathlib import Path
    from markush.chemistry import import_csv
    from markush.total_formula import propose_total_formula

    csv_bytes = Path("datasets/HZX_146.csv").read_bytes()
    records = import_csv(csv_bytes)
    for row in records:
        if "unspecified_stereo" in row["problems"]:
            row["problems"] = [p for p in row["problems"] if p != "unspecified_stereo"]
            row.setdefault("warnings", []).append("unspecified_stereo")
    total = propose_total_formula(records)
    assert total["status"] == "verified"
    group = dict(total["group"])
    group["core"] = group["core"].replace("[*:3]", "[*:3][*:5]")

    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "HZX R3-R5 重写验证"}))["id"]
        imported = good(client.post(project + "/imports", files={"file": ("HZX_146.csv", csv_bytes, "text/csv")}))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "HZX R3-R5",
            "groups": [group],
        }))
        wait_job(client, project, saved["job_id"], timeout=60)
        rev1 = saved["revision_id"]

        # Multi-round cumulative batch split on HZX_146: round 1 (-NH-, 145 mols) + round 2 (-O-, 1 mol)
        split_url = f"{project}/revisions/{rev1}/linked-r-splits"
        working = dict(group["assignments"])
        cat1 = good(client.post(split_url, json={"group": group["name"], "assignments": working}))
        assert cat1["total"] == 146 and cat1["remaining"] == 146
        top1 = cat1["options"][0]
        assert top1["matching"] == 145
        res1 = good(client.post(split_url, json={
            "group": group["name"], "retained_fragment": top1["retained_fragment"], "assignments": working,
        }))
        working.update(res1["assignments"])

        cat2 = good(client.post(split_url, json={"group": group["name"], "assignments": working}))
        assert cat2["preserved"] == 145 and cat2["remaining"] == 1
        top2 = cat2["options"][0]
        assert top2["matching"] == 1
        res2 = good(client.post(split_url, json={
            "group": group["name"], "retained_fragment": top2["retained_fragment"], "assignments": working,
        }))
        working.update(res2["assignments"])
        cat3 = good(client.post(split_url, json={"group": group["name"], "assignments": working}))
        assert cat3["preserved"] == 146 and cat3["remaining"] == 0

        # Save split revision -> verify 146/146 exact coverage + clean 7-paragraph per-site patent draft (NOT 146 rows!)
        updated_group = {**group, "assignments": working}
        rev2_res = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "parent_id": rev1, "title": "HZX R3-R5 已拆分",
            "groups": [updated_group],
        }))
        outcome = wait_job(client, project, rev2_res["job_id"], timeout=60)
        assert outcome["exact"] and len(outcome["verified_ids"]) == 146

        detail = good(client.get(f"{project}/revisions/{rev2_res['revision_id']}"))
        draft = detail["stage1_draft"]
        assert draft["text_audit"]["ok"]
        limit_lines = [block["text"] for block in draft["body"] if block.get("role") == "limit"]
        assert len(limit_lines) == 7  # X1, X2, R1, R2, R3, R4, R5 — NOT 146 combination rows!
        assert any(line.startswith("在一些实施方案中，X1") for line in limit_lines)
        assert any(line.startswith("在一些实施方案中，R3选自") and "连接骨架、R5" in line for line in limit_lines)
        assert any(line.startswith("在一些实施方案中，R4选自") for line in limit_lines)
        assert any(line.startswith("在一些实施方案中，R5选自") and "连接R3" in line for line in limit_lines)

        word = client.get(f"{project}/revisions/{rev2_res['revision_id']}/word")
        assert word.is_success
        docx = Document(io.BytesIO(word.content))
        assert not any("相连 R 位按下列整组取值搭配" in p.text for p in docx.paragraphs)
        assert any("R5选自" in p.text and "连接R3" in p.text for p in docx.paragraphs)

        # Also test one-step core edit: saving R3->R3-R5 directly auto-splits all 146/146 and rewrites the draft immediately!
        orig_group = dict(total["group"])
        rev_orig = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "parent_id": rev2_res["revision_id"], "title": "HZX 原通式",
            "groups": [orig_group],
        }))
        assert wait_job(client, project, rev_orig["job_id"], timeout=60)["exact"]
        new_core_smiles = orig_group["core"].replace("[*:3]", "[*:3][*:5]")
        core_edit = good(client.post(f"{project}/revisions/{rev_orig['revision_id']}/core", json={
            "group": orig_group["name"], "replacement": new_core_smiles, "format": "smiles",
        }))
        auto_outcome = wait_job(client, project, core_edit["job_id"], timeout=60)
        assert auto_outcome["exact"] and len(auto_outcome["verified_ids"]) == 146
        auto_detail = good(client.get(f"{project}/revisions/{core_edit['revision_id']}"))
        assert auto_detail["stage1_draft"]["text_audit"]["ok"]
        auto_lines = [b["text"] for b in auto_detail["stage1_draft"]["body"] if b.get("role") == "limit"]
        assert len(auto_lines) == 7
        assert any(line.startswith("在一些实施方案中，R5选自") for line in auto_lines)

        # And remerge=True lets the user switch to a different cut later!
        remerged = good(client.post(f"{project}/revisions/{core_edit['revision_id']}/linked-r-splits", json={
            "group": orig_group["name"], "remerge": True,
        }))
        assert remerged["remaining"] == 146 and len(remerged["options"]) > 5

import io

from docx import Document
from fastapi.testclient import TestClient
from rdkit import Chem

from markush.app import create_app
from markush.chemistry import draft_figure_molfile, molecule, substituent_variable_label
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
        assert any("其中 R2a 选自" in line and "；R2b 选自" in line for line in lines)
        assert any("上述含R2a和R2b的R2基团具体选自" in line for line in lines)
        assert any("在另一些实施方案中，R2选自" in line for line in lines)

        # 3. Export Word and verify inline sub-variable paragraphs & drawings
        word = client.get(f"{project}/revisions/{rev2}/word")
        assert word.is_success
        docx = Document(io.BytesIO(word.content))
        doc_lines = [p.text for p in docx.paragraphs]
        assert any("其中 R2a 选自" in line and "；R2b 选自" in line for line in doc_lines)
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

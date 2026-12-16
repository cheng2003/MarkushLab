from stage1_test_actions import core_edit
import io
import json
import re

from docx import Document
from fastapi.testclient import TestClient

from markush.app import create_app
from markush.chemdraw import cdxml
from markush.chemistry import (
    CUSTOM_SITE_AAM_OFFSET,
    core_site_labels,
    draft_figure_molfile_with_labels,
    molecule,
    svg,
    validate_draft_structure,
)
from test_workflow import HEADERS, PASSWORD, good, login, wait_job


def _replace_v3000_rgroup(molfile, r_number, custom_label, *, preserve_port=True):
    """Simulate Editor.jsx converting R<r_number> into a custom variable alias on V3000."""
    lines = molfile.splitlines()
    out = []
    for line in lines:
        if f"RGROUPS=(1 {r_number})" in line:
            aam = CUSTOM_SITE_AAM_OFFSET + r_number if preserve_port else 0
            line = re.sub(r"\s+RGROUPS=\(1 \d+\)", "", line)
            line = re.sub(
                r'^(M  V30 \d+ )R#(\s+-?\d+(?:\.\d+)?\s+-?\d+(?:\.\d+)?\s+-?\d+(?:\.\d+)?\s+)\d+',
                rf'\g<1>"{custom_label}"\g<2>{aam}',
                line,
            )
        out.append(line)
    return "\n".join(out)


def test_custom_variable_v3000_roundtrip_avoids_element_collisions():
    """Y, Ra, Rb, X1, R1a, Z should stay dummy variables and never become Yttrium/Radium/Rubidium."""
    core = "[*:1]c1c([*:2])nc([*:3])c([*:4])c1"
    mol = molecule(core)
    molfile, labels = draft_figure_molfile_with_labels(mol, 0)
    assert labels == {}

    edited = _replace_v3000_rgroup(molfile, 1, "X1")
    edited = _replace_v3000_rgroup(edited, 2, "Y")
    edited = _replace_v3000_rgroup(edited, 3, "Ra")
    edited = _replace_v3000_rgroup(edited, 4, "R1a")

    new_core = validate_draft_structure(core, edited, core=True, x_sites=0, replacement_format="molfile")
    assert core_site_labels(new_core) == {1: "X1", 2: "Y", 3: "Ra", 4: "R1a"}

    # Re-export to molfile for Ketcher should carry X-Custom-Labels map and keep dummy atoms as *.
    mol2 = molecule(new_core)
    molfile2, custom_map = draft_figure_molfile_with_labels(mol2, 0)
    assert custom_map == {
        str(CUSTOM_SITE_AAM_OFFSET + 1): "X1",
        str(CUSTOM_SITE_AAM_OFFSET + 2): "Y",
        str(CUSTOM_SITE_AAM_OFFSET + 3): "Ra",
        str(CUSTOM_SITE_AAM_OFFSET + 4): "R1a",
    }
    assert "Ra" not in molfile2  # Never written as raw element Radium in V3000.

    # SVG (path glyphs) should differ from original R1..R4 drawing, and CDXML should contain all four custom text labels.
    drawing = svg(new_core)
    assert "<svg" in drawing and drawing != svg(core)
    cdxml_text = cdxml(mol2).decode("utf-8")
    for name in ("X1", "Y", "Ra", "R1a"):
        assert f">{name}<" in cdxml_text


def test_custom_variable_duplicate_and_x_site_collision_rejected():
    core = "[*:1]c1[cH:1]c([*:2])ncc1"
    molfile, _ = draft_figure_molfile_with_labels(molecule(core), 1)

    # Colliding with atom variable X1 must be rejected.
    collide_x1 = _replace_v3000_rgroup(molfile, 1, "X1")
    try:
        validate_draft_structure(core, collide_x1, core=True, x_sites=1, replacement_format="molfile")
        assert False, "Expected collision with X1 to fail"
    except ValueError as exc:
        assert "X1" in str(exc)

    # Duplicate custom name across two sites must be rejected.
    dup = _replace_v3000_rgroup(_replace_v3000_rgroup(molfile, 1, "Y1"), 2, "Y1")
    try:
        validate_draft_structure(core, dup, core=True, x_sites=1, replacement_format="molfile")
        assert False, "Expected duplicate Y1 to fail"
    except ValueError as exc:
        assert "Y1" in str(exc)

    # X2, Y1, Rb are completely valid when x_sites=1.
    ok = _replace_v3000_rgroup(_replace_v3000_rgroup(molfile, 1, "X2"), 2, "Rb")
    updated = validate_draft_structure(core, ok, core=True, x_sites=1, replacement_format="molfile")
    assert core_site_labels(updated) == {1: "X2", 2: "Rb"}


def test_renaming_existing_r_site_to_another_r_number_roundtrips_cleanly():
    """Renaming R6 to display as R5 keeps port 6 intact and re-opens cleanly in /molfile."""
    from markush.chemistry import draft_smiles_molecule

    core = "C(#C[*:1])c1c([*:2])c2cnc([*:3][*:6])[cH:1]c2n([*:4])c1=[O:2]"
    atom_choices = {"X1": ["CH", "N"], "X2": ["O", "S"]}
    molfile, _ = draft_figure_molfile_with_labels(molecule(core), 2)
    renamed = _replace_v3000_rgroup(molfile, 6, "R5")
    updated = validate_draft_structure(core, renamed, core=True, x_sites=2, atom_choices=atom_choices, replacement_format="molfile")
    assert core_site_labels(updated)[6] == "R5"

    # Must re-parse cleanly via draft_smiles_molecule (used by /api/structure/molfile) without mismatch error.
    parsed = draft_smiles_molecule(updated, auto_number=True)
    assert parsed is not None
    molfile2, custom_map = draft_figure_molfile_with_labels(parsed, 2)
    assert custom_map == {str(CUSTOM_SITE_AAM_OFFSET + 6): "R5"}
    assert "M  V30" in molfile2

    # Duplicate R5 on two different sites must still be rejected.
    dup_r5 = _replace_v3000_rgroup(renamed, 2, "R5")
    try:
        validate_draft_structure(core, dup_r5, core=True, x_sites=2, atom_choices=atom_choices, replacement_format="molfile")
        assert False, "Expected duplicate R5 to fail"
    except ValueError as exc:
        assert "R5" in str(exc)


def test_custom_variable_end_to_end_draft_and_word_export(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "Custom Vars"}))["id"]
        csv_body = "\n".join([
            "no.,SMILES",
            "1,Cc1ncc(OC)cc1",
            "2,CCc1ncc(OC)cc1",
            "3,Cc1ncc(OCC)cc1",
        ])
        batch = good(client.post(
            f"{project}/imports",
            files={"file": ("custom.csv", csv_body.encode("utf-8"), "text/csv")},
        ))["batch_id"]

        # Step 1: Decompose using manual SMILES with custom variables [Y1] and [R1a].
        dec = good(client.post(
            f"{project}/batches/{batch}/decompose",
            json={"core": "[Y1]c1ncc([R1a])cc1"},
        ))
        groups = wait_job(client, project, dec["job_id"])["groups"]
        assert len(groups) == 1
        assert core_site_labels(groups[0]["core"]) == {1: "Y1", 2: "R1a"}

        saved = good(client.post(
            f"{project}/revisions",
            json={
                "batch_id": batch,
                "stage": 1,
                "title": "自定义变量基础稿",
                "scope": "finite",
                "groups": groups,
            },
        ))
        assert wait_job(client, project, saved["job_id"])["exact"]
        rev = saved["revision_id"]

        # Check molfile endpoint returns X-Custom-Labels header.
        mol_resp = client.get("/api/structure/molfile", params={"smiles": groups[0]["core"]})
        assert mol_resp.status_code == 200
        custom_header = json.loads(mol_resp.headers["X-Custom-Labels"])
        assert set(custom_header.values()) == {"Y1", "R1a"}

        # Rename Y1 -> Z via POST /core using molfile.
        lines = mol_resp.text.splitlines()
        patched = []
        for line in lines:
            if f" {CUSTOM_SITE_AAM_OFFSET + 1}" in line and "M  V30" in line:
                line = re.sub(r"^(M  V30 \d+ )\*", r'\1"Z"', line)
            elif f" {CUSTOM_SITE_AAM_OFFSET + 2}" in line and "M  V30" in line:
                line = re.sub(r"^(M  V30 \d+ )\*", r'\1"R1a"', line)
            patched.append(line)

        edit_data = good(client.post(
            f"{project}/revisions/{rev}/core",
            json={"group": groups[0]["name"], "replacement": "\n".join(patched), "format": "molfile"},
        ))
        assert wait_job(client, project, edit_data["job_id"])["exact"]
        rev2 = edit_data["revision_id"]

        # Inspect draft & Word export.
        detail = good(client.get(f"{project}/revisions/{rev2}"))
        draft = detail["stage1_draft"]
        assert draft["text_audit"]["ok"], draft["text_audit"]
        texts = [b["text"] for b in draft["body"] if b["kind"] == "text"]
        assert any("Z选自" in t for t in texts), texts
        assert any("R1a选自" in t for t in texts), texts

        word = client.get(f"{project}/revisions/{rev2}/word")
        assert word.status_code == 200
        doc = Document(io.BytesIO(word.content))
        word_text = "\n".join(p.text for p in doc.paragraphs)
        assert "Z选自" in word_text
        assert "R1a选自" in word_text


def test_linked_custom_variable_auto_splits_and_rewrites_hzx_style(tmp_path):
    """Choosing one split position for Y1—Z rewrites both variable paragraphs."""
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "Linked Custom"}))["id"]
        csv_body = "\n".join([
            "no.,SMILES",
            "1,Cc1ncc(NC2CCN(S(=O)(=O)c3ccccc3)CC2)cc1",
            "2,Cc1ncc(NC2CCN(S(=O)(=O)c3ccc(F)cc3)CC2)cc1",
            "3,CCc1ncc(NC2CCN(S(=O)(=O)c3ccccc3)CC2)cc1",
        ])
        batch = good(client.post(
            f"{project}/imports",
            files={"file": ("linked.csv", csv_body.encode("utf-8"), "text/csv")},
        ))["batch_id"]
        dec = good(client.post(
            f"{project}/batches/{batch}/decompose",
            json={"core": "[X]c1ncc([Y1])cc1"},
        ))
        groups = wait_job(client, project, dec["job_id"])["groups"]
        saved = good(client.post(
            f"{project}/revisions",
            json={
                "batch_id": batch,
                "stage": 1,
                "title": "基础稿",
                "scope": "finite",
                "groups": groups,
            },
        ))
        assert wait_job(client, project, saved["job_id"])["exact"]
        rev = saved["revision_id"]

        # Attach custom variable Z onto Y1 ([X]c1ncc([Y1][Z])cc1) via SMILES edit.
        edit_data = good(core_edit(client,
            f"{project}/revisions/{rev}/core",
            json={"group": groups[0]["name"], "replacement": "[X]c1ncc([Y1][Z])cc1", "format": "smiles",
                  "position_strategy": "after_unit_1"},
        ))
        assert wait_job(client, project, edit_data["job_id"])["exact"]
        rev2 = edit_data["revision_id"]
        detail = good(client.get(f"{project}/revisions/{rev2}"))
        draft = detail["stage1_draft"]
        assert draft["text_audit"]["ok"], draft["text_audit"]
        texts = [b["text"] for b in draft["body"] if b["kind"] == "text"]
        assert any("X选自" in t for t in texts), texts
        assert any("Y1为" in t or "Y1选自" in t for t in texts), texts
        assert any("Z选自" in t or "Z为" in t for t in texts), texts
        formula = next(b for b in draft["body"] if b["kind"] == "formula")
        assert formula["linked_sites"] == ["Y1", "Z"]
        assert not formula.get("linked_r_pending")


def test_chain_length_variable_decompose_rebuild_and_word_export(tmp_path):
    """Divalent C0-C4 / C1-C6 carbon chain length variables decompose, rebuild, audit, and export Word."""
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "Chain Length"}))["id"]
        csv_body = "\n".join([
            "no.,SMILES",
            "M0,Fc1ccc(-c2ccccn2)cc1",
            "M1,Fc1ccc(Cc2ccccn2)cc1",
            "M2,Fc1ccc(CCc2ccccn2)cc1",
            "M3,Clc1ccc(CCCc2ccccn2)cc1",
        ])
        batch = good(client.post(
            f"{project}/imports",
            files={"file": ("chain.csv", csv_body.encode("utf-8"), "text/csv")},
        ))["batch_id"]

        # 1. Decompose directly using [C0-C4] divalent linker + [R2] substituent.
        dec = good(client.post(
            f"{project}/batches/{batch}/decompose",
            json={"core": "[R2]c1ccc([C0-C4]c2ccccn2)cc1"},
        ))
        result = wait_job(client, project, dec["job_id"])
        assert not result["pending"]
        groups = result["groups"]
        assert len(groups) == 1
        assert "C0-C4" in core_site_labels(groups[0]["core"]).values()

        saved = good(client.post(
            f"{project}/revisions",
            json={
                "batch_id": batch,
                "stage": 1,
                "title": "可变碳链基础稿",
                "scope": "finite",
                "groups": groups,
            },
        ))
        outcome = wait_job(client, project, saved["job_id"])
        assert outcome["exact"] and sorted(outcome["verified_ids"]) == ["M0", "M1", "M2", "M3"]
        rev = saved["revision_id"]

        detail = good(client.get(f"{project}/revisions/{rev}"))
        draft = detail["stage1_draft"]
        assert draft["text_audit"]["ok"], draft["text_audit"]
        texts = [b["text"] for b in draft["body"] if b["kind"] == "text"]
        assert any("C0-C4" in t and "单键" in t for t in texts), texts

        # Molfile round-trip preserves C0-C4 label in X-Custom-Labels.
        mol_resp = client.get("/api/structure/molfile", params={"smiles": groups[0]["core"]})
        assert mol_resp.status_code == 200
        assert "C0-C4" in json.loads(mol_resp.headers["X-Custom-Labels"]).values()

        # Word export works cleanly.
        word = client.get(f"{project}/revisions/{rev}/word")
        assert word.status_code == 200
        doc = Document(io.BytesIO(word.content))
        assert "C0-C4" in "\n".join(p.text for p in doc.paragraphs)

        # 2. Editing C0-C4 -> C1-C6 via POST /core re-decomposes (M1..M3 match, M0 drops out cleanly).
        mol_c1_c6 = re.sub(r"^(M  V30 \d+ )\*(\s+-?\d+\.\d+\s+-?\d+\.\d+\s+-?\d+\.\d+\s+1001)", r'\1"C1-C6"\2',
                           mol_resp.text, flags=re.M)
        # Ensure we actually replaced the C0-C4 line (find its encoded port from X-Custom-Labels).
        c0_port = next(k for k, v in json.loads(mol_resp.headers["X-Custom-Labels"]).items() if v == "C0-C4")
        mol_c1_c6 = re.sub(
            rf"^(M  V30 \d+ )\*(\s+-?\d+(?:\.\d+)?\s+-?\d+(?:\.\d+)?\s+-?\d+(?:\.\d+)?\s+{c0_port}\b)",
            r'\1"C1-C6"\2',
            mol_resp.text,
            flags=re.M,
        )
        edited = good(core_edit(client,
            f"{project}/revisions/{rev}/core",
            json={"group": groups[0]["name"], "replacement": mol_c1_c6, "format": "molfile"},
        ))
        outcome2 = wait_job(client, project, edited["job_id"])
        assert sorted(outcome2["verified_ids"]) == ["M1", "M2", "M3"]
        assert outcome2["missing_ids"] == ["M0"]


def test_short_acyclic_substituents_render_in_chinese_while_rings_stay_figures():
    from markush.export import short_divalent_name, short_substituent_name, stage1_claim_body, stage1_draft

    assert short_substituent_name("F[*:1]") == "氟"
    assert short_substituent_name("FC(F)(F)[*:2]") == "三氟甲基"
    assert short_substituent_name("CC(C)[*:3]") == "异丙基"
    assert short_substituent_name("O=[N+]([O-])[*:1]") == "硝基"
    assert short_substituent_name("N#C[*:4]") == "氰基"
    # Rings must stay drawn figures, never converted to text.
    assert short_substituent_name("c1ccccc1[*:1]") is None
    assert short_substituent_name("C1CC1[*:1]") is None
    # Symmetric short divalent linkers convert cleanly; asymmetric ones stay figures.
    assert short_divalent_name("[*:2]CC[*:3]") == "亚乙基"
    assert short_divalent_name("[*:2]O[*:3]") == "-O-"
    assert short_divalent_name("[*:2]CO[*:3]") is None

    group = {
        "name": "短基团混排",
        "core": "c1ccc([*:1])cc1",
        "combinations": None,
        "assignments": {
            "A": ["[H][*:1]"],
            "B": ["F[*:1]"],
            "C": ["FC(F)(F)[*:1]"],
            "D": ["C1CC1[*:1]"],
            "E": ["c1ccccc1[*:1]"],
        },
    }
    rules = {"groups": [group], "claims": [{"id": "C1"}], "title": "基础稿"}
    content = stage1_claim_body(rules, stage1_draft(rules))
    assert content["text_audit"]["ok"]
    limit, = [b for b in content["body"] if b.get("role") == "limit"]
    assert limit["text"] == "在一些实施方案中，R1选自H、氟、三氟甲基、片段 A1或片段 A2。"
    assert set(limit["text_fragments"]) == {"氟", "三氟甲基"}
    assert len(content["fragments"]) == 2

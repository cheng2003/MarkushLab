"""Custom ring names are labels on mapped dummies, never extra chemical atoms."""
from io import BytesIO
import json
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from docx import Document
from fastapi.testclient import TestClient
import pytest

from markush import chemdraw, chemistry as chem, export, routes
from markush.app import create_app
from markush.contracts import Revision
from markush.work import calculate
from tests.support.custom_variables import _replace_v3000_rgroup
from tests.support.workflow import HEADERS, PASSWORD, good, login, wait_job


FORMULA = "[环A]c1nc([R1])c([环B])cc1"
LABELS = {1: "R1", 2: "环A", 3: "环B"}
CSV = b"id,SMILES\nA,Fc1nc(Cl)c(Br)cc1\nB,Ic1nc(C)c(O)cc1\n"


def test_mixed_label_ports_survive_cxsmiles_and_numbered_renames():
    core = chem.normalize_markush_smiles(FORMULA)
    assert chem.core_site_labels(core) == LABELS
    assert chem.normalize_markush_smiles(core) == core
    molfile, names = chem.draft_figure_molfile_with_labels(chem.molecule(core), 0)
    assert names == {"1002": "环A", "1003": "环B"}
    assert "环" not in molfile and "RGROUPS=(1 1)" in molfile
    for port, label in names.items():
        molfile = re.sub(r"^(M  V30 \d+ )\*(?=.* " + port + r"\b)", rf'\1"{label}"', molfile, flags=re.M)
    assert chem.draft_formula_molfile_to_smiles(molfile) == core
    original, _ = chem.draft_figure_molfile_with_labels(chem.molecule("BrC([*:7])C([*:3])N[*:1]"), 0)
    renamed = _replace_v3000_rgroup(_replace_v3000_rgroup(original, 7, "环Z"), 3, "环B")
    assert chem.core_site_labels(chem.draft_formula_molfile_to_smiles(renamed)) == {7:"环Z", 3:"环B", 1:"R1"}
    with pytest.raises(ValueError, match="重复"):
        chem.draft_formula_molfile_to_smiles(renamed.replace("环Z", "环B"))


@pytest.mark.parametrize("bad", ["环", "环a", "环AA", "环1", "环A为氟", "R环B"])
def test_reject_unsupported_cx_alias_instead_of_renaming_it_to_a_numeric_site(bad):
    with pytest.raises(ValueError):
        chem.normalize_markush_smiles(f"FC[*:9] |$;;{bad}$|")


def test_mixed_names_do_not_reinterpret_elements():
    mol = chem.draft_smiles_molecule("Br[SiH]([环A])C([R3])Cl")
    assert [a.GetSymbol() for a in mol.GetAtoms()] == ["Br", "Si", "*", "C", "*", "Cl"]
    assert chem.core_site_labels(mol) == {1:"环A", 3:"R3"}
    assert chem.core_site_labels(chem.normalize_markush_smiles("[环A]C[*:900001]")) == {1:"环A", 900001:"R900001"}
    with pytest.raises(ValueError, match="真实元素"):
        chem.normalize_markush_smiles("C[*:1] |$环A;$|")
    with pytest.raises(ValueError, match="两个不同"):
        chem.normalize_markush_smiles("[环A]C |$环B;$|")


def test_linked_ring_names_and_ordinary_site_share_one_limitation_without_relabeling_the_terms():
    core = chem.normalize_markush_smiles("[R4]c1ncc([环A][环B])cc1")
    assignments = {"A":["F[*:4]", "R1=O([*:1])[*:3]", "R2=C[*:3]"],
                   "B":["Cl[*:4]", "R1=N([*:1])[*:3]", "R2=CC[*:3]"]}
    group = dict(name="S", core=core, assignments=assignments)
    rules = Revision(batch_id="demo", stage=1, title="环变量", groups=[group], write_combination_limits=True).model_dump()
    rows = chem.import_csv(b"id,SMILES\nA,Fc1ncc(OC)cc1\nB,Clc1ncc(NCC)cc1\n")
    result = calculate(rows, rules, [], lambda _: None)
    assert result["validation"]["status"] == "verified"
    draft = export.stage1_claim_body(rules, export.stage1_draft(rules))
    formula, = [b for b in draft["body"] if b["kind"] == "formula"]
    assert formula["linked_sites"] == ["环A","环B"]
    prose = [b.get("text") for b in draft["body"]]
    assert "1）环A为O，环B为甲基，R4为氟。" in prose
    assert "2）环A为NH，环B为乙基，R4为氯。" in prose
    assert draft["text_audit"]["ok"]
    assert rules["groups"][0]["assignments"] == assignments


@pytest.mark.parametrize("core,substituent", [(FORMULA,False), ("O=C([环A][环B])NCC[R4]",False),
                                               ("[*:1]CC([环B])C1CC1",True)])
def test_svg_draws_named_sites_at_the_actual_mapped_positions(core, substituent):
    core = chem.normalize_markush_smiles(core)
    mol = chem.molecule(core)
    drawing = ET.fromstring(chem.svg(core, monochrome=True, substituent=substituent))
    for atom in mol.GetAtoms():
        if name := chem.custom_variable_label(atom):
            text = drawing.find(f".//{{*}}text[@class='atom-{atom.GetIdx()}']")
            assert text is not None and text.text == name
            assert 0 < float(text.get("x")) < 340 and 0 < float(text.get("y")) < 205
    png = export.render_structure_png(mol, 800, 420, substituent=substituent)[0]
    assert png != export.render_structure_png(chem.molecule(core.replace("环B", "环Z")), 800, 420,
                                              substituent=substituent)[0]
    figures = chemdraw.EditableFigures()
    figures.draw(Document(), mol, 800, 420, 3, substituent=substituent)
    (_, xml, _, _), = figures.files
    labels = set(ET.fromstring(xml).itertext())
    for atom in mol.GetAtoms():
        if name := chem.custom_variable_label(atom):
            assert name in labels


def test_decompose_mixed_names_and_check_text_scope_and_word(tmp_path,monkeypatch):
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "ring aliases"}))["id"]
        batch = good(client.post(project+"/imports", files={"file": ("aliases.csv", CSV, "text/csv")}))["batch_id"]
        job = good(client.post(f"{project}/batches/{batch}/decompose", json={"core": FORMULA}))
        group, = wait_job(client, project, job["job_id"])["groups"]
        assert chem.core_site_labels(group["core"]) == LABELS
        reopened = client.get("/api/structure/molfile", params={"smiles":group["core"]})
        assert json.loads(reopened.headers["X-Custom-Labels"]) == {"1002":"环A","1003":"环B"}
    rules = Revision(batch_id=batch, stage=1, title="环变量", groups=[group], write_combination_limits=True).model_dump()
    result = calculate(chem.import_csv(CSV), rules, [], lambda _: None)
    assert result["validation"]["status"] == "verified"
    assert result["draft_scope"]["complete"] and not result["draft_scope"]["extra_count"]
    monkeypatch.setattr(routes, "word_available", lambda: True)
    data, fmt = routes.checked_draft_docx({}, {"stage":1}, rules, result, [], chemdraw=True, image_fallback=True)
    assert fmt == "chemdraw"
    with ZipFile(BytesIO(data)) as archive:
        streams = [chemdraw.read_cdx_stream(archive.read(n)) for n in archive.namelist()
                   if n.startswith("word/embeddings/")]
        assert any(all(stream.count(name.encode()) >= 2 for name in ("环A", "环B")) for stream in streams)
    doc = Document(BytesIO(data))
    prose = "".join(p.text for p in doc.paragraphs)
    assert "环A为氟" in prose and "R1为氯" in prose and "环B为溴" in prose
    assert "环A为碘" in prose and "R1为甲基" in prose and "环B为羟基" in prose
    assert "R2" not in prose and "R3" not in prose
    images, fmt = routes.checked_draft_docx({}, {"stage":1}, rules, result, [], chemdraw=False)
    assert fmt == "images"
    with ZipFile(BytesIO(images)) as archive:
        assert not any(n.startswith("word/embeddings/") for n in archive.namelist())
    assert len(Document(BytesIO(images)).inline_shapes) == 1

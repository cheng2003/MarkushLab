"""Cross-check the saved ChemDraw payload independently of the byte packer."""
from io import BytesIO
import struct
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from docx import Document
import pytest
from rdkit import Chem

from markush import chemdraw as cd


@pytest.mark.parametrize("core", ["Fc1[n:1]c(Cl)c(Br)cc1", "CN[O:1]C", "N1CC[NH:1]CC1",
                                  "Fc1[n:2]c(Cl)[cH:1]c(Br)c1"])
def test_x_belongs_to_a_bonded_variable_node_not_a_fixed_element(core):
    mol = Chem.MolFromSmiles(core)
    sites = {a.GetIdx(): a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomMapNum()}
    xml = cd.cdxml(mol, x_sites=len(sites))
    page = ET.fromstring(xml).find("page")
    assert not page.findall("t")
    for index, site in sites.items():
        node = page.findall("fragment/n")[index]
        assert node.get("GenericNickname") == node.findtext("t/s") == f"X{site}"
        assert node.get("Element") == "0" and node.get("NumHydrogens") is None
    binary = cd.cdxml_to_cdx(xml)
    cd._verify_drawing(binary, xml)
    if getattr(Chem, "HasChemDrawCDXSupport", lambda: False)():
        params = Chem.CDXMLParserParams()
        params.format = Chem.CDXMLFormat.CDX
        restored, = Chem.MolsFromCDXML(binary, params)
        for index in sites:
            atom = restored.GetAtomWithIdx(index)
            assert atom.GetAtomicNum() == 0
            assert {a.GetIdx() for a in atom.GetNeighbors()} == {
                a.GetIdx() for a in mol.GetAtomWithIdx(index).GetNeighbors()}


@pytest.mark.parametrize("core", ["C[13CH2:1]CC", "N[C@H:1](Cl)F", "C[NH2+:1]C", "C[CH:1]C"])
def test_x_must_not_silently_discard_extra_chemical_properties(core):
    with pytest.raises(ValueError, match="X1"):
        cd.cdxml(Chem.MolFromSmiles(core), x_sites=1)


def test_a_detached_x_is_an_integrity_failure_even_with_image_fallback(monkeypatch):
    from fastapi import HTTPException
    from markush import routes
    from markush.chemistry import import_csv
    from markush.contracts import Revision
    from markush.work import calculate

    group = dict(name="S", core="Fc1[n:1]c(Cl)c(Br)cc1", assignments={"A":["X1=CH"], "B":["X1=N"]},
                 x_sites=1, atom_choices={"X1":["CH", "N"]})
    rules = Revision(batch_id="demo", stage=1, title="X", groups=[group]).model_dump()
    rows = import_csv(b"id,smiles\nA,Fc1cc(Cl)c(Br)cc1\nB,Fc1nc(Cl)c(Br)cc1\n")
    result = calculate(rows, rules, [], lambda _: None)
    assert result["validation"]["status"] == "verified"
    args = ({}, {"stage":1}, rules, result, [])
    monkeypatch.setattr(routes, "word_available", lambda: True)
    original = cd.cdxml

    def wrong_node(*args, **kwargs):
        root = ET.fromstring(original(*args, **kwargs))
        node = root.find(".//n[@GenericNickname='X1']")
        if node is not None:
            label = node.find("t")
            node.remove(label)
            root.find("page").append(label)
            node.set("Element", "7")
            del node.attrib["GenericNickname"]
        return ET.tostring(root)

    data, fmt = routes.checked_draft_docx(*args, chemdraw=True, image_fallback=True)
    assert fmt == "chemdraw"
    cd.verify_word(data, 1)
    monkeypatch.setattr(cd, "cdxml", wrong_node)
    with pytest.raises(HTTPException) as failed:
        routes.checked_draft_docx(*args, chemdraw=True, image_fallback=True)
    assert failed.value.status_code == 409 and "X1" in failed.value.detail
    data, fmt = routes.checked_draft_docx(*args, chemdraw=False)
    assert fmt == "images"
    with ZipFile(BytesIO(data)) as archive:
        assert not any(n.startswith("word/embeddings/") for n in archive.namelist())
    assert "X1为CH或N" in "".join(p.text for p in Document(BytesIO(data)).paragraphs)


def editable():
    figures = cd.EditableFigures()
    doc = Document()
    for smiles in ("Fc1ccc(NC(=O)[*:8])nc1", "N1CCC([*:8])CC1"):
        figures.draw(doc, Chem.MolFromSmiles(smiles), 420, 240, 2)
    template = BytesIO()
    doc.save(template)
    return figures, template.getvalue()


@pytest.mark.parametrize("smiles", ["F[C@H](Cl)[C@H](Br)I |&1:1,3|", "C"*180+"NO",
                                    "[13CH3]C(=O)N[C@@H](F)C[N+](=O)[O-]"])
def test_read_actual_cdx_stream_with_both_mini_and_full_sector_storage(smiles):
    xml = cd.cdxml(Chem.MolFromSmiles(smiles))
    data = cd.cdxml_to_cdx(xml)
    stored = cd.read_cdx_stream(cd.pack_chemdraw_ole(data))
    assert stored == data
    cd._verify_drawing(stored, xml)


@pytest.mark.parametrize("fault", ["different", "wrong_atom", "wrong_bond", "lost_label", "wrong_position"])
def test_valid_signature_does_not_prove_the_embedded_structure_matches_the_depiction(monkeypatch, fault):
    figures, template = editable()
    convert = cd.cdxml_to_cdx
    def altered(data):
        if fault == "different":
            return convert(cd.cdxml(Chem.MolFromSmiles("CCO")))
        source, target = {"wrong_atom":(b'Element="9"',b'Element="17"'),
                          "wrong_bond":(b'Order="2"',b'Order="1"'),
                          "lost_label":(b'R8',b'R7'), "wrong_position":(b'p="',b'p="1')}[fault]
        return convert(data.replace(source, target, 1))
    monkeypatch.setattr(cd, "cdxml_to_cdx", altered)
    with pytest.raises(ValueError):
        figures.embed(template)


@pytest.mark.parametrize("fault", ["missing_stream", "empty_stream", "wrong_root", "missing_preview"])
def test_reopened_document_cannot_use_an_orphaned_cdx_header_or_a_missing_preview(fault):
    figures, template = editable()
    buf = BytesIO()
    with ZipFile(BytesIO(figures.embed(template))) as archive, ZipFile(buf,"w",ZIP_DEFLATED) as out:
        for name in archive.namelist():
            data = archive.read(name)
            if name.endswith("oleObject1.bin"):
                if fault == "missing_stream":
                    data = data.replace("CONTENTS".encode("utf-16le"),"DISCARDS".encode("utf-16le"))
                elif fault == "empty_stream":
                    data = bytearray(data)
                    struct.pack_into("<Q", data, 512+3*128+120, 0)
                elif fault == "wrong_root":
                    data = bytearray(data)
                    data[512+80] ^= 1
            if fault == "missing_preview" and name.endswith("chemdrawPreview1.png"):
                continue
            out.writestr(name, data)
    with pytest.raises(ValueError):
        cd.verify_word(buf.getvalue(), 2)

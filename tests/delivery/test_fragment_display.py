"""Chemical projections are visible-only and identical in both exported Word formats."""

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from docx import Document
from rdkit import Chem

from markush.chemistry import molecule
from markush.exports.cdx_audit import DrawingIntegrityError, read_fragment
from markush.exports.chemdraw import cdxml, cdxml_to_cdx, read_cdx_stream
from tests.support.review_examples import table
from tests.support.workspace_review import save_first
from tests.support import workspace_v2

lab = workspace_v2.lab


def _xml(source):
    return ET.fromstring(cdxml(source, substituent=True, anonymous_cuts=True))


@pytest.mark.parametrize(
    "smiles,hydrogens",
    [
        ("[*:7]=CC#N", 1),
        ("[*:3]=NCC(=O)C[*:1]", 0),
        ("[*:6]=C(F)C/C=C/N[*:4]", 0),
        ("[*:1]=C/C=C/[C@H](F)c1ccccc1", 1),
        ("[*:8]#CC[C@@H](Cl)N[*:3]", 0),
        ("[*:2]=CC=[*:5]", 1),
    ],
)
def test_editable_projects_only_external_bonds_and_freezes_hydrogens(smiles, hydrogens):
    source = molecule(smiles)
    initial = Chem.MolToCXSmiles(source)
    diagram = _xml(source)
    nodes = list(diagram.iter("n"))
    cuts = {node.get("id") for node in nodes if node.get("NodeType") == "ExternalConnectionPoint"}
    assert len(diagram.findall("./page/curve")) == len(cuts) == smiles.count("*")
    for bond in diagram.iter("b"):
        if cuts.intersection((bond.get("B"), bond.get("E"))):
            assert bond.get("Order", "1") == "1"
    assert nodes[1].get("NumHydrogens") == str(hydrogens)
    # The formula and the named editor download can both be re-imported.
    original_order = "3" if "]#" in smiles else "2"
    for download in (cdxml(source), cdxml(source, substituent=True)):
        assert next(ET.fromstring(download).iter("b")).get("Order") == original_order
    restored = read_fragment(cdxml_to_cdx(ET.tostring(diagram)), source)
    assert Chem.MolToSmiles(restored) == Chem.MolToSmiles(source)
    assert Chem.MolToCXSmiles(source) == initial


@pytest.mark.parametrize("fault", ["external", "internal", "missing_h", "extra_h"])
def test_projected_object_cannot_mask_a_corrupt_external_bond_or_hydrogen(fault):
    source = molecule("[*:1]=NC(=O)C[*:2]")
    drawing = _xml(source)
    if fault == "external":
        next(drawing.iter("b")).set("Order", "2")
    elif fault == "internal":
        list(drawing.iter("b"))[2].set("Order", "1")
    elif fault == "missing_h":
        list(drawing.iter("n"))[1].attrib.pop("NumHydrogens", None)
    else:
        list(drawing.iter("n"))[1].set("NumHydrogens", "1")
    with pytest.raises(DrawingIntegrityError):
        read_fragment(cdxml_to_cdx(ET.tostring(drawing)), source)


def _document(client, url, body):
    response = client.post(url + "/word", json=body)
    assert response.status_code == 200, response.text[:300]
    doc = Document(BytesIO(response.content))
    with ZipFile(BytesIO(response.content)) as archive:
        embedded = [
            read_cdx_stream(archive.read(p)) for p in archive.namelist() if p.startswith("word/embeddings/")
        ]
        text = "".join(ET.fromstring(archive.read("word/document.xml")).itertext())
    return doc, embedded, text


@pytest.mark.parametrize("editable", [False, True])
def test_inline_and_tabular_values_and_audit_words_use_the_same_projection(lab, editable):
    client, root, _ = lab
    samples = ["FC=CC(Br)Cl", "FC=C(F)C(Br)Cl", "FC=NC(=O)C(Br)Cl"]
    base = save_first(client, root, table(samples), "FC=[*:9]C(Br)Cl")
    for endpoint in ("variables", "manuscript"):
        url = base + "/workspace/" + endpoint
        view = client.get(url).json()
        options = (
            [{"actual": False}, {"actual": True}]
            if endpoint == "variables"
            else [
                {"sections": ["actual", "audit"]},
                {"sections": ["definition"]},
            ]
        )
        for option in options:
            doc, objects, text = _document(
                client, url, dict(digest=view["digest"], variables=["0/R9"], editable=editable, **option)
            )
            assert "CH" in text and "C(F)" in text and "CH₂" not in text
            assert len(objects) == int(editable)
            assert len(doc.inline_shapes) == int(not editable)
            if option.get("actual") is False:
                assert [row.cells[0].text for row in doc.tables[0].rows[1:3]] == ["CH", "C(F)"]
                assert [row.cells[2].paragraphs[0].text for row in doc.tables[0].rows[1:]] == [
                    "001",
                    "002",
                    "003",
                ]
            if objects:
                params = Chem.CDXMLParserParams()
                params.format = Chem.CDXMLFormat.CDX
                params.sanitize = False
                (obj,) = Chem.MolsFromCDXML(objects[0], params)
                (nitrogen,) = [a for a in obj.GetAtoms() if a.GetAtomicNum() == 7]
                assert nitrogen.GetNoImplicit() and not nitrogen.GetNumExplicitHs()
                assert all(b.GetBondType() == Chem.BondType.SINGLE for b in nitrogen.GetBonds())
                assert sum(b.GetBondType() == Chem.BondType.DOUBLE for b in obj.GetBonds()) == 1


def test_abbreviated_values_get_a_narrower_column_than_drawings(lab):
    client, root, _ = lab
    samples = ["FCNC(Cl)CNC(=O)CBr", "FCN(C)C(Cl)CNCC(=O)CBr"]
    url = save_first(client, root, table(samples), "FC[*:8]C(Cl)C[*:4]CBr") + "/workspace/variables"
    view = client.get(url).json()
    doc, _, text = _document(
        client, url, dict(digest=view["digest"], variables=["0/R8", "0/R4"], editable=False, actual=False)
    )
    small, large = sorted(doc.tables, key=lambda t: t.columns[0].width)
    assert small.columns[0].width < large.columns[0].width
    assert "NH" in text and "N(CH₃)" in text
    assert not small._tbl.xpath(".//w:drawing")
    assert large._tbl.xpath(".//w:drawing")
    assert sum(c.width for c in small.columns) == pytest.approx(sum(c.width for c in large.columns), abs=1000)


@pytest.mark.parametrize("actual", [False, True])
def test_swapped_text_with_correct_source_numbers_is_still_rejected(monkeypatch, actual):
    from markush.substituents.review import word

    entries = [
        dict(
            kind="fragment",
            text=name,
            id=n,
            lines=[n],
            ids=[str(n)],
            sites=["V"],
            pending=[],
            direction="",
            value=s,
            term=f"R7={s}",
            slots=["R7"],
        )
        for n, (name, s) in enumerate([("CH", "[*:7]=C[*:2]"), ("N", "[*:7]=N[*:2]")], 1)
    ]
    selected = [dict(group="G", label="V", key="0/R7", values=entries)]
    save = word.save_checked

    def swap(doc):
        if actual:
            next(p for p in doc.paragraphs if p.text == "CH、N").text = "N、CH"
        else:
            a, b = doc.tables[0].rows[1:]
            a.cells[0].text, b.cells[0].text = b.cells[0].text, a.cells[0].text
        return save(doc)

    monkeypatch.setattr(word, "save_checked", swap)
    with pytest.raises(ValueError, match="取值"):
        word._document(selected, (0, [], {}), word.add_structure_image, [], actual=actual)


def test_mixed_joint_ring_never_duplicates_a_label_or_introduces_a_preference(lab):
    client, root, _ = lab
    base = save_first(client, root, table(["FCNCC1(CC1)C#N"]), "FC[*:9]CC([*:4])([*:5])C#N")
    view = client.get(base + "/workspace/manuscript").json()
    column = next(c for c in view["actual_columns"] if c["label"] == "R9")
    (item,) = column["values"]
    assert item["display"] == "NH"
    assert not any("R9优选为NH" in b["text"] for b in view["blocks"])
    assert item["text"] == "NH"
    assert any(v.get("ring") for c in view["actual_columns"] for v in c["values"])
    assert sum(bool(b.get("ring_reference")) for b in view["blocks"]) == 1
    assert len(view["definition_graphics"]) == 1
    result = client.post(
        base + "/workspace/manuscript/word",
        json=dict(
            digest=view["digest"],
            sections=["definition"],
            variables=[c["key"] for c in view["variables"]],
            editable=True,
        ),
    )
    assert result.status_code == 200
    with ZipFile(BytesIO(result.content)) as doc:
        assert len([p for p in doc.namelist() if p.startswith("word/embeddings/")]) == 1
        text = "".join(ET.fromstring(doc.read("word/document.xml")).itertext())
        assert "共同成环" in text and "NH" in text

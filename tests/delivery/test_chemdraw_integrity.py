import io
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from docx import Document
from lxml import etree as ET
from rdkit import Chem

from markush import chemdraw as cd


@pytest.fixture
def draft():
    doc = Document()
    figures = cd.EditableFigures()
    line = doc.add_paragraph("正文\t")
    cell = doc.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "表格"
    # The first figure drawn is last in the document.
    figures.draw(cell, Chem.MolFromSmiles("CCO"), 300, 150, 2, description="表图")
    for smiles, label in [("CCC", "甲"), ("CCN", "乙")]:
        figures.draw(doc, Chem.MolFromSmiles(smiles), 300, 150, 2, paragraph=line, description=label)
        line.add_run("，" if label == "甲" else "。")
    out = io.BytesIO()
    doc.save(out)
    return figures, out.getvalue()


def test_audit_preserves_document_order_and_converts_once(draft, monkeypatch):
    figures, template = draft
    convert = Mock(wraps=cd.cdxml_to_cdx)
    pack = Mock(wraps=cd.pack_chemdraw_ole)
    monkeypatch.setattr(cd, "cdxml_to_cdx", convert)
    monkeypatch.setattr(cd, "pack_chemdraw_ole", pack)
    result = figures.embed(template)
    cd.verify_word(result, 3)
    assert convert.call_count == pack.call_count == 3
    with ZipFile(io.BytesIO(result)) as doc:
        shapes = ET.fromstring(doc.read("word/document.xml")).iter(f"{{{cd.V_NS}}}shape")
        assert [s.get("alt") for s in shapes] == ["甲", "乙", "表图"]


def swap_objects(data):
    root = ET.fromstring(data)
    first, _, last = root.iter(f"{{{cd.W_NS}}}object")
    first_run, last_run = first.getparent(), last.getparent()
    first_run.append(last)
    last_run.append(first)
    return ET.tostring(root)


def swap_references(data, tag):
    root = ET.fromstring(data)
    first, second, _ = root.iter(tag)
    key = f"{{{cd.R_NS}}}id"
    first.attrib[key], second.attrib[key] = second.get(key), first.get(key)
    return ET.tostring(root)


def flip_byte(data):
    # Keep both the OLE signature and the CDX header intact.
    return data[:-1] + bytes([data[-1] ^ 1])


@pytest.mark.parametrize("part,change,reason", [
    ("document.xml", swap_objects, "位置"),
    ("document.xml", lambda b: swap_references(b, f"{{{cd.V_NS}}}imagedata"), "不匹配"),
    ("document.xml", lambda b: swap_references(b, f"{{{cd.O_NS}}}OLEObject"), "不匹配"),
    ("document.xml", lambda b: b.replace("表格".encode(), "格表".encode()), "正文"),
    ("document.xml", lambda b: b.replace(b"<w:tab/>", b""), "正文"),
    ("document.xml", lambda b: b.replace(b"alt=", b"other="), "描述"),
    ("document.xml", lambda b: b.replace(b"<v:imagedata ", b"<v:imagedata/><v:imagedata ", 1), "数量"),
    ("document.xml", lambda b: b.replace(b"ShapeID=", b"wrong="), "不匹配"),
    ("_rels/document.xml.rels", lambda b: b.replace(b"Preview1.png", b"Preview2.png"), "文件关系"),
    ("_rels/document.xml.rels", lambda b: b.replace(b'/image"', b'/image" TargetMode="External"'), "文件关系"),
    ("_rels/document.xml.rels", lambda b: b.replace(b'/oleObject"', b'/fake/oleObject"'), "文件关系"),
    ("media/chemdrawPreview1.png", flip_byte, "预览图片"),
    ("embeddings/oleObject1.bin", flip_byte, "对象内容"),
])
def test_audit_rejects_tampering_in_saved_package(draft, monkeypatch, part, change, reason):
    figures, template = draft
    write = ZipFile.writestr

    def damage(archive, name, data):
        if name == "word/" + part:
            data = change(data)
        write(archive, name, data)

    monkeypatch.setattr(ZipFile, "writestr", damage)
    with pytest.raises(ValueError, match=reason):
        figures.embed(template)


def test_missing_preview_and_incomplete_template_are_errors(draft):
    figures, template = draft
    blank = io.BytesIO()
    with ZipFile(blank, "w"):
        pass
    with pytest.raises(ValueError, match="无法生成"):
        figures.embed(blank.getvalue())
    figures._previews.clear()
    with pytest.raises(ValueError, match="缺少结构图预览"):
        figures.embed(template)


def test_audit_rejects_packing_a_different_valid_drawing(draft, monkeypatch):
    figures, template = draft
    other = cd.pack_chemdraw_ole(cd.cdxml_to_cdx(cd.cdxml(Chem.MolFromSmiles("CCCC"))))
    monkeypatch.setattr(cd, "pack_chemdraw_ole", lambda data: other)
    with pytest.raises(ValueError, match="未保留对应的结构图数据"):
        figures.embed(template)

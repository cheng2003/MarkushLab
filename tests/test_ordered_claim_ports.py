"""Visible drawings and text must distinguish opposite attachment assignments."""
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from docx.document import Document as WordDocument
from docx.oxml.ns import qn
from lxml import etree

from markush import chemdraw, export
from markush.chemistry import import_csv
from markush.contracts import Revision
from markush.stage1_validation import clean_stage1
from markush.work import calculate


CORE = "[*:1]OCCN([*:2])CCCc1cc([*:4])ccc1S[*:3]"
LEFT = "[*:1]c1cc([*:2])c([*:3])nc1"
RIGHT = "[*:2]c1cc([*:1])c([*:3])nc1"
# Independent target structures. The two attachments have the same visible PNG.
ROWS = {
    "A": ([LEFT, "F[*:4]"], "Fc1ccc2c(c1)CCCN1CCOc3cnc(c1c3)S2"),
    "B": ([RIGHT, "Cl[*:4]"], "Clc1ccc2c(c1)CCCN1CCOc3cc1cnc3S2"),
    "C": ([RIGHT, "F[*:4]"], "Fc1ccc2c(c1)CCCN1CCOc3cc1cnc3S2"),
    "D": ([LEFT, "Cl[*:4]"], "Clc1ccc2c(c1)CCCN1CCOc3cnc(c1c3)S2"),
}
ORDER = "（图中波浪线端自左至右依次连接"


def prepare(core, rows, *, children=()):
    group = dict(name="S", core=core, assignments={k: v[0] for k, v in rows.items()})
    records = import_csv(("id,SMILES\n" + "".join(f"{k},{v[1]}\n" for k, v in rows.items())).encode())
    rules = Revision(batch_id="test", stage=1, title="方向", groups=[group],
                     claims=[dict(id="base"), *children], write_combination_limits=not children).model_dump()
    result = calculate(records, rules, [], lambda _: None)
    content = export.stage1_claim_body(rules, export.stage1_draft(rules), include_scope=True)
    return rules, result, content


def draft(pair):
    return prepare(CORE, {key: ROWS[key] for key in pair})


def word(rules, result):
    return export.draft_docx({"name": "probe"}, {"stage": 1}, rules, result, [])


def visible(data):
    """Keep actual image bytes at their reading positions, never wp:docPr/@descr."""
    doc = Document(BytesIO(data))
    rows = []
    for paragraph in doc.paragraphs:
        items = []
        for node in paragraph._p.xpath(".//w:t | .//a:blip"):
            if node.tag == qn("w:t"):
                items.append(node.text or "")
            else:
                blob = doc.part.related_parts[node.get(qn("r:embed"))].blob
                items.append(sha256(blob).hexdigest())
        rows.append("".join(items))
    return rows


def test_opposite_three_port_pairings_are_distinct_in_visible_word_and_preview():
    exports, previews = [], []
    targets = []
    for pair in ("AB", "CD"):
        rules, result, content = draft(pair)
        assert clean_stage1(result)
        targets.append(set(result["generated_smiles"]))
        exports.append(visible(word(rules, result)))
        previews.append([p["text"] for p in content["body"] if p.get("role") == "choice"])
    assert targets[0].isdisjoint(targets[1])
    assert exports[0] != exports[1]
    for pair, rows, preview in zip(("AB", "CD"), exports, previews, strict=True):
        written = [text for text in rows if text.startswith(("1）", "2）"))]
        for key, sentence, paragraph in zip(pair, preview, written, strict=True):
            direction = "R3、R2、R1" if ROWS[key][0][0] == LEFT else "R3、R1、R2"
            halogen = "氟" if key in "AC" else "氯"
            suffix = f"{ORDER}{direction}），R4为{halogen}。"
            assert sentence.endswith(suffix) and paragraph.endswith(suffix)


def test_inherited_and_sibling_restrictions_keep_their_own_visible_port_order():
    children = [dict(id=pair, parent="base", combinations={"S": [ROWS[k][0] for k in pair]})
                for pair in ("AB", "CD")]
    children.append(dict(id="inherited", parent="AB"))
    rules, result, content = prepare(CORE, ROWS, children=children)
    assert clean_stage1(result)
    assert [c["matched_count"] for c in result["draft_scope"]["claim_checks"]] == [4, 2, 2, 2]
    lines = [p["text"] for p in content["body"] if p.get("role") == "choice"]
    written = [p for p in visible(word(rules, result)) if p.startswith(("1）", "2）"))]
    assert len(lines) == len(written) == 6
    assert all(ORDER in line for line in lines + written)
    assert written[:2] == written[4:] != written[2:4]


@pytest.mark.parametrize("core, parts, product, direction", [
    ("FC[*:8]CO", ["R8=[*:1]OCC[*:2]"], "OCCCOCF", "骨架端点 1、骨架端点 2"),
    ("FC[*:8][*:7]", ["R8=[*:8]OCC[*:1]", "R7=F[*:1]"], "FCCOCF", "R7、骨架"),
])
def test_linked_directions_use_visible_destinations_instead_of_internal_port_numbers(core, parts, product, direction):
    rules, result, content = prepare(core, {"A": (parts, product)})
    assert clean_stage1(result)
    note = f"{ORDER}{direction}）"
    assert sum(note in block.get("text", "") for block in content["body"]) == 2
    assert sum(note in line for line in visible(word(rules, result))) == 2


def test_custom_names_cover_outer_bridge_and_adjacent_link_in_one_written_condition():
    core = "FC[*:8][*:7]CCN[*:6] |$;;Rb;Ra;;;;Z$|"
    parts = ["R8=[*:8]OCC[*:1]", "R7=[*:7]N([*:1])C[*:6]"]
    rules, result, content = prepare(core, {"A": (parts, "FCOCCN1CCNC1")})
    assert clean_stage1(result)
    preview, = [p["text"] for p in content["body"] if p.get("role") == "choice"]
    written, = [p for p in visible(word(rules, result)) if p.startswith("1）")]
    for line in (preview, written):
        assert "连接Z、Ra的基团" in line
        assert f"{ORDER}骨架、Rb、Z），Rb为" in line
        assert line.endswith(f"{ORDER}Ra、骨架）。")


def test_two_port_alternatives_share_one_note_when_their_destinations_match():
    rules, result, content = prepare("[*:8]c1ccncc1OCCN[*:7]", {
        "A": (["[*:7]COCC[*:8]"], "c1cc2c(cn1)OCCNCOCC2"),
        "B": (["[*:8]COCC[*:7]"], "c1cc2c(cn1)OCCNCCOC2"),
    })
    assert clean_stage1(result)
    preview, = [p["text"] for p in content["body"] if p.get("role") == "choice"]
    written, = [p for p in visible(word(rules, result)) if p.startswith("1）")]
    for line in (preview, written):
        assert "选自" in line and "或" in line
        assert line.count(ORDER) == 1 and line.endswith(f"{ORDER}R7、R8）。")


def test_unreadable_linked_port_keeps_other_rows_and_flags_the_draft():
    # A legacy custom label on the fragment hides its cut mark in the depiction.
    _, result, content = prepare("FC[*:8]CO", {
        "A": (["R8=[*:1]OCC[*:2] |$Ra;;;;$|"], "OCCCOCF"),
        "B": (["R8=[*:1]SCC[*:2]"], "OCCCSCF"),
    })
    assert not clean_stage1(result)
    assert "端点" in str(content["text_audit"]["issues"])
    assert any("B" in row for row in content["inputs"])


def test_chemdraw_package_retains_the_same_visible_directions_as_image_only_word():
    rules, result, _ = draft("AB")
    figures = chemdraw.EditableFigures()
    template = export.draft_docx({"name": "probe"}, {"stage": 1}, rules, result, [], draw=figures.draw)
    embedded = figures.embed(template)
    chemdraw.verify_word(embedded, 5)
    expected = [p.text for p in Document(BytesIO(word(rules, result))).paragraphs]
    assert [p.text for p in Document(BytesIO(embedded)).paragraphs] == expected
    assert all(ORDER in line for line in expected[-2:])


@pytest.mark.parametrize("replacement", ["", ORDER + "R3、R1、R2）"])
def test_reader_rejects_missing_or_wrong_direction_despite_correct_internal_labels(monkeypatch, replacement):
    original = export.combination_limit_content

    def altered(*args, **kwargs):
        paragraphs, options = original(*args, **kwargs)
        paragraphs[1]["text"] = paragraphs[1]["text"].replace(ORDER + "R3、R2、R1）", replacement)
        return paragraphs, options

    monkeypatch.setattr(export, "combination_limit_content", altered)
    _, result, content = draft("AB")
    assert not content["text_audit"]["ok"] and not clean_stage1(result)
    assert not result["draft_scope"]["complete"]


@pytest.mark.parametrize("mode", ["remove", "hide"])
def test_word_rejects_a_lost_direction_even_when_alt_text_and_picture_are_intact(monkeypatch, mode):
    rules, result, _ = draft("AB")
    save = WordDocument.save

    def altered(doc, dest):
        raw = BytesIO()
        save(doc, raw)
        with ZipFile(raw) as src, ZipFile(dest, "w") as out:
            for name in src.namelist():
                data = src.read(name)
                if name == "word/document.xml":
                    root = etree.fromstring(data)
                    for p in root.iter(qn("w:p")):
                        if "".join(t.text or "" for t in p.iter(qn("w:t"))).startswith("1）"):
                            for t in p.iter(qn("w:t")):
                                if "依次连接" in (t.text or ""):
                                    if mode == "remove":
                                        t.text = t.text.replace("依次连接", "")
                                    else:
                                        run = t.getparent()
                                        props = run.find(qn("w:rPr"))
                                        if props is None:
                                            props = etree.Element(qn("w:rPr"))
                                            run.insert(0, props)
                                        etree.SubElement(props, qn("w:vanish"))
                    data = etree.tostring(root)
                out.writestr(name, data)

    monkeypatch.setattr(WordDocument, "save", altered)
    with pytest.raises(export.DraftRenderingError, match="Word 正文"):
        word(rules, result)

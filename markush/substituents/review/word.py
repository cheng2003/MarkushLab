"""Export the selected variables with the reviewed fragment and source evidence."""
from io import BytesIO
from zipfile import ZipFile

from defusedxml import ElementTree
from docx import Document
from rdkit import Chem

from markush.chemistry import molecule
from markush.exports.chemdraw import EditableFigures, word_available
from markush.exports.figures import FragmentNeedsRow, add_structure_image, fit_header, label_inches
from markush.exports.styles import add_word_text, word_variable_pattern
from markush.exports.fragment_layout import append_fragments, figure_value
from markush.exports.manuscript_audit import save_checked
from . import fragments as workspace_fragments
from .joint_values import display_review
from .proof import verify_columns
from .status import is_confirmed, pending_count
from .terms import value_text


class ReviewConflict(Exception):
    """The selected revision or the requested output mode is unavailable."""


class InvalidVariables(Exception):
    """A selection is empty, duplicated or absent from this review."""


def _verify_numbers(data, sources, actual, prose):
    # Read the serialized cells against the input, not the already filled
    # table. A merged wide row prints its count and numbers in one paragraph.
    doc = Document(BytesIO(data))
    if actual:
        expected = [f"第 {i} 项 · {len(ids)} 次 · 编号 " + "、".join(ids)
                    for rows in sources for i, (_, ids, _) in enumerate(rows, 1)]
        paragraphs = doc.paragraphs
        written = [p.text for p in paragraphs if p.text.startswith("第 ") and " 次 · 编号 " in p.text]
        if written != expected:
            raise ValueError("Word 具体取代基编号与原始来源不一致。")
        for number, text in prose.items():
            # Editable objects are still marker runs at this stage. The embedding
            # audit independently checks each drawing in its original position.
            if number >= len(paragraphs) or text != "".join(
                run.text for run in paragraphs[number].runs if not run.text.startswith(EditableFigures.marker_prefix)
            ):
                raise ValueError("Word 具体取代基的取值文字或顺序与原始来源不一致。")
        return
    for table, rows in zip(doc.tables[:len(sources)], sources, strict=True):
        for row, (count, ids, short) in zip(table.rows[1:], rows, strict=True):
            cells = row.cells
            if short and cells[0].paragraphs[0].text != short:
                raise ValueError("Word 来源表的取值文字与原始来源不一致。")
            numbers = "、".join(ids)
            if cells[0]._tc is cells[2]._tc:
                ok = f"出现 {count} 次 · 原始编号 {numbers}" in [p.text for p in cells[0].paragraphs]
            else:
                ok = cells[1].text == str(count) and cells[2].paragraphs[0].text == numbers
            if not ok:
                raise ValueError("Word 来源表的次数或编号与原始取值不一致。")


def _figure_sources(selected, fragments):
    # Freeze the reviewed rows before the layout selects a drawing. This must
    # not consult figure_value, which is the selection path under test.
    expected = []

    def record(tag, value):
        mol = molecule(value)
        if mol is None:
            raise ValueError("取代基来源结构无法解析。")
        expected.append((tag, Chem.MolToCXSmiles(mol)))

    for column in selected:
        for item in column["values"]:
            if item["kind"] in ("absent", "atom", "unresolved"):
                continue
            if item["kind"] == "fragment" and not item.get("ring"):
                short = value_text(item)
                if short != item["text"]:
                    raise ValueError("取代基简写与原始结构不一致。")
                if short:
                    continue
            value = item.get("ring", {}).get("figure", item["value"])
            record(f"{column['key']}#{item['id']}", value)
    for item in fragments[0]:
        stem = f"fragment/{item['keys'][0]}/{item['id']}"
        record(stem + "/whole", item["structure"])
        for plan in item["plans"]:
            for part in plan["segments"]:
                record(f"{stem}/{plan['id']}/{part['site']}", part["value"])
    return expected


def _row_notes(rows, selected, lines):
    pending, directions = [], {}
    joint = [column["key"] for column in selected if column.get("joint")]
    for row in rows:
        if row["line"] not in lines:
            continue
        if not is_confirmed(row):
            reasons = list(row["reasons"])
            if row.get("stereo_only"):
                reasons.append("原始构型未指定")
            pending.append((row["id"], "；".join(reasons) or "请在核对表查看此编号的归属和来源"))
        for key in joint:
            for cell in row["cells"].get(key, ()):
                if cell.get("equivalence_reason") == "adjacent_ring":
                    labels = cell["attachment_labels"]
                    pairs = ["、".join(f"{name} → 原子 {view['attachment_by_slot'][s]+1}"
                                      for s, name in labels.items()) for view in cell["mapping_examples"]]
                    note = "同一环有两种等价定位，" + " 或 ".join(pairs)
                    directions.setdefault((key, cell["id"]), []).append((row["id"], note, False))
                    continue
                if not cell.get("orientation"):
                    continue
                ring = cell["orientation"]["ring"]
                if ring.get("kind") != "adjacent":
                    if note := cell.get("port_note"):
                        directions.setdefault((key, cell["id"]), []).append((row["id"], note, False))
                    continue
                labels = {end["slot"]: end["label"] for end in ring["outside"]}
                ends = "、".join(
                    f"{labels.get(slot, slot)} → 原子 {cell['attachment_by_slot'][slot] + 1}"
                    for slot in ring["slots"]
                )
                directions.setdefault((key, cell["id"]), []).append((row["id"], ends, True))
    return pending_count(rows), pending, directions


def _document(selected, notes, renderer, figures, *, actual=False, centers=(), skipped=(), fragments=((), ())):
    total, pending, directions = notes
    position = 0

    def draw(doc, mol, *args, **kwargs):
        nonlocal position
        if (position >= len(figures) or mol is None
                or figures[position] != (kwargs.get("description"), Chem.MolToCXSmiles(mol))):
            raise ValueError("取代基图与原始取值或顺序不一致。")
        renderer(doc, mol, *args, **kwargs)
        # A wide-row retry must still consume the same source.
        position += 1

    prose = {}
    sources = [[(len(item["lines"]), tuple(item["ids"]), item["text"] if item["kind"] == "fragment" else None)
                for item in column["values"]]
               for column in selected if column["values"]]
    doc = Document()
    doc.sections[0].header.paragraphs[0].add_run("待核对稿 · 变量取值")
    doc.add_heading("具体取代基" if actual else "取代基来源表", 0)
    doc.add_paragraph(f"共选 {len(selected)} 个变量。整批待核对 {total} 条。仅列所选变量已分配的实际取值及对应待核编号。")
    for identifier, reason in pending:
        doc.add_paragraph(f"待核对编号 {identifier} · {reason}")
    if skipped:
        doc.add_paragraph(f"已跳过构型提醒 {len(skipped)} 条（原始构型未指定）" + "，编号 " + "、".join(skipped))
    pattern = word_variable_pattern({column["label"] for column in selected})
    expected, count = [], 0
    for column in selected:
        heading = doc.add_heading(level=1)
        if column.get("formula_label"):
            heading.add_run(column["formula_label"] + "  ·  ")
        add_word_text(heading, column["label"], pattern)
        heading.add_run(f"  ·  {column['group']}  ·  {len(column['values'])} 种")
        if not column["values"]:
            doc.add_paragraph("无已分配取值。")
            continue
        if any((column["key"], item["id"]) in directions for item in column["values"]):
            doc.add_paragraph("以下原子序号按导入结构从 1 开始。")
        for i, item in enumerate(column["values"], 1):
            for identifier, ends, reversed_pair in directions.get((column["key"], item["id"]), ()):
                if reversed_pair:
                    doc.add_paragraph(f"第 {i} 项 · 编号 {identifier} 相对代表图反向，实际连接 {ends}。")
                else:
                    doc.add_paragraph(f"编号 {identifier} · 第 {i} 项，{ends}。")
        if actual:
            if any(v["kind"] == "fragment" and v["text"] for v in column["values"]):
                prose[len(doc.paragraphs)] = "、".join(
                    (v["text"] or "") + ("" if column.get("joint") else v["direction"]) for v in column["values"]
                )
            paragraph = doc.add_paragraph()
            for i, item in enumerate(column["values"]):
                if i:
                    paragraph.add_run("、")
                if item["text"]:
                    paragraph.add_run(item["text"])
                if not (structure := figure_value(item)):
                    continue
                description = f"{column['key']}#{item['id']}"
                draw(doc, molecule(structure), 680, 360, 1.45,
                     monochrome=True, substituent=True, paragraph=paragraph, description=description)
                if item["direction"] and not column.get("joint"):
                    paragraph.add_run(item["direction"])
                count += 1
                expected.append(description)
            for i, item in enumerate(column["values"], 1):
                doc.add_paragraph(f"第 {i} 项 · {len(item['ids'])} 次 · 编号 " + "、".join(item["ids"]))
            if column.get("joint"):
                notes = dict.fromkeys(item["direction"] for item in column["values"])
                if len(notes) == 1:
                    doc.add_paragraph(next(iter(notes)))
                else:
                    for i, item in enumerate(column["values"], 1):
                        doc.add_paragraph(f"第 {i} 项 · " + item["direction"])
                for item in column["values"]:
                    if item["ring"].get("stereo"):
                        doc.add_paragraph("、".join(item["ids"]) + " · 共享中心 (" + item["ring"]["stereo"] + ")")
                    elif item["ring"].get("configurations"):
                        doc.add_paragraph("、".join(item["ids"]) + " · " + "、".join(item["ring"]["configurations"]))
            continue
        table = doc.add_table(rows=1, cols=3)
        table.style = "Table Grid"
        # Size the complete column, so a single large drawing in a column of
        # abbreviations still gets room. Wider figures retain the merged-row fallback.
        entries = [(item, figure_value(item)) for item in column["values"]]
        value_width = max(label_inches("完整取值"), *(label_inches(item["text"] or "") for item, _ in entries))
        if any(structure for _, structure in entries):
            value_width = max(value_width, 3.6)
        value_width = min(3.9, value_width)
        count_width = max(label_inches("出现次数"), label_inches(str(max(len(v["lines"]) for v, _ in entries))))
        fit_header(table, (value_width, count_width, 6 - value_width - count_width))
        for cell, title in zip(table.rows[0].cells, ["完整取值", "出现次数", "原始编号"]):
            cell.text = title
        for item, structure in entries:
            cells = table.add_row().cells
            wide = False
            if item["text"]:
                cells[0].text = item["text"]
            if structure:
                mol = molecule(structure)
                if not mol:
                    raise ValueError("存在无法绘制的片段，请核对后再导出。")
                description = f"{column['key']}#{item['id']}"
                def fragment(cell):
                    draw(doc, mol, 740, 360, 1.8, monochrome=True, substituent=True,
                         paragraph=cell.paragraphs[0], description=description)
                try:
                    fragment(cells[0])
                except FragmentNeedsRow:
                    wide = True
                    fragment(cells[0].merge(cells[2]))
                count += 1
                expected.append(description)
            if item["direction"]:
                cells[0].add_paragraph(item["direction"])
            if structure and len(item["sites"]) > 1 and not column.get("joint"):
                cells[0].add_paragraph("联合连接，作为完整片段保留")
            if wide:
                cells[0].add_paragraph(f"出现 {len(item['lines'])} 次 · 原始编号 " + "、".join(item["ids"]))
            else:
                cells[1].text = str(len(item["lines"]))
                cells[2].text = "、".join(item["ids"])
            if item["pending"]:
                cells[2].add_paragraph("待核对 " + "、".join(item["pending"]))
    for _, tags in append_fragments(doc, draw, fragments):
        expected.extend(tags)
        count += len(tags)
    if centers:
        doc.add_heading("原始手性（按导入结构的原子序号）", level=1)
        for identifier, detail in centers:
            doc.add_paragraph(identifier + " · " + detail)
    if position != len(figures) or expected != [tag for tag, _ in figures]:
        raise ValueError("取代基图与原始取值数量或顺序不一致。")
    data = save_checked(doc)
    _verify_numbers(data, sources, actual, prose)
    return data, expected, count


def variable_word(snapshot, body):
    verify_columns(snapshot["variables"])
    snapshot = display_review(snapshot)
    if body.digest != snapshot["digest"]:
        raise ReviewConflict("取代基清单已更新，请重新预览。")
    selected = [c for c in snapshot["variables"] if c["key"] in body.variables]
    if not selected or len(selected) != len(body.variables):
        raise InvalidVariables("请选择当前稿中互不重复的变量。")
    # Follow the same non-fixed formula numbering as the review matrix.
    formulas = (g for g in snapshot.get("diagrams", []) if not g["fixed"])
    labels = {g["name"]: f"式（I-{i}）" for i, g in enumerate(formulas, 1)}
    selected = [dict(c, formula_label=labels.get(c["group"])) for c in selected]
    skipped = [r["id"] for r in snapshot["rows"] if r["status"] == "skipped"]
    fragments = workspace_fragments.selection(snapshot, selected)
    sources = _figure_sources(selected, fragments)
    figures = len(sources)
    lines = {line for c in selected for v in c["values"] for line in v["lines"]}
    notes = _row_notes(snapshot["rows"], selected, lines)
    centers = [(r["id"], r["input_centers"]) for r in snapshot["rows"]
               if r["line"] in lines and r.get("input_centers")]
    if body.editable and figures:
        if not word_available():
            raise ReviewConflict("本机不具备可编辑对象导出条件，可改选图片版 Word。")
        objects = EditableFigures()
        data, _, count = _document(selected, notes, objects.draw, sources, actual=body.actual, centers=centers, skipped=skipped, fragments=fragments)
        if len(objects.files) != count or count != figures:
            raise ValueError("结构对象数目不一致，已停止导出。")
        return objects.checked_embed(data), "chemdraw"
    data, expected, count = _document(selected, notes, add_structure_image, sources, actual=body.actual, centers=centers, skipped=skipped, fragments=fragments)
    with ZipFile(BytesIO(data)) as archive:
        tree = ElementTree.fromstring(archive.read("word/document.xml"))
        descriptions = [node.get("descr") for node in tree.iter() if node.tag.endswith("}docPr")]
        if descriptions != expected or count != figures:
            raise ValueError("Word 图与取值清单不一致，已停止导出。")
    return data, "images"

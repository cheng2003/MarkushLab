"""Render the exact selected revision. Check text anchors and ordered chemical objects in the package."""
from io import BytesIO
from zipfile import ZipFile

from defusedxml import ElementTree
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from fastapi import HTTPException

from markush.chemistry import molecule
from .chemdraw import EditableFigures
from markush.claims.definitions import claim_display_parts
from .figures import add_claim_definition, add_structure_image, fit_header, label_inches
from .styles import add_word_text, configure_draft_styles, draft_word_variables
from markush.claims.upper_layering import option_values
from .manuscript_audit import save_checked
from markush.substituents.review.proof import verify_columns
from markush.substituents.review.joint_values import display_columns
from markush.substituents.review.fragments import selection
from markush.substituents.notation import short_skeletal_name
from .fragment_layout import append_definitions, append_fragments, definition_graphics, figure_value


def verify_package(data, expected, paragraphs):
    with ZipFile(BytesIO(data)) as archive:
        tree = ElementTree.fromstring(archive.read("word/document.xml"))
        def description(node):
            return node.get("alt") if node.tag.endswith("}shape") else node.get("descr")

        objects = [description(n) for n in tree.iter() if n.tag.endswith(("}docPr", "}shape"))]
        if objects != expected:
            raise ValueError("Word 中的结构图、归属或顺序与所选清单不一致，已停止导出。")
        actual = ["".join((node.text or "") if node.tag.endswith("}t") else (description(node) or "")
                          for node in p.iter() if node.tag.endswith(("}t", "}docPr", "}shape")))
                  for p in tree.iter() if p.tag.endswith("}p")]
        for position, text in paragraphs:
            if position >= len(actual) or text != actual[position]:
                raise ValueError("Word 段落中的文字、变量或结构引用未通过核对。")


def render(view, sections, columns, blocks, *, editable=False):
    if editable and not view["word_available"]:
        raise HTTPException(409, "未检测到本机的 ChemDraw 对象导出组件，请选择图片版 Word。")
    verify_columns(view["variables"] if "definition" in sections else columns)
    fragments = selection(view, columns, definition="definition" in sections) if sections & {"definition", "actual", "audit"} else ([], [])
    engine = view["engine"]
    figures = {f["label"]: f for f in engine["fragments"]}
    pattern = draft_word_variables(engine, figures.values(), engine["body"])
    by_key = {c["key"]: c for c in columns}
    # A user may select only one of the two source variables. Validate
    # its partner too, then include the closure once in the selection.
    if any(v.get("ring") for c in columns for v in c["values"]):
        verify_columns(view["variables"])
        shown = [c for c in display_columns(view["variables"]) if c["key"] in by_key or
                 any(c["key"].split("/")[0]+"/"+slot in by_key for slot in c.get("slots", ()))]
    else:
        shown = columns
    texts = {b["source"]: b for b in blocks if b["section"] == "definition"}
    doc = Document()
    doc.core_properties.title = "化合物通式及实施方案（待核对稿）"
    configure_draft_styles(doc)
    doc.sections[0].header.paragraphs[0].add_run(
        f"待核对稿　结构版 {view['revision'][:8]}　文字版 {view['serial']}")
    objects = EditableFigures() if editable else None
    draw = objects.draw if objects else add_structure_image
    expected, paragraphs = [], []

    def text_line(text):
        p = doc.add_paragraph()
        add_word_text(p, text, pattern)
        paragraphs.append((len(doc.paragraphs)-1, text))
        return p

    def picture(smiles, tag, *, p=None, sites=0, fragment=True):
        mol = molecule(smiles)
        if not mol:
            raise ValueError("结构无法解析，未生成 Word。")
        inline = p is not None
        draw(doc, mol, 680, 360, 1.45 if inline else 3.6, x_sites=sites,
             paragraph=p, description=tag, monochrome=True, substituent=fragment)
        expected.append(tag)

    def paragraph(number):
        raw = engine["body"][number]
        block = texts[number]
        value = block["text"] if block["manual"] else block.get("ring_reference", block["text"])
        parts = claim_display_parts(value, figures)
        rendered = {**raw, "text": value}
        if parts:
            rendered["display_parts"] = parts
        else:
            rendered.pop("display_parts", None)
        expected.extend(entry["label"] for part in parts for entry in part.get("structures", []))
        add_claim_definition(doc, rendered, figures, draw, pattern)
        paragraphs.append((len(doc.paragraphs)-1, value))

    def variable_heading(column):
        formula = engine["structures"][column["group"]]["label"]
        add_word_text(doc.add_heading(level=2), formula+" · "+column["label"], pattern)

    def layered(block, column):
        candidate = column["nested"][block["nested"]]
        tag = "分层 "+block["key"]
        picture(candidate["figure"], tag)
        for n, name in enumerate(candidate["variables"]):
            p = doc.add_paragraph()
            lead = name+"选自"
            add_word_text(p, lead, pattern)
            values = list(dict.fromkeys(option_values(opt)[n] for opt in candidate["options"]))
            for j, value in enumerate(values):
                if j:
                    separator = "或" if j == len(values)-1 else "、"
                    p.add_run(separator)
                    lead += separator
                if short := short_skeletal_name(value):
                    p.add_run(short)
                    lead += short
                elif value:
                    descriptor = f"{tag}/{n}/{j}"
                    picture(value, descriptor, p=p)
                    lead += descriptor
                else:
                    p.add_run("H")
                    lead += "H"
            p.add_run("。")
            paragraphs.append((len(doc.paragraphs)-1, lead+"。"))

    def actual(column, *, index=False):
        p = doc.add_paragraph()
        text = column["label"]+("  " if index else "选自")
        if not column["values"]:
            raise ValueError("所选变量尚无完整实际取值，请先核对，或仅导出核对表。")
        add_word_text(p, text, pattern)
        directions = {v["direction"] for v in column["values"]}
        common = next(iter(directions)) if len(directions) == 1 else None
        for i, value in enumerate(column["values"]):
            if index:
                number = f"（{i+1}）"
                p.add_run(number)
                text += number
            elif i:
                sep = "、"
                p.add_run(sep)
                text += sep
            if value["display"]:
                add_word_text(p, value["display"], pattern)
                text += value["display"]
            structure = figure_value(value)
            if structure and not (index and "actual" in sections):
                tag = ("附表 " if index else "") + f"{column['key']}#{value['id']}"
                picture(structure, tag, p=p)
                text += tag
            elif index and "actual" in sections and not value["display"]:
                ref = f"见上文第 {i+1} 项"
                p.add_run(ref)
                text += ref
            if value["direction"] and (not common or i == len(column["values"])-1):
                note = value["direction"]
                if not note.startswith("（"):
                    note = "（"+note+"）"
                add_word_text(p, note, pattern)
                text += note
        p.add_run("。")
        paragraphs.append((len(doc.paragraphs)-1, text+"。"))

    if "figures" in sections or "definition" in sections:
        doc.add_heading("通式及定义" if texts else "通式与结构", level=1)
        seen = set()
        for index, item in enumerate(engine["body"]):
            if index in texts:
                paragraph(index)
            if "figures" not in sections or item["kind"] not in ("formula", "fixed"):
                continue
            for figure in item.get("figures", [item]):
                label = engine["structures"][figure["group"]]["label"]
                if label not in seen:
                    picture(figure["smiles"], label, sites=figure.get("x_sites", 0), fragment=False)
                    text_line(label).alignment = WD_ALIGN_PARAGRAPH.CENTER
                    seen.add(label)
        if "figures" in sections and not seen:
            raise ValueError("当前稿没有可导出的结构图。")

    maximum = [b for b in blocks if b["section"] == "maximum"]
    if maximum:
        doc.add_heading("拟议上位范围", level=1)
        for block in maximum:
            variable_heading(by_key[block["columns"][0]])
            text_line(block["text"])

    if sections & {"preferred", "layers", "actual"}:
        doc.add_heading("优选实施方案" if sections & {"preferred", "layers"} else "具体取代基", level=1)
        visible = {c["key"]: c for c in shown}
        for column in columns + [c for c in shown if c.get("joint")]:
            subset = [b for b in blocks if b["section"] in {"preferred", "layers"} and column["key"] == b["columns"][0]]
            if not subset and ("actual" not in sections or column["key"] not in visible):
                continue
            variable_heading(column)
            for kind in ("layers", "preferred"):
                for block in subset:
                    if block["section"] != kind:
                        continue
                    text_line(block["text"])
                    if kind == "layers":
                        layered(block, column)
            if "actual" in sections and column["key"] in visible:
                actual(visible[column["key"]])
    start = len(doc.paragraphs)
    supplement = []
    if "definition" in sections:
        links, graphics = definition_graphics(engine, view["variables"], fragments[0])
        if (graphics != view["definition_graphics"]
                or any(b.get("ring_reference") != links.get(i) for i, b in texts.items())):
            raise ValueError("正文结构或成环引用与核对结果不一致，请重新读取。")
        included = {c["key"] for c in shown} if sections & {"actual", "audit"} else set()
        supplement = append_definitions(doc, draw, [g for g in graphics if g["key"] not in included])
    supplement.extend(append_fragments(doc, draw, fragments))
    for offset, (text, tags) in enumerate(supplement):
        expected.extend(tags)
        paragraphs.append((start+offset, text.replace("\ufffc", tags[0]) if tags else text))
    if "audit" in sections:
        if sections != {"audit"}:
            doc.add_page_break()
        doc.add_heading("附表 · 核对结果及结构来源", level=1)
        check = view["check"]
        extra = check["extra"] if check["extra"] is not None else check["examples"]
        note = "" if check["complete"] else "组合范围尚未核完。"
        if check.get("skipped"):
            note += f"已跳过构型提醒 {check['skipped']} 条，原始构型未指定。"
        if extra:
            minimum = "" if check["complete"] and check["extra"] is not None else "至少"
            note += f"基础稿还覆盖清单外结构{minimum} {extra} 个。"
        doc.add_paragraph(f"共 {len(view['rows'])} 条输入，基础稿还原 {check['restored']} 条，"
                          f"基础稿正文覆盖 {check['covered']} 条，输入待核对 {check['pending']} 条。"
                          + note + "取值核验不包含人工文字和拟议扩展的语义审查。")
        final = check["final"]
        chosen = {block["key"] for block in blocks}
        modified = [change for change in final["changes"] if change["key"] in chosen]
        if modified:
            lines = {line for change in modified for line in change["lines"]}
            doc.add_paragraph(f"本次选中 {len(modified)} 处实质改动，涉及 {len(lines)} 条输入，需复核文字和实际取值。")
        doc.add_paragraph(f"整稿正文与基础核验依据一致 {final['confirmed']} 条，仍待复核 {final['pending']} 条。"
                          "该计数针对整稿。上位、分层和优选段落的实质修改需另行复核，单选内容不代表整稿覆盖。")
        # References use review order, which can differ from claim order. Make
        # this appendix self-contained even when no claim sections are selected.
        if any(c["values"] for c in shown):
            doc.add_heading("实际取值索引", level=2)
            for column in shown:
                if column["values"]:
                    variable_heading(column)
                    actual(column, index=True)
        if any(row.get("input_centers") for row in view["rows"]):
            doc.add_paragraph("原始手性按各编号的具体结构标注。原子序号从 1 开始，按导入结构解析后的顺序排列。")
        audit_labels = {"verified": "还原一致", "skipped": "已跳过构型提醒", "review": "待核对", "invalid": "输入异常",
                        "ambiguous": "多种归属待确认", "unconfirmed": "切口待确认",
                        "excluded": "已排除或撤回", "incomplete": "未核完", "unassigned": "未匹配", "unverified": "还原待核对"}
        table = doc.add_table(rows=1, cols=4)
        table.style = "Table Grid"
        number = max(label_inches("原始行"), max((label_inches(str(r["line"])) for r in view["rows"]), default=0))
        identifier = max(label_inches("编号"), max((label_inches(r["id"]) for r in view["rows"]), default=0))
        number, identifier = min(number, 1.0), min(identifier, 1.7)
        remaining = 6 - number - identifier
        fit_header(table, (number, identifier, 0.51 * remaining, 0.49 * remaining))
        for cell, title in zip(table.rows[0].cells, ["原始行", "编号", "核对结果", "变量与实际取值序号"]):
            cell.text = title
        for row in view["rows"]:
            refs = [engine["structures"][c["group"]]["label"]+" "+c["label"]+f"（{n+1}）"
                    for c in shown for n, value in enumerate(c["values"]) if row["line"] in value["lines"]]
            refs.extend(f"{f['reference']}（切法 {n}）" for f in fragments[0]
                        for n, plan in enumerate(f["plans"], 1)
                        if any(s["line"] == row["line"] for s in plan["sources"]))
            status = {"undo": "已撤回", "excluded": "已排除"}.get(
                row.get("disposition"), audit_labels.get(row["status"], "待核对"))
            note = "，".join([status, row["wording"], *filter(None, row["reasons"])])
            if row.get("input_centers"):
                note += "。原始手性 " + row["input_centers"]
            for cell, value in zip(table.add_row().cells, [str(row["line"]), row["id"], note, "、".join(refs)]):
                cell.text = value or "—"
    data = save_checked(doc)
    if objects and expected:
        data = objects.checked_embed(data)
        verify_package(data, expected, paragraphs)
        return data, "chemdraw"
    verify_package(data, expected, paragraphs)
    return data, "images"

"""One projection of the saved assignment audit for the matrix, gallery and Word."""
from base64 import b64encode
from collections import defaultdict
from copy import deepcopy
import re
from io import BytesIO
from zipfile import ZipFile

from defusedxml import ElementTree
from docx import Document
from fastapi import Depends, File, HTTPException, UploadFile
from pydantic import Field
from rdkit.Chem.Draw import rdMolDraw2D

from .chemistry import (CUSTOM_VAR_LABEL, CHAIN_LENGTH_LABEL, atom_variable_count,
                        core_site_labels, draw_variable_labels, fragment_endpoint_order, linked_r_layout,
                        ring_labels, _svg_ring_labels,
                        molecule, validated_formula_smiles)
from .chemdraw import EditableFigures, word_available
from .contracts import Strict
from .export import (_direction_note, _linked_figure_order, add_structure_image,
                     add_word_text, word_variable_pattern)
from .stage1_commit import completed_coverage, fingerprint
from .stage1_decisions import decisions_for
from .stage1_changes import edit_alignment, summarize_change
from .work import calculate
from .stage1_mutations import term_key
from .storage import audit, decode, encode
from .workspace_formula import inspect_formula


class Rename(Strict):
    group: str = Field(min_length=1, max_length=100)
    slot: str = Field(pattern=r"^R[1-9]\d{0,8}$")
    label: str = Field(min_length=1, max_length=12)


class Selection(Strict):
    digest: str = Field(min_length=1, max_length=100)
    variables: list[str] = Field(min_length=1, max_length=1000)
    editable: bool = False


SPECIAL = {"absent": "条件性不存在", "hydrogen": "氢", "single_bond": "单键直连",
           "double_bond": "双键直连", "triple_bond": "三键直连", "repeat_zero": "重复次数为 0",
           "unresolved": "未识别"}


def _directions(term, labels, layout):
    if term["kind"] != "fragment":
        return [], ""
    prefix = term["term"].partition("=")[0]
    try:
        order = fragment_endpoint_order(term["value"])
        if prefix in layout:
            extra = [int(slot[1:]) for slot in term["slots"] if slot != prefix]
            names = _linked_figure_order(term["value"], layout[prefix], extra, labels)
            return order, _direction_note(names)
        if len(order) > 1:
            return order, _direction_note([labels[n] for n in order])
        return order, ""
    except (KeyError, ValueError, RuntimeError):
        return [], "连接顺序尚未核实"


def review_data(records, rules, result, decisions):
    report = result["validation"]
    traces = {row["line"]: row for row in report["rows"]}
    if len(records) != len(traces):
        raise HTTPException(409, "核验明细不完整，请重新核算。")
    reasons = defaultdict(list)
    for issue in report["issues"]:
        reasons[issue.get("line")].append(issue["reason"])
    for item in result.get("drawing_summary", {}).get("rows", []):
        if item.get("review") or item["status"] == "unmatched":
            reasons[item["line"]].append(item.get("reason") or "存在多个切分选择，请确认。")
    locked = {d["line"] for d in decisions if d["kind"] == "lock"}
    verified = set(result["verified_ids"])
    groups, columns, values, rows = {}, {}, {}, []
    directions = {}
    for i, group in enumerate(rules["groups"]):
        groups[group["name"]] = i
        core = molecule(group["core"])
        directions[i] = core_site_labels(core), linked_r_layout(core)
        labels = {f"R{n}": label for n, label in directions[i][0].items()}
        labels.update({f"X{n+1}": f"X{n+1}" for n in range(atom_variable_count(group))})
        for slot, label in labels.items():
            key = f"{i}/{slot}"
            columns[key] = dict(key=key, group=group["name"], slot=slot, label=label, values=[])
    for record in records:
        line, identifier = record["line"], record["id"]
        trace = traces.get(line)
        if not trace or trace["id"] != identifier:
            raise HTTPException(409, "核验结果与输入行不一致，请重新核算。")
        errors = reasons[line]
        for assignment in trace["assignments"]:
            if assignment.get("reason"):
                errors.append(assignment["reason"])
        if record["problems"]:
            status = "invalid"
        elif not trace["assignments"]:
            status = "unassigned"
        elif trace["status"] != "rebuilt" or identifier not in verified:
            status = "unverified"
        elif errors or record.get("warnings"):
            status = "review"
        else:
            status = "verified"
        row = dict(line=line, id=identifier, status=status, reasons=list(dict.fromkeys(errors)),
                   locked=line in locked, cells={})
        rows.append(row)
        for assignment in trace["assignments"]:
            number = groups[assignment["group"]]
            for term in assignment["terms"]:
                for slot in dict.fromkeys(term["slots"]):
                    key = f"{number}/{slot}"
                    if key not in columns:
                        continue
                    value_key = key, term_key(term["term"])
                    if value_key not in values:
                        order, note = _directions(term, *directions[number])
                        entry = dict(id=len(values), kind=term["kind"], term=term["term"], value=term["value"],
                                     order=order, direction=note,
                                     text=term["value"] if term["kind"] == "atom" else SPECIAL.get(term["kind"]),
                                     sites=term["sites"], lines=[], pending=[], ids=[])
                        values[value_key] = entry
                        columns[key]["values"].append(entry)
                    value = values[value_key]
                    if value["direction"] and not value["order"]:
                        if row["status"] == "verified":
                            row["status"] = "review"
                        if value["direction"] not in row["reasons"]:
                            row["reasons"].append(value["direction"])
                    value["lines"].append(line)
                    value["ids"].append(identifier)
                    if row["status"] != "verified":
                        value["pending"].append(identifier)
                    unique = term.get("alignment") == "unique"
                    row["cells"].setdefault(key, []).append(dict(
                        id=value["id"], atoms=term.get("atom_indices", []) if unique else [],
                        attachments=term.get("attachment_atoms", []) if unique else [],
                        alignment=term.get("alignment")))
    snapshot = dict(rows=rows, variables=list(columns.values()))
    return {**snapshot, "digest": fingerprint(encode(snapshot))}


def _document(selected, pending, draw):
    doc = Document()
    doc.add_heading("取代基核对表", 0)
    doc.add_paragraph(f"共选 {len(selected)} 个变量。整批待核对 {pending} 条。仅列当前稿已分配的实际取值。")
    pattern = word_variable_pattern({column["label"] for column in selected})
    expected, count = [], 0
    for column in selected:
        heading = doc.add_heading(level=1)
        add_word_text(heading, column["label"], pattern)
        heading.add_run(f"  ·  {column['group']}  ·  {len(column['values'])} 种")
        if not column["values"]:
            doc.add_paragraph("无已分配取值。")
            continue
        table = doc.add_table(rows=1, cols=3)
        table.style = "Table Grid"
        for cell, title in zip(table.rows[0].cells, ["完整取值", "出现次数", "原始编号"]):
            cell.text = title
        for item in column["values"]:
            cells = table.add_row().cells
            if item["text"]:
                cells[0].text = item["text"]
            else:
                mol = molecule(item["value"])
                if not mol:
                    raise ValueError("存在无法绘制的片段，请核对后再导出。")
                description = f"{column['key']}#{item['id']}"
                draw(doc, mol, 740, 360, 1.8, monochrome=True, substituent=True,
                     paragraph=cells[0].paragraphs[0], description=description)
                count += 1
                expected.append(description)
            if item["direction"]:
                cells[0].add_paragraph(item["direction"])
            if len(item["sites"]) > 1:
                cells[0].add_paragraph("联合连接，作为完整片段保留")
            cells[1].text = str(len(item["lines"]))
            cells[2].text = "、".join(item["ids"])
            if item["pending"]:
                cells[2].add_paragraph("待核对 " + "、".join(item["pending"]))
    data = BytesIO()
    doc.save(data)
    return data.getvalue(), expected, count


def variable_word(snapshot, body):
    if body.digest != snapshot["digest"]:
        raise HTTPException(409, "取代基清单已更新，请重新预览。")
    selected = [c for c in snapshot["variables"] if c["key"] in body.variables]
    if not selected or len(selected) != len(body.variables):
        raise HTTPException(422, "请选择当前稿中互不重复的变量。")
    pending = sum(r["status"] != "verified" for r in snapshot["rows"])
    figures = sum(not item["text"] for c in selected for item in c["values"])
    if body.editable and figures:
        if not word_available():
            raise HTTPException(409, "本机不具备可编辑对象导出条件，可改选图片版 Word。")
        objects = EditableFigures()
        data, _, count = _document(selected, pending, objects.draw)
        if len(objects.files) != count or count != figures:
            raise ValueError("结构对象数目不一致，已停止导出。")
        return objects.embed(data), "chemdraw"
    data, expected, count = _document(selected, pending, add_structure_image)
    with ZipFile(BytesIO(data)) as archive:
        tree = ElementTree.fromstring(archive.read("word/document.xml"))
        descriptions = [node.get("descr") for node in tree.iter() if node.tag.endswith("}docPr")]
        if descriptions != expected or count != figures:
            raise ValueError("Word 图与取值清单不一致，已停止导出。")
    return data, "images"


def install_review(api, edits, current, access, scoped, word_attachment):
    store = edits.store

    @api.post("/api/workspace/formula")
    def read_formula(file: UploadFile = File(...), user=Depends(current)):
        return inspect_formula(file.filename or "", file.file.read(1024 * 1024 + 1))

    def read(project, revision, user):
        with store.connection() as db:
            db.execute("BEGIN")
            project_state = access(db, project, user)
            row = scoped(db, "revisions", project, revision)
            if (row["stage"] != 1 or row["batch_id"] != project_state["batch_id"]
                    or project_state["head_id"] != revision):
                raise HTTPException(409, "当前基础稿已更新，请重新读取。")
            records = scoped(db, "batches", project, row["batch_id"])["records"]
            job = completed_coverage(db, project, revision)
            checked = edits.assessments.read(db, row, job, records).result
            decisions = decisions_for(db, revision)
        return review_data(decode(records), decode(row["data"]), checked, decisions)

    path = "/api/projects/{project}/revisions/{revision}/workspace/variables"

    @api.get("/api/projects/{project}/revisions/{revision}/workspace/figures/{index}")
    def variable_locations(project: str, revision: str, index: int, monochrome: bool = False, user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            state = access(db, project, user)
            row = scoped(db, "revisions", project, revision)
            if state["head_id"] != revision or state["batch_id"] != row["batch_id"] or row["stage"] != 1:
                raise HTTPException(409, "当前版本已变化，请重新载入。")
            groups = decode(row["data"])["groups"]
        if index < 0 or index >= len(groups):
            raise HTTPException(404, "没有这张通式。")
        formula = groups[index]
        mol = molecule(formula["core"])
        count = atom_variable_count(formula)
        drawer = rdMolDraw2D.MolDraw2DSVG(680, 410)
        options = drawer.drawOptions()
        if monochrome:
            options.useBWAtomPalette()
        options.clearBackground = False
        options.padding = .13
        options.bondLineWidth = 2.5
        draw_variable_labels(mol, options, x_sites=count)
        drawer.DrawMolecule(mol)
        drawer.FinishDrawing()
        positions = []
        labels = core_site_labels(mol)
        for atom in mol.GetAtoms():
            n = atom.GetAtomMapNum()
            if not n or (atom.GetAtomicNum() and n > count):
                continue
            slot = ("X" if atom.GetAtomicNum() else "R")+str(n)
            coordinate = drawer.GetDrawCoords(atom.GetIdx())
            positions.append(dict(key=f"{index}/{slot}", label=slot if atom.GetAtomicNum() else labels[n],
                                  x=round(coordinate.x, 2), y=round(coordinate.y, 2)))
        svg = _svg_ring_labels(drawer.GetDrawingText(), ring_labels(mol))
        return {"sites": positions, "svg": b64encode(svg.encode()).decode("ascii")}

    @api.get(path)
    def variables(project: str, revision: str, user=Depends(current)):
        return read(project, revision, user)

    @api.post(path+"/rename")
    def rename(project: str, revision: str, body: Rename, user=Depends(current)):
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核版本不能修改变量名。")
        draft = deepcopy(rules)
        group = next((g for g in draft["groups"] if g["name"] == body.group), None)
        port = int(body.slot[1:])
        core = molecule(group["core"]) if group else None
        original = core_site_labels(core).get(port) if core else None
        if not original or original == body.label:
            raise ValueError("请选择当前通式的取代位并输入不同的新名称。")
        if group.get("sub_definitions") or any(CHAIN_LENGTH_LABEL.fullmatch(s) for s in (body.label, original)):
            raise ValueError("本图带有嵌套定义或碳链限定，请在画布核对后调整。")
        if (not CUSTOM_VAR_LABEL.fullmatch(body.label)
                or (re.fullmatch(r"R\d+", body.label) and body.label != body.slot)):
            raise ValueError("请使用 Ra、L1、环A 等名称。重编号需在画布上调整对应端点。")
        node = next(a for a in core.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == port)
        node.SetProp("atomLabel", body.label)
        group["core"] = validated_formula_smiles(core, atom_variable_count(group))
        if core_site_labels(group["core"]).get(port) != body.label:
            raise ValueError("未能保留变量名称。")
        draft.update(parent_id=revision, reason=f"{group['name']} 变量 {original} 改名为 {body.label}")
        result = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(rules, draft, prior))
        impact = summarize_change(rules, draft, prior, result, len(records), force=True, records=records)
        if impact["lost"] or impact["gained"] or impact["scope_lost"]:
            raise ValueError("改名后覆盖结果变化，请改用通式画布核对。")
        owner = edits.commits.owner(project, revision, user, "changes")
        preview = edits.commits.put(owner, source, "revision.workspace_rename", {
            "strict": dict(summary=impact, rules=draft, outcome=result)})
        return {**preview, "core": group["core"], "ids": list(group["assignments"]),
                "x_sites": atom_variable_count(group)}

    @api.post(path+"/word")
    def export_variables(project: str, revision: str, body: Selection, user=Depends(current)):
        data, fmt = variable_word(read(project, revision, user), body)
        with store.connection(write=True) as db:
            if access(db, project, user)["head_id"] != revision:
                raise HTTPException(409, "导出过程中当前稿已变化，请重新预览。")
            audit(db, project, user["id"], "workspace.variables.export", revision+" "+",".join(body.variables))
        return word_attachment(data, f"variables-{revision[:12]}", fmt)

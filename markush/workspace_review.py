"""One projection of the saved assignment audit for the matrix, gallery and Word."""
from base64 import b64encode
from collections import defaultdict
from copy import deepcopy
import re
from io import BytesIO
from zipfile import ZipFile

from defusedxml import ElementTree
from docx import Document
from docx.shared import Inches
from fastapi import Depends, File, Form, HTTPException, UploadFile
from pydantic import Field, TypeAdapter, ValidationError
from rdkit.Chem.Draw import rdMolDraw2D

from .stage1_names import available_r, occupied_names, variable_locations as name_positions
from .chemistry import (CUSTOM_VAR_LABEL, CHAIN_LENGTH_LABEL, atom_variable_count,
                        core_site_labels, draw_variable_labels, fragment_endpoint_order, linked_r_layout,
                        ring_labels, _svg_ring_labels,
                        molecule, validated_formula_smiles)
from .chemdraw import EditableFigures, word_available
from .contracts import Strict
from .export import (FragmentNeedsRow, _direction_note, _linked_figure_order, add_structure_image,
                     add_word_text, word_variable_pattern)
from .stage1_commit import completed_coverage, fingerprint
from .stage1_decisions import decisions_for
from .stage1_changes import edit_alignment, summarize_change
from .work import calculate
from .stage1_mutations import term_key
from .storage import audit, decode, encode
from .workspace_stereo import StereoPreference, stereo_preference, update as update_stereo
from .workspace_formula import inspect_formula
from . import workspace_recovery, workspace_fragments
from .workspace_fragment_word import append_fragments, figure_value
from .stage1_api.selection import Choices
from .workspace_sites import resolve_sites, ResolveFormula
from .workspace_word_audit import save_checked
from .workspace_proof import bind_sources, verify_columns
from .workspace_evidence import checked_with_evidence, _pending
from .stage1_drawing import drawing_key
from .joint_values import display_review, source_ring


class Organize(Strict):
    group: str = Field(min_length=1, max_length=100)
    only: bool = Field(strict=True)


class Rename(Strict):
    group: str = Field(min_length=1, max_length=100)
    slot: str = Field(pattern=r"^R[1-9]\d{0,8}$")
    label: str = Field(min_length=1, max_length=12)


class Selection(Strict):
    digest: str = Field(min_length=1, max_length=100)
    variables: list[str] = Field(min_length=1, max_length=1000)
    editable: bool = False
    actual: bool = False


SPECIAL = {"absent": "条件性不存在", "hydrogen": "氢", "single_bond": "单键直连",
           "double_bond": "双键直连", "triple_bond": "三键直连", "repeat_zero": "重复次数为 0",
           "unresolved": "未识别"}


def value_text(term):
    if term["kind"] == "atom":
        return term["value"]
    if term["kind"] == "absent":
        return "条件性不存在（" + term.get("condition", "上级条件待核对") + "）"
    return SPECIAL.get(term["kind"])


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


_INCOMPLETE = frozenset({
    "search_limited", "calculation_failed", "prior_unresolved", "mapping_limit", "timeout",
    "ambiguous_assignment", "stereo_missing", "ambiguous_chain_length",
})


def review_data(records, rules, result, decisions):
    report = result["validation"]
    traces = {row["line"]: row for row in report["rows"]}
    if (len(records) != len(traces) or len(records) != len(report["rows"]) or
            len({r["line"] for r in records}) != len(records)):
        raise HTTPException(409, "核验明细不完整，请重新核算。")
    reasons = defaultdict(list)
    for issue in report["issues"]:
        reasons[issue.get("line")].append(issue["reason"])
    retained, retained_issues = {}, {}
    verified = set(result["verified_ids"])
    for item in result.get("drawing_summary", {}).get("rows", []):
        trace = traces.get(item["line"], {})
        if (item["status"] == "unmatched" and item.get("retained") and trace.get("id") == item["id"]
                and item["id"] in verified and trace.get("status") == "rebuilt"
                and set(item["retained"]) == {a["group"] for a in trace["assignments"]}):
            # A plain miss on a different formula leaves the old assignment intact.
            # Incomplete trials and conflicting stereo still require review.
            retained[item["line"]] = item["retained"]
            code = item.get("code")
            if code in _INCOMPLETE or code in ("stereo_conflict", "drawing_blocked"):
                retained_issues[item["line"]] = code
                reasons[item["line"]].append(item.get("reason") or "本次试算尚未完成，请重新核对。")
            continue
        if item.get("review") or item["status"] == "unmatched":
            reasons[item["line"]].append(item.get("reason") or "存在多个切分选择，请确认。")
    deferred = result.get("deferred", _pending(result.get("drawing_summary")))
    locked = {d["line"] for d in decisions if d["kind"] == "lock"}
    groups, columns, values, rows = {}, {}, {}, []
    from .site_equivalence import _rank, exchange_targets, free_permutations
    exchange_maps = {}
    directions, signatures, required, cores = {}, {}, {}, {}
    for i, group in enumerate(rules["groups"]):
        groups[group["name"]] = i
        core = molecule(group["core"])
        exchange_maps[i] = free_permutations(group)
        cores[i] = core
        directions[i] = core_site_labels(core), linked_r_layout(core)
        labels = {f"R{n}": label for n, label in directions[i][0].items()}
        labels.update({f"X{n+1}": f"X{n+1}" for n in range(atom_variable_count(group))})
        signatures[group["name"]] = drawing_key(group)
        required[i] = set(labels)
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
        info = deferred.get(identifier, {}) if not trace["assignments"] and not record["problems"] else {}
        if info and info["line"] != line:
            raise HTTPException(409, "待确认记录与原始行不一致，请重新核算。")
        disposition, code = info.get("disposition"), retained_issues.get(line, info.get("code"))
        if info.get("reason"):
            errors.append(info["reason"])
        if record["problems"]:
            status = "invalid"
        elif disposition == "undecided":
            status = "ambiguous" if info.get("choices", 0) > 1 else "unconfirmed"
            if not info.get("reason"):
                errors.append("有多种可还原的变量归属，请比较切口后确认。" if status == "ambiguous" else "仍需确认切分位置。")
        elif disposition in ("excluded", "undo"):
            status = "excluded"
            errors.append("已手动排除，未参与本次提取。" if disposition == "excluded" else "已撤回之前的拆分选择。")
        elif not trace["assignments"] and code in _INCOMPLETE:
            status = "incomplete"
        elif not trace["assignments"]:
            status = "unassigned" if disposition == "unmatched" else "incomplete"
            if not errors:
                errors.append("尚无匹配结论，请重新试算。" if status == "incomplete" else "当前通式无法匹配。")
        elif trace["status"] != "rebuilt" or identifier not in verified:
            status = "unverified"
        elif errors or record.get("warnings"):
            status = "review"
        else:
            status = "verified"
        row = dict(line=line, id=identifier, status=status, reasons=list(dict.fromkeys(errors)),
                   locked=line in locked, cells={}, missing=[], unplaced=[], rebuilt=identifier in verified and not record["problems"],
                   candidates=info.get("choices", 0), code=code, groups=[a["group"] for a in trace["assignments"]],
                   candidate_groups=[name for name, key in signatures.items()
                                     if info and (not info.get("formula") or info["formula"] == key)])
        if line in retained:
            row["retained"] = retained[line]
        if identifier in result.get("input_chirality", {}) and identifier in verified:
            from .input_chirality import input_center_labels
            row["input_centers"] = input_center_labels(record) or "按原分子保留"
        if status == "excluded":
            row["disposition"] = disposition
            row["recoverable"] = bool(info.get("formula")) and len(row["candidate_groups"]) == 1
            if not row["recoverable"]:
                row["reasons"].append("无法唯一定位原通式。请返回通式设计，选择适用的通式重新预览并核对该编号。")
        if row["rebuilt"] and not row["locked"] and len(row["groups"]) == 1 and status in ("verified", "review"):
            number = groups[row["groups"][0]]
            group = rules["groups"][number]
            if pairs := exchange_targets(group, group["assignments"].get(identifier, []), exchange_maps[number], include_closures=True):
                row["swaps"] = list(pairs)
                maps = exchange_maps[number]
                original = _rank(group["assignments"][identifier], maps)
                row["restores"] = [pair for pair, parts in pairs.items() if _rank(parts, maps) < original]
        rows.append(row)
        for assignment in trace["assignments"]:
            number = groups[assignment["group"]]
            seen = set()
            for term in assignment["terms"]:
                if not term["slots"] or set(term["slots"])-required[number] or term["kind"] == "unresolved":
                    row["unplaced"].append(dict(group=assignment["group"], term=term["term"]))
                    continue
                ring = source_ring(cores[number], term["term"], rules["groups"][number],
                                   result, identifier, expected=record["key"] if row["rebuilt"] else None,
                                   alignment=term.get("alignment"))
                for slot in dict.fromkeys(term["slots"]):
                    seen.add(slot)
                    key = f"{number}/{slot}"
                    if key not in columns:
                        continue
                    value_key = key, term_key(term["term"]), encode(ring) if ring else None
                    if value_key not in values:
                        order, note = _directions(term, *directions[number])
                        entry = dict(id=len(values), kind=term["kind"], term=term["term"], value=term["value"],
                                     order=order, direction=note,
                                     text=value_text(term),
                                     sites=term["sites"], lines=[], pending=[], ids=[])
                        if ring:
                            entry["ring"] = ring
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
                    unique = term.get("alignment") == "unique"
                    row["cells"].setdefault(key, []).append(dict(
                        id=value["id"], atoms=term.get("atom_indices", []) if unique else [],
                        attachments=term.get("attachment_atoms", []) if unique else [],
                        alignment=term.get("alignment"),
                        **{k: term[k] for k in ("mapping_count", "mapping_examples", "equivalence_reason",
                                              "bond_indices") if k in term},
                        **({"attachment_by_slot": term["attachment_by_slot"]} if unique and
                           term.get("attachment_by_slot") else {})))
            row["missing"].extend(f"{number}/{slot}" for slot in sorted(required[number]-seen))
        if row["unplaced"] or row["missing"]:
            if row["status"] == "verified":
                row["status"] = "review"
            row["reasons"].append("存在未定位的片段或缺失的变量取值，已保留可识别部分。")
    # This preference affects triage only. Never change the raw record,
    # validation, stereochemical evidence, or approval of the revision.
    preference = result.get("stereo_preference", dict(generation=0, skip=False))
    for row, record in zip(rows, records, strict=True):
        if (row["status"] == "review" and row["rebuilt"] and not row["reasons"]
                and record.get("warnings") == ["unspecified_stereo"]):
            row["stereo_only"] = True
            if preference.get("records", {}).get(str(row["line"]), preference["skip"]):
                row["status"] = "skipped"
    # Mark pending occurrences only after all terms of the row have been checked.
    by_line = {r["line"]: r for r in rows}
    for v in values.values():
        v["pending"] = [by_line[n]["id"] for n in v["lines"] if by_line[n]["status"] not in ("verified", "skipped")]
    counts = {status: sum(r["status"] == status for r in rows) for status in
              ("verified", "skipped", "ambiguous", "unconfirmed", "review", "unverified", "invalid", "unassigned", "incomplete", "excluded")}
    diagrams = [dict(name=name, assigned=sum(name in r["groups"] for r in rows),
                     confirmed=sum(name in r["groups"] and r["status"] in ("verified", "skipped") for r in rows),
                     fixed=not required[n]) for name, n in groups.items()]
    snapshot = dict(rows=rows, variables=list(columns.values()), counts=counts, diagrams=diagrams,
                    stereo_preference=preference)
    return {**snapshot, "digest": fingerprint(encode(snapshot))}


def _document(selected, pending, draw, *, actual=False, centers=(), skipped=(), fragments=((), ())):
    doc = Document()
    doc.sections[0].header.paragraphs[0].add_run("待核对稿 · 变量取值")
    doc.add_heading("具体取代基" if actual else "取代基来源表", 0)
    doc.add_paragraph(f"共选 {len(selected)} 个变量。整批待核对 {pending} 条。仅列当前稿已分配的实际取值。")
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
        if actual:
            paragraph = doc.add_paragraph()
            for i, item in enumerate(column["values"]):
                if i:
                    paragraph.add_run("、")
                if item["text"]:
                    paragraph.add_run(item["text"])
                if not figure_value(item):
                    continue
                description = f"{column['key']}#{item['id']}"
                draw(doc, molecule(figure_value(item)), 680, 360, 1.45,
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
        table.autofit = False
        for col, width in zip(table.columns, (3.6, 0.8, 1.6)):
            col.width = Inches(width)
            col.cells[0].width = Inches(width)
        for cell, title in zip(table.rows[0].cells, ["完整取值", "出现次数", "原始编号"]):
            cell.text = title
        for item in column["values"]:
            cells = table.add_row().cells
            wide = False
            if item["text"]:
                cells[0].text = item["text"]
            if structure := figure_value(item):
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
            if len(item["sites"]) > 1 and not column.get("joint"):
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
    return save_checked(doc), expected, count


def variable_word(snapshot, body):
    verify_columns(snapshot["variables"])
    snapshot = display_review(snapshot)
    if body.digest != snapshot["digest"]:
        raise HTTPException(409, "取代基清单已更新，请重新预览。")
    selected = [c for c in snapshot["variables"] if c["key"] in body.variables]
    if not selected or len(selected) != len(body.variables):
        raise HTTPException(422, "请选择当前稿中互不重复的变量。")
    # Follow the same non-fixed formula numbering as the review matrix.
    formulas = (g for g in snapshot.get("diagrams", []) if not g["fixed"])
    labels = {g["name"]: f"式（I-{i}）" for i, g in enumerate(formulas, 1)}
    selected = [dict(c, formula_label=labels.get(c["group"])) for c in selected]
    skipped = [r["id"] for r in snapshot["rows"] if r["status"] == "skipped"]
    pending = sum(r["status"] != "verified" for r in snapshot["rows"]) - len(skipped)
    fragments = workspace_fragments.selection(snapshot, selected)
    figures = sum(bool(figure_value(item)) for c in selected for item in c["values"])
    figures += sum(1 + sum(len(p["segments"]) for p in f["plans"]) for f in fragments[0])
    lines = {line for c in selected for v in c["values"] for line in v["lines"]}
    centers = [(r["id"], r["input_centers"]) for r in snapshot["rows"]
               if r["line"] in lines and r.get("input_centers")]
    if body.editable and figures:
        if not word_available():
            raise HTTPException(409, "本机不具备可编辑对象导出条件，可改选图片版 Word。")
        objects = EditableFigures()
        data, _, count = _document(selected, pending, objects.draw, actual=body.actual, centers=centers, skipped=skipped, fragments=fragments)
        if len(objects.files) != count or count != figures:
            raise ValueError("结构对象数目不一致，已停止导出。")
        return objects.checked_embed(data), "chemdraw"
    data, expected, count = _document(selected, pending, add_structure_image, actual=body.actual, centers=centers, skipped=skipped, fragments=fragments)
    with ZipFile(BytesIO(data)) as archive:
        tree = ElementTree.fromstring(archive.read("word/document.xml"))
        descriptions = [node.get("descr") for node in tree.iter() if node.tag.endswith("}docPr")]
        if descriptions != expected or count != figures:
            raise ValueError("Word 图与取值清单不一致，已停止导出。")
    return data, "images"


def current_base(db, project, revision, user, access, scoped, stale):
    state = access(db, project, user)
    row = scoped(db, "revisions", project, revision)
    if row["stage"] != 1 or row["batch_id"] != state["batch_id"] or state["head_id"] != revision:
        raise HTTPException(409, stale)
    return row


def read_review_basis(db, project, revision, row, assessments, scoped):
    """Read all evidence from the caller's transaction, never from a later revision."""
    records = scoped(db, "batches", project, row["batch_id"])["records"]
    job = completed_coverage(db, project, revision)
    checked = assessments.read(db, row, job, records).result
    rules = decode(row["data"])
    records = decode(records)
    return review_basis(db, project, revision, row, records, rules, checked)


def review_basis(db, project, revision, row, records, rules, checked):
    """Attach only decisions and history that still apply to this drawing and assignment."""
    checked = checked_with_evidence(db, project, revision, rules, checked, records)
    from .stage1_drawing import history_for
    from .stage1_mutations import combo_key
    history = history_for(db, revision)
    origins = {}
    for group in rules["groups"]:
        if not history or not linked_r_layout(molecule(group["core"])):
            continue
        signature = drawing_key(group)
        for key, parts in group["assignments"].items():
            prior = history.get(key, {})
            if prior.get("drawing") == signature and prior.get("chosen") == list(combo_key(parts)):
                source = prior.get("batch_source")
                origins[group["name"], key] = ("按位置批选" if source == "按位置批选" else
                                               "批量应用" if source else "人工选择")
    checked = dict(checked, stereo_preference=stereo_preference(db, project, row["batch_id"]),
                   source_revision=revision, source_origins=origins)
    return records, rules, checked, decisions_for(db, revision)


def bound_review(records, rules, checked, decisions):
    """Build fresh columns per consumer. Proposed edits supply their own unsaved evidence."""
    data = review_data(records, rules, checked, decisions)
    bind_sources(data["variables"], checked, rules["groups"])
    workspace_fragments.bind_fragments(data, records, rules, checked)
    return data


def install_review(api, edits, current, access, scoped, word_attachment):
    store = edits.store
    workspace_recovery.install(api, edits, current)

    @api.post("/api/workspace/formula/resolve")
    def resolve(body: ResolveFormula, user=Depends(current)):
        return resolve_sites(body)

    @api.post("/api/workspace/formula")
    def read_formula(file: UploadFile = File(...), atom_choices: str | None = Form(None, max_length=2048),
                     user=Depends(current)):
        try:
            choices = TypeAdapter(Choices).validate_json(atom_choices) if atom_choices else None
        except ValidationError as exc:
            raise ValueError("X 位取值格式无效，请逐一核对原子变量。") from exc
        return inspect_formula(file.filename or "", file.file.read(1024 * 1024 + 1), choices)

    def read(project, revision, user):
        with store.connection() as db:
            db.execute("BEGIN")
            row = current_base(db, project, revision, user, access, scoped, "当前基础稿已更新，请重新读取。")
            basis = read_review_basis(db, project, revision, row, edits.assessments, scoped)
        return bound_review(*basis)

    path = "/api/projects/{project}/revisions/{revision}/workspace/variables"

    @api.get("/api/projects/{project}/revisions/{revision}/workspace/figures/{index}")
    def variable_locations(project: str, revision: str, index: int, monochrome: bool = False, user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            row = current_base(db, project, revision, user, access, scoped, "当前版本已变化，请重新载入。")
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
            anchors = []
            for neighbor in atom.GetNeighbors():
                if not atom.GetAtomicNum():
                    point = drawer.GetDrawCoords(neighbor.GetIdx())
                    anchors.append([round(point.x, 2), round(point.y, 2)])
            positions.append(dict(key=f"{index}/{slot}", label=slot if atom.GetAtomicNum() else labels[n],
                                  anchors=anchors,
                                  x=round(coordinate.x, 2), y=round(coordinate.y, 2)))
        svg = _svg_ring_labels(drawer.GetDrawingText(), ring_labels(mol))
        return {"sites": positions, "svg": b64encode(svg.encode()).decode("ascii")}

    @api.get(path)
    def variables(project: str, revision: str, user=Depends(current)):
        data = display_review(read(project, revision, user))
        with store.connection() as db:
            db.execute("BEGIN")
            row = current_base(db, project, revision, user, access, scoped, "当前基础稿已更新，请重新读取。")
            return {**data, **workspace_recovery.evidence(db, project, revision, decode(row["data"]), data["rows"])}

    @api.put(path+"/stereo")
    def set_stereo(project: str, revision: str, body: StereoPreference, user=Depends(current)):
        with store.connection(write=True) as db:
            row = current_base(db, project, revision, user, access, scoped, "当前基础稿已更新，请刷新后重试。")
            batch = row["batch_id"]
            if row["reviewed_at"]:
                raise HTTPException(409, "此稿已审核，请建立新版本后调整构型提醒。")
            update_stereo(db, project, batch, user["id"], body, lambda: bound_review(
                *read_review_basis(db, project, revision, row, edits.assessments, scoped))["rows"])
        return variables(project, revision, user)

    @api.post(path+"/organize")
    def organize(project: str, revision: str, body: Organize, user=Depends(current)):
        from .stage1_drawing import _eligible, _formula, catalog, drawing_context, history_for
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at or len(rules["groups"]) < 2:
            raise HTTPException(409, "只能整理未审核的多通式稿。")
        with store.connection() as db:
            decisions = decisions_for(db, revision)
            history = history_for(db, revision)
        protected = set(drawing_context(rules, decisions, history)["protected"])
        draft = deepcopy(rules)
        keep, remove = [], []
        for group in draft["groups"]:
            (keep if (group["name"] == body.group) == body.only else remove).append(group)
        if not keep or not remove:
            raise HTTPException(409, "请重新选择当前稿中的一张通式。")
        if any(not _eligible(g) or g.get("attachment") or g.get("partial_evidence") for g in remove):
            raise HTTPException(409, "移出项含组合限制、联动位置或独立定义，请先在原稿中处理。")
        affected = {k for g in remove for k in g["assignments"]}
        if affected.intersection(protected):
            raise HTTPException(409, "移出项含已锁定或受保护的分配，请先核对对应编号。")
        orphan = affected - {k for g in keep for k in g["assignments"]}
        rows = [r for r in records if r["id"] in orphan and not r["problems"]]
        # Only unique, independently verified assignments may be transferred.
        # Do not reinterpret lessons, deferred choices, or constrained formulas.
        hits = defaultdict(list)
        unresolved = set()
        for group in keep:
            if not _eligible(group) or group.get("attachment") or group.get("partial_evidence"):
                unresolved.update(orphan)
                continue
            trial = catalog(dict(formula=_formula(group), records=rows, history=history,
                                 protected=[], pins=group.get("pins"), expected_head=revision, check_cut_preference=True))
            for key, parts in trial["auto"].items():
                if key not in history:
                    hits[key].append((group, parts))
            unresolved.update(k for family in trial["families"] for k in family["ids"])
            unresolved.update(p["id"] for p in trial["pending"] if p["code"] in
                              ("timeout", "mapping_limit", "calculation_failed", "search_limited", "drawing_blocked"))
        moved = {}
        for key, options in hits.items():
            if len(options) == 1 and key not in unresolved:
                group, parts = options[0]
                group["assignments"][key] = parts
                moved[key] = group["name"]
        names = [g["name"] for g in remove]
        draft.update(parent_id=revision, reason="整理通式，移出 " + "、".join(names)[:180],
                     groups=keep, scheme="unique" if len(keep)==1 else "grouped")
        result = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(rules, draft, prior))
        if not set(moved) <= set(result["verified_ids"]):
            raise HTTPException(409, "移交的分子未能全部还原，请先核对对应通式。")
        impact = summarize_change(rules, draft, prior, result, len(records), force=True, records=records)
        owner = edits.commits.owner(project, revision, user, "changes")
        preview = edits.commits.put(owner, source, "revision.workspace_organize", {
            "strict": dict(summary=impact, rules=draft, outcome=result)})
        return {**preview, "removed": names, "transferred": moved, "unassigned": sorted(orphan-set(moved)),
                "changes": workspace_recovery.destinations(records, rules, draft, affected)}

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
        if body.label in occupied_names(group):
            suggestion = available_r(group)
            hint = f"新增独立位置时可在画布使用 {suggestion}。" if suggestion else ""
            positions = dict(name_positions(group))
            raise HTTPException(409, {
                "code": "rename_name_conflict",
                "message": f"通式「{body.group}」中已有变量 {body.label}，请换用其他名称。{hint}",
                "conflicts": [{"name": body.label, "previous": positions.get(body.label),
                               "proposed": positions.get(original), "original": original}],
            })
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
        if group.get("attachment"):
            from .variable_attachment import rename_template
            rename_template(group,port,body.label)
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
        snapshot = read(project, revision, user)
        data, fmt = variable_word(snapshot, body)
        with store.connection(write=True) as db:
            state = access(db, project, user)
            if (state["head_id"] != revision or
                    stereo_preference(db, project, state["batch_id"]) != snapshot["stereo_preference"]):
                raise HTTPException(409, "导出过程中当前稿已变化，请重新预览。")
            audit(db, project, user["id"], "workspace.variables.export", revision+" "+",".join(body.variables))
        return word_attachment(data, f"variables-{revision[:12]}", fmt)

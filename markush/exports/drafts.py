"""Render checked system drafts, layered drafts and prior-art comparisons in Word."""

# markush.export is this module. Explicit same-name imports are historical exports,
# including rendering hooks used by audit and recovery callers.
import io
import re as re
from collections import Counter as Counter, defaultdict
from datetime import UTC, datetime
from itertools import groupby as groupby

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from PIL import Image as Image, ImageChops as ImageChops, ImageDraw as ImageDraw, ImageFont as ImageFont
from rdkit import Chem as Chem
from rdkit.Chem.Draw import rdMolDraw2D as rdMolDraw2D

from .cdx_audit import DraftRenderingError, DrawingIntegrityError
from .manuscript_audit import save_checked
from markush.chemistry import (
    DIRECT_BONDS as DIRECT_BONDS,
    LINKED_R_VALUE as LINKED_R_VALUE,
    atom_variable_count,
    core_site_labels as core_site_labels,
    direct_bond_type as direct_bond_type,
    draw_substituent as draw_substituent,
    draw_variable_labels as draw_variable_labels,
    ring_label_boxes as ring_label_boxes,
    ring_labels as ring_labels,
    fragment_endpoint_order as fragment_endpoint_order,
    is_atom_variable,
    labels as labels,
    linked_r_layout as linked_r_layout,
    linked_r_outer_bonds as linked_r_outer_bonds,
    molecule as molecule,
    split_linked_r_values as split_linked_r_values,
    validate_linked_r_values as validate_linked_r_values,
)
from markush.substituents.fragments.split import (
    prune_group_sub_definitions as prune_group_sub_definitions,
    sub_definition_option_matches as sub_definition_option_matches,
)
from markush.formulas.names import naming_issues as naming_issues
from markush.substituents.matching.linked_solver import chain_sites as chain_sites
from markush.substituents.matching.linked_topology import (
    linked_r_chain as linked_r_chain,
    linked_r_graph as linked_r_graph,
)
from markush.substituents.review.partial_evidence import read_partial_evidence as read_partial_evidence
from markush.claims.clauses import (
    ApplicabilityLimit as ApplicabilityLimit,
    clause_limits as clause_limits,
    inherited_restrictions as inherited_restrictions,
    vacancy_requirements as vacancy_requirements,
)
from markush.claims.subdefinitions import read_manual_definitions as read_manual_definitions
from .claim_readback import ClaimDrawings, WordCheck
from markush.claims.text_audit import (
    APPLICABILITY_INTRO as APPLICABILITY_INTRO,
    CHOICE_INTRO as CHOICE_INTRO,
    COMBINATION_LIMIT_INTRO as COMBINATION_LIMIT_INTRO,
    PAIR_CONNECTIONS as PAIR_CONNECTIONS,
    SHARED_SUFFIX as SHARED_SUFFIX,
    VACANCY_RULE as VACANCY_RULE,
    audit_formula_text as audit_formula_text,
    read_combination_limits as read_combination_limits,
    read_site_terms as read_site_terms,
    read_vacancy_rules as read_vacancy_rules,
    rendered_digest,
)
from markush.claims.upper_layering import option_values
from markush.claims.coverage import groups_for_claim as groups_for_claim
from markush.claims.body import stage1_claim_body

# Keep the original import surface for route handlers and readers of older drafts.
from markush.claims.outline import (
    allowed_combinations,
    claim_content as claim_content,
    stage1_draft,
    structure_references as structure_references,
)
from .styles import (
    BODY_VARIABLE_TOKEN as BODY_VARIABLE_TOKEN,
    CARBON_RANGE_TOKEN as CARBON_RANGE_TOKEN,
    WORD_FONT_SIZE as WORD_FONT_SIZE,
    _add_formatted_runs as _add_formatted_runs,
    add_word_text,
    configure_draft_styles,
    draft_word_variables,
    word_variable_pattern,
)
from markush.substituents.notation import (
    SHORT_ACYCLIC_NAMES as SHORT_ACYCLIC_NAMES,
    SHORT_DIVALENT_NAMES as SHORT_DIVALENT_NAMES,
    SUBSTITUENT_NAMES as SUBSTITUENT_NAMES,
    _SHORT_ACYCLIC_TEMPLATES as _SHORT_ACYCLIC_TEMPLATES,
    _SHORT_SYMMETRIC_DIVALENT_TEMPLATES as _SHORT_SYMMETRIC_DIVALENT_TEMPLATES,
    _canonical_fragment_key as _canonical_fragment_key,
    _direction_note as _direction_note,
    _linked_figure_order as _linked_figure_order,
    fragment_definitions,
    fragment_sites as fragment_sites,
    short_divalent_name as short_divalent_name,
    short_substituent_name as short_substituent_name,
)
from .definitions import (
    FRAGMENT_REFERENCE as FRAGMENT_REFERENCE,
    _peeled_sub_paragraphs as _peeled_sub_paragraphs,
    _preferred_l3_sentence as _preferred_l3_sentence,
    _site_definition_entries as _site_definition_entries,
    _unknown_references as _unknown_references,
    claim_display_parts as claim_display_parts,
    combination_definition,
    combination_limit_content as combination_limit_content,
    factor_stage1_combinations as factor_stage1_combinations,
    linked_formula_content as linked_formula_content,
    nested_definition_paragraphs as nested_definition_paragraphs,
    restriction_sentence,
    site_definition_paragraphs as site_definition_paragraphs,
    stage1_formula_content as stage1_formula_content,
    stage1_term as stage1_term,
    upper_definition_paragraphs as upper_definition_paragraphs,
)
from .figures import (
    FRAGMENT_DRAWING_SIZES as FRAGMENT_DRAWING_SIZES,
    FragmentNeedsRow as FragmentNeedsRow,
    _FRAGMENT_DPI as _FRAGMENT_DPI,
    _FRAGMENT_SCALE as _FRAGMENT_SCALE,
    _draw_ring_labels as _draw_ring_labels,
    _draw_structure as _draw_structure,
    _fixed_fragment as _fixed_fragment,
    _fragment_canvas as _fragment_canvas,
    _ring_font as _ring_font,
    add_claim_definition,
    add_fixed_structures,
    add_formula_figure,
    add_fragment_figures,
    add_structure_image,
    add_table_row as add_table_row,
    claim_fragment_size as claim_fragment_size,
    claim_fragment_size_class as claim_fragment_size_class,
    fragment_bond_points as fragment_bond_points,
    fragment_inches as fragment_inches,
    render_structure_png as render_structure_png,
    structure_table as structure_table,
    text_table,
)


def add_formula_definition(doc, reference, group, *, draw=True, limit=1000, fragment_labels=None, width=4.7,
                           parent_group=None, parent_number=None):
    x_sites = atom_variable_count(group)
    atom_labels = [f"X{site}" for site in range(1, x_sites + 1)]
    if draw:
        add_formula_figure(doc, reference["label"], group, width)
    combinations = list(dict.fromkeys(tuple(sorted(combo)) for combo in allowed_combinations(group)))
    shown = combinations[:limit]
    fragments, numbered = fragment_definitions(shown, fragment_labels)
    if parent_group is not None and parent_number is not None:
        sentence = restriction_sentence(group, parent_group, parent_number, fragments)
        if sentence:
            doc.add_paragraph(sentence).paragraph_format.keep_with_next = True
            add_fragment_figures(doc, numbered)
            return fragments
    sites = "、".join(reference["sites"])
    if x_sites:
        positions = "、".join(atom_labels)
        meaning = ("C、N、O、S分别表示碳、氮、氧、硫原子，氢数按同组连接和价态确定。不存在的R位不引入额外原子。"
                   if group.get("atom_choices") else "CH 表示带一个氢的碳，N 表示不带氢的氮。")
        lead = (f"{positions}标在对应的原子位置。{meaning}"
                f"{sites}按下表同一行取值，各行之间不可交叉组合。")
    else:
        lead = (f"其中，{sites}的取值组合为下表任一行所列的一组。"
                if len(reference["sites"]) > 1 else f"其中，{sites}为下表任一行所列的取代基。")
    doc.add_paragraph(lead).paragraph_format.keep_with_next = True
    if len(combinations) > len(shown):
        doc.add_paragraph(f"本稿仅展示前 {len(shown):,} 组，共 {len(combinations)} 组，完整限定待补入。")
    if x_sites:
        assignments = {}
        for number, combo in group["assignments"].items():
            assignments.setdefault(tuple(sorted(combo)), []).append(number)
        rows = []
        for index, combo in enumerate(shown, 1):
            atom_values = defaultdict(list)
            for part in combo:
                if is_atom_variable(part):
                    position, value = part.split("=", 1)
                    atom_values[position].append(value)
            values = ["、".join(atom_values[label]) or "待核对" for label in atom_labels]
            substituents = [part for part in combo if not is_atom_variable(part)]
            rows.append((str(index), *values,
                         combination_definition(substituents, fragments) if substituents else "—",
                         "、".join(assignments.get(combo, [])) or "—"))
        atom_width = min(0.50, 2.5 / x_sites)
        text_table(doc, ("组合", *atom_labels, "取代基限定", "输入编号"), rows,
                   (0.58, *([atom_width] * x_sites), 4.52 - atom_width * x_sites, 0.90))
    else:
        text_table(doc, ("组合", "取代基限定"),
                   [(str(index), combination_definition(combo, fragments)) for index, combo in enumerate(shown, 1)],
                   (0.65, 5.35))
    add_fragment_figures(doc, numbered)
    return fragments


def add_stage1_claims(doc, draft, content, draw, dedupe=False):
    checked = ClaimDrawings(content, draw, dedupe=dedupe)
    figures = {figure["label"]: figure for figure in content["fragments"]}
    variable_pattern = draft_word_variables(draft, figures.values(), content.get("body", ()))
    drawn = set()
    for block in content["body"]:
        if block["kind"] == "formula":
            if dedupe and block["label"] in drawn:
                continue
            image = add_formula_figure(doc, block["label"], {"core": block["smiles"], "x_sites": block["x_sites"]},
                                       3.7, draw=checked.draw, strict=True)
            drawn.add(block["label"])
            if draw is add_structure_image and len(image._p.xpath(".//w:drawing")) != 1:
                raise DraftRenderingError(f"Word 正文缺少{block['label']}的通式图，无法导出。")
        elif block["kind"] == "fixed":
            groups = [{"name": figure["group"], "core": figure["smiles"]} for figure in block["figures"]]
            table = add_fixed_structures(doc, groups, draft["structures"], draw=checked.draw)
            if draw is add_structure_image and len(table._tbl.xpath(".//w:drawing")) != len(groups):
                raise DraftRenderingError("Word 正文的固定结构图数量不一致，无法导出。")
        else:
            paragraph = add_claim_definition(doc, block, figures, checked.draw, variable_pattern)
            if draw is add_structure_image and block.get("display_parts"):
                output = "".join((node.text or "") if node.tag == qn("w:t") else (node.get("descr") or "")
                                 for node in paragraph._p.xpath(".//w:t | .//wp:docPr"))
                if output != block["text"]:
                    raise DraftRenderingError("Word 正文的片段图或排列未通过核对，无法导出。")
            if block["role"] in {"claim", "intro", "choice-heading", "notation", "draft-note", "summary-lead"}:
                paragraph.paragraph_format.keep_with_next = True
    checked.finish()


def upper_draft_docx(project, revision, draft, upper, refs, *, draw=add_structure_image, used_refs=None):
    doc = Document()
    doc.core_properties.title = "上位取代基实施方案草稿"
    configure_draft_styles(doc)
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.27), Inches(11.69)
    section.top_margin = section.bottom_margin = Inches(0.88)
    section.left_margin = section.right_margin = Inches(1.03)
    doc.add_heading("上位取代基实施方案草稿", 0)
    doc.add_paragraph(f"{project['name']} · 供 IP 审阅")
    add_stage1_claims(doc, draft, draft, draw, dedupe=True)
    doc.add_page_break()
    doc.add_heading("结构与案例核对", 1)
    doc.add_paragraph(f"基础稿版本 {revision['id']}。逐图回拼核对以此版本的原始片段为准。")
    guidance_only = upper.get("definitions_source") == "program"
    if upper.get("model"):
        role = "写作指引模型" if guidance_only else "生成模型"
        doc.add_paragraph(f"{role} {upper['model']}。")
    elif upper.get("source") == "workbuddy_api":
        role = "写作指引由 WorkBuddy 企业 Agent 提供。" if guidance_only else "生成方式为 WorkBuddy 企业 Agent。"
        doc.add_paragraph(role)
    if upper["notice"]:
        doc.add_paragraph(upper["notice"])
    if gen := upper.get("generalization"):
        summary = gen.get("summary") or {}
        doc.add_heading("上位概括规则核对", 2)
        doc.add_paragraph(
            f"规则库共 {gen.get('rule_count', 0)} 条规则（L2 {gen.get('l2_count', 0)} + L3 {gen.get('l3_count', 0)}）。"
            f"本批非氢片段 L3 覆盖 {summary.get('covered_fragments', 0)} / {summary.get('total_fragments', 0)}"
            f"（{summary.get('coverage_pct', 100.0)}%），未覆盖 {summary.get('uncovered_fragments', 0)} 项。"
            "无实施例支撑的 L3 类别及 suggest 常见成员均未写入正文。"
        )
        for warning in summary.get("split_warnings", ()):
            doc.add_paragraph(f"拆变量提示 · {warning}")
        gen_rows = []
        for grp in gen.get("groups", ()):
            formula = draft["structures"].get(grp["group"], {}).get("label", grp["group"])
            for var in grp.get("variables", ()):
                for entry in (var, *var.get("sub_variables", ())):
                    l3_parts = []
                    for cat in entry.get("l3_categories", ()):
                        note = f"{cat['name']}（{cat['matched_count']}）"
                        if cat.get("substituted_by"):
                            note += f"[任选被{'/'.join(cat['substituted_by'])}取代]"
                        if cat.get("deuterated"):
                            note += "[含D]"
                        l3_parts.append(note)
                    if entry.get("has_h"):
                        l3_parts.append("H")
                    unc_parts = [
                        f"{item['smiles']}（{item['reason']}）" if item.get("reason") else item["smiles"]
                        for item in entry.get("uncovered", ())
                    ]
                    gen_rows.append((
                        formula,
                        entry["variable"],
                        f"{entry['covered_count']}/{entry['total_count']} ({entry['coverage_pct']}%)"
                        if entry["total_count"] else "仅 H",
                        "、".join(l3_parts) or "无",
                        "；".join(unc_parts) or "无",
                    ))
        if gen_rows:
            text_table(
                doc,
                ("式号", "变量", "覆盖率", "已支撑 L3 上位类别", "未覆盖 / 待人工确认"),
                gen_rows,
                (0.85, 0.7, 0.95, 1.9, 1.6),
                compact=True,
                split_rows=True,
            )
    references = {ref["id"]: ref for ref in refs}
    printed = {}

    def cite(identifier):
        ref = references[identifier]
        printed[identifier] = ref
        return ref

    guidance = upper.get("patent_guidance") or {}
    if guidance.get("style_notes") or guidance.get("site_plans"):
        doc.add_heading("参考专利写法借鉴", 2)
        for item in guidance.get("style_notes", ()):
            doc.add_paragraph(item["note"])
            for cid in item.get("case_ids", ()):
                if cid in references:
                    add_reference(doc, cite(cid), 2)
        for plan in guidance.get("site_plans", ()):
            formula = draft["structures"].get(plan["group"], {}).get("label", plan["group"])
            pref = f"（优选收窄：{'、'.join(plan['preferred_l3'])}）" if plan.get("preferred_l3") else ""
            doc.add_paragraph(f"{formula} {plan['variable']}{pref} · {plan.get('note', '')}")
            for cid in plan.get("case_ids", ()):
                if cid in references:
                    add_reference(doc, cite(cid), 2)
    for item in upper["definitions"]:
        formula = draft["structures"][item["group"]]["label"]
        variables = item.get("variables", [f"R{item['site']}a"])
        internal = f"R{item['site']}"
        site_label = draft["structures"][item["group"]].get("site_labels", {}).get(str(item["site"]), internal)
        pattern = word_variable_pattern([site_label, *variables])
        add_word_text(doc.add_heading(level=2), f"{formula} {site_label}（{'、'.join(variables)}）", pattern)
        if site_label != internal:
            doc.add_paragraph(f"母位内部编号 {internal}，对应显示名 {site_label}。")
        add_word_text(doc.add_paragraph(), item["reason"], pattern)
        doc.add_paragraph(f"列明的子变量可还原 {len(item['options'])} 种原稿片段。")
        if item["category_max"]:
            doc.add_paragraph("上位类别可覆盖超出已列结构的范围，待核对本案支持。")
        if warning := item.get("range_source_warning"):
            doc.add_paragraph(warning)
        rows = [("；".join(f"{name}={'H' if value is None else value.strip() or '待核对'}" for name, value in zip(variables, option_values(option))),
                 row["smiles"], "、".join(row["input_ids"]))
                for option in item["options"] for row in option["fragments"]]
        text_table(doc, ("子变量取值", "可还原的本案片段", "输入编号"), rows,
                   (1.65, 2.65, 1.7), compact=True, split_rows=True, variable_columns={0: pattern})
        for identifier in item["case_ids"] + item.get("support_ids", []):
            add_reference(doc, cite(identifier), 2)
    cited = {identifier for item in upper["definitions"] for identifier in item["case_ids"] + item.get("support_ids", [])}
    case_links = upper.get("case_claim_links", ())
    pair_ids = {identifier for link in case_links for identifier in link.values()}
    if case_links:
        doc.add_heading("参考专利的母项与从属项", 2)
        for link in case_links:
            parent, child = cite(link["parent_id"]), cite(link["child_id"])
            doc.add_paragraph(f"{child['title']} · 母项 {parent['label']}（原件第 {parent['page']} 页）"
                              f" → 从属项 {child['label']}（原件第 {child['page']} 页）")
    other_refs = [ref for ref in refs if ref["id"] not in pair_ids]
    if other_refs and not cited:
        doc.add_heading("检索到的参考页", 2)
        for ref in other_refs:
            add_reference(doc, cite(ref["id"]), 2)
    try:
        data = save_checked(doc)
    except ValueError as exc:
        raise DrawingIntegrityError(str(exc)) from exc
    if used_refs is not None:
        # A requested image fallback replaces the editable attempt's citations.
        used_refs[:] = printed.values()
    return data


def add_coverage_summary(doc, result):
    stereo_ids = result.get("unspecified_stereo_ids", [])
    if result.get("exact"):
        label = "按输入结构表示精确覆盖" if stereo_ids else "精确覆盖"
    elif not result:
        label = "核算尚未完成"
    elif result.get("scope") == "open" or result.get("truncated"):
        label = "已进行部分范围核算"
    else:
        label = "已核算，差异待核对"
    doc.add_paragraph(label + "。本稿供 IP 同事审阅。")
    if result:
        doc.add_paragraph(f"已生成 {result['generated_count']} 个结构。"
                          f"当前结果未匹配编号：{', '.join(result['missing_ids']) or '无'}。"
                          f"与输入集合相比的新增结构：{len(result['extras'])}。")
    if stereo_ids:
        doc.add_paragraph(f"以下 {len(stereo_ids)} 个编号按输入保留未指定的立体信息。"
                          "覆盖核算以输入文件中的结构表示为单位。")
        doc.add_paragraph("、".join(stereo_ids))


def _confirmation(revision):
    if not revision.get("reviewed_at"):
        return "待确认版本"
    if not revision.get("reviewed_by_name") or not revision.get("review_scope"):
        return "本版有历史确认记录，确认人或范围待核对。"
    when = datetime.fromtimestamp(revision["reviewed_at"], UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    signer = ("本机预览已确认此版本（未记录个人身份）" if revision.get("reviewed_locally")
              else f"账号「{revision['reviewed_by_name']}」已确认此版本")
    return (f"{signer} · {when}\n"
            f"版本 {revision['id']} · 确认范围为{revision['review_scope']}。")


def add_stage1_document(doc, revision, rules, result, draw):
    from markush.revisions.validation import clean_stage1

    draft = stage1_draft(rules)
    content = stage1_claim_body(rules, draft)
    alignment = result.get("alignment")
    review_items = [label for needs_review, label in (
        (not result.get("exact"), "结构或覆盖情况"),
        (not content["text_audit"]["ok"], "变量限定或片段引用"),
        (not result.get("validation", {}).get("checks", {}).get("reference", True)
         or (alignment and alignment.get("status") != "consistent"), "通式的参考连接位置"),
    ) if needs_review]
    scope = result.get("draft_scope")
    validation = result.get("validation") or {}
    if validation.get("render_digest") and validation["render_digest"] != rendered_digest(content):
        raise DraftRenderingError("Word 正文、结构图或适用条件与核验时不同，请重新核验后再导出。")
    if validation.get("issues"):
        review_items.append("变量归属与具体片段")
    if scope and (not scope["complete"] or scope["extra_examples"] or scope["missing_ids"]):
        review_items.append("成文范围")
    passed = clean_stage1(result) and content["text_audit"]["ok"] and not review_items
    bound = revision.get("reviewed_at") and revision.get("review_matches")
    if not (passed and bound):
        paragraph = doc.add_paragraph()
        paragraph.add_run("待核对稿").bold = True
    if review_items:
        doc.add_paragraph("、".join(review_items) + "待核对。请在 MarkushLab 查看本方案的核对详情。")
        if scope and scope["extra_examples"]:
            doc.add_paragraph("逐位列出的取值可组合出已列组合之外的结构，具体示例见工作台。")
        if validation.get("issues"):
            doc.add_paragraph(f"有 {len(validation['issues'])} 项变量或具体片段待核对，来源及取值见工作台。")
    if bound:
        decision = "人工已确认本次核验结果。" if passed else "人工已确认差异，核验仍有待处理项。"
    elif revision.get("reviewed_at"):
        decision = "原审核记录与当前核验结果未能对应，需重新确认。"
    else:
        decision = "尚未人工确认。"
    program = "程序核验通过。" if passed else "程序核验尚未通过。" if validation else "尚无完整的程序核验结果。"
    pending_sources = dict.fromkeys(
        source["id"] for issue in revision.get("fragment_selection", ((), ()))[1]
        for source in issue["sources"]
    )
    doc.add_paragraph(("成文与覆盖 · " if pending_sources else "") + program + decision)
    if pending_sources:
        doc.add_paragraph(f"片段来源待核对 {len(pending_sources)} 条，编号 {'、'.join(pending_sources)}。"
                          "请对照附录核查完整片段或切口。")
    if bound:
        doc.add_paragraph(_confirmation(revision))
    if not scope or not scope["complete"]:
        doc.add_paragraph("成文范围尚未核完。")
    for item in (scope or {}).get("claim_checks", ()):
        if (not item["complete"] or item["extra_count"]) and "checked_combinations" in item:
            total = item.get("candidate_combinations")
            suffix = f" / {total}" if total is not None else ""
            doc.add_paragraph(f"权利要求 {item['number']} 已核对 {item['checked_combinations']}{suffix} 组取值。"
                              "取值按连接位统计，包含可能受化学条件限制的搭配。")
        for reason in item.get("stop_notes", ()):
            doc.add_paragraph(reason)
        if item["extra_count"]:
            extent = "" if item["complete"] else "至少"
            doc.add_paragraph(f"权利要求 {item['number']} 已发现{extent} {item['extra_count']} 个额外结构。")
        if not item["complete"] and item["review"]:
            doc.add_paragraph(f"权利要求 {item['number']} 的成文范围待核对。{item['review'][0]}")
    if rules.get("scope") == "open":
        doc.add_paragraph("仅核算已列组合，完整范围待 IP 复核。")
    if retained := result.get("input_chirality"):
        doc.add_paragraph(f"{len(retained)} 条输入保留了通式未限定的原始手性。按编号核对具体构型，通式不指定这些位置的构型。")
    if stereo_ids := result.get("unspecified_stereo_ids"):
        doc.add_paragraph(f"{len(stereo_ids)} 条输入按原样保留未指定的立体信息。")
    prefix = [p.text for p in doc.paragraphs]
    if revision.get("definition_columns"):
        from .fragment_layout import definition_graphics
        # Use the very same public label for the cross-reference and caption.
        names = {key: entry["label"] for key, entry in draft["structures"].items()}
        links, figures = definition_graphics(content, revision["definition_columns"],
                                              revision["fragment_selection"][0], names=names)
        body = list(content["body"])
        for index, reference in links.items():
            body[index] = dict(body[index], text=reference)
            body[index].pop("display_parts", None)
        content = dict(content, body=body, definition_graphics=figures)
    add_stage1_claims(doc, draft, content, draw)
    return prefix, content


RELATIONS = {"independent": "独立项", "subset": "母项的真子集", "equal": "与母项范围相同",
             "empty": "空范围", "outside_parent": "超出母项", "partial": "范围关系待人工核对"}


def add_layered_document(doc, revision, rules, result, comparison, refs, draw=add_structure_image):
    draft = stage1_draft(rules)
    numbers = {claim["id"]: content["number"] for claim, content in zip(rules["claims"], draft["claims"])}
    doc.add_paragraph(_confirmation(revision))
    if rules["scope"] == "open":
        doc.add_paragraph("部分核算。下文的结构清单仅核算列明的通式及整组取代基组合。"
                          "自由文字限定及其对保护范围的影响待 IP 复核。")
    stage3 = revision["stage"] == 3
    if (result.get("claim_blockers") or result.get("issues") or (not stage3 and result.get("missing_ids")) or
            rules["scope"] == "finite" and (not result.get("complete") or result.get("claim_issues"))):
        doc.add_paragraph("待复核。结构或条款范围存在核算问题，详见文末核对记录。")
    doc.add_heading("权利要求草稿", level=1)
    content = stage1_claim_body(rules, draft, inherit=True)
    variable_pattern = draft_word_variables(draft, content["fragments"])
    if not content["text_audit"]["ok"]:
        doc.add_paragraph("草稿的变量限定或片段引用存在差异，详见文末成文核对记录。")
    add_stage1_claims(doc, draft, content, draw, dedupe=True)

    doc.add_page_break()
    doc.add_heading("修订与结构核对记录" if stage3 else "分层修改与结构核对记录", level=1)
    doc.add_paragraph(f"本版 {revision['id']}")
    doc.add_paragraph(f"改前版本 {revision['parent_id']}")
    if "restored_from" in revision:
        doc.add_paragraph(f"恢复来源版本 {revision['restored_from'] or '待核对'}")
    application = rules.get("layering_application")
    if application:
        site = f" · {application['site']}" if application.get("site") else ""
        label = "历史稿采纳建议" if "restored_from" in revision else "采纳建议"
        doc.add_paragraph(f"{label} {application['opinion_id']}")
        if application.get("model"):
            doc.add_paragraph(f"生成模型 {application['model']}")
        add_word_text(doc.add_paragraph(), f"权利要求 {numbers[application['claim_id']]}{site}", variable_pattern)
        add_word_text(doc.add_paragraph(), application["text"], variable_pattern)
        evidence = {ref["id"]: ref for ref in refs}
        for layer in application.get("layers", []):
            number = numbers[layer["claim_id"]]
            add_word_text(doc.add_paragraph(), f"权利要求 {number} 的限定依据 · {layer['text']}", variable_pattern)
            if not layer["evidence_ids"]:
                doc.add_paragraph("程序按基础稿结构自动收窄，未引用外部原件页。")
            for identifier in layer["evidence_ids"]:
                if ref := evidence.get(identifier):
                    doc.add_paragraph(f"{ref['title']} · {ref['label']} · 原件第 {ref['page']} 页")
    if stage3:
        retained = result.get("covered_ids", [])
        missing = result.get("missing_ids", [])
        doc.add_paragraph(f"本版覆盖 {len(retained)} 个输入编号。当前范围之外的输入编号为{'、'.join(missing) or '无'}。")
        if stereo := result.get("unspecified_stereo_ids"):
            doc.add_paragraph(f"按输入原样保留未指定立体信息的编号为{'、'.join(stereo)}。")
    else:
        add_coverage_summary(doc, result)
    doc.add_paragraph("盐、立体异构体及自由文字限定未纳入结构核算，由 IP 复核。")
    doc.add_paragraph("正文按位点列举片段。回拼与覆盖数量依据系统记录的结构，位点之间的搭配范围由 IP 复核。")
    if content["text_audit"]["ok"]:
        doc.add_paragraph("成文核对通过。已核对记录的结构规则及正文片段插图。")
    else:
        for issue in content["text_audit"]["issues"]:
            add_word_text(doc.add_paragraph(), f"成文待核对 · {issue}", variable_pattern)
    for item in result.get("claim_ranges", []):
        label = "有限范围" if item["complete"] else "部分核算"
        doc.add_paragraph(f"权利要求 {numbers[item['claim_id']]} · {label} · "
                          f"{item['structure_count']} 个结构 · {RELATIONS[item['relation']]}")
    findings = {(item["claim_id"], item["reason"]) for key in ("claim_issues", "claim_blockers")
                for item in result.get(key, [])}
    for claim_id, reason in sorted(findings):
        doc.add_paragraph(f"权利要求 {numbers[claim_id]} · {reason}")
    for item in result.get("issues", []):
        doc.add_paragraph(f"{item.get('id', '结构组合')} · {item['reason']}")
    mappings, inputs = content["mappings"], content["inputs"]
    doc.add_heading("输入编号与结构", level=2)
    text_table(doc, ("结构编号", "输入编号", "SMILES"),
               [(draft["structures"][group["name"]]["label"], "、".join(group["assignments"]) or "无", group["core"])
                for group in rules["groups"]], (1.15, 1.45, 3.4), split_rows=True, compact=True)
    if inputs:
        doc.add_heading("限定组与输入编号", level=2)
        text_table(doc, ("权利要求", "式号", "限定组", "输入编号"), inputs,
                   (0.8, 0.95, 0.65, 3.6), split_rows=True, compact=True)
    if mappings:
        doc.add_heading("取代基连接位置对照", level=2)
        text_table(doc, ("权利要求", "式号", "连接位", "名称", "片段 SMILES"), mappings,
                   (0.8, 0.95, 0.7, 1.15, 2.4), compact=True, variable_columns={2: variable_pattern})
    if comparison:
        qualifier = "有限结构" if comparison["complete"] else "已枚举的有限结构（部分核算）"
        doc.add_heading("与改前版本的结构对照", level=2)
        doc.add_paragraph(f"对照对象为{qualifier}。已有条款对照改前版本，新增从属项对照其直接母项。")
        rows = []
        for item in comparison["claims"]:
            for key, label in (("added", "新增"), ("retained", "保留"), ("removed", "移除")):
                for smiles in item[key]:
                    ids = "、".join(comparison["input_ids"].get(smiles, [])) or "—"
                    rows.append((str(numbers[item["claim_id"]]), label, ids, smiles))
        if rows:
            text_table(doc, ("权利要求", "变化", "输入编号", "结构 SMILES"), rows, (0.9, 0.6, 1.0, 3.5))
        for item in result["claim_ranges"]:
            if item.get("parent_excluded_smiles"):
                number = numbers[item["claim_id"]]
                doc.add_paragraph(f"权利要求 {number} 相对本版直接母项排除的结构")
                for smiles in item["parent_excluded_smiles"]:
                    doc.add_paragraph(smiles)


def add_reference(doc, ref, stage):
    source = f"{ref['title']} · {ref['label']} · 第 {ref['page']} 页"
    if ref.get("text_source") == "ocr":
        source += " · OCR 摘录，需回查原件"
    elif ref.get("text_source") == "llm_ocr":
        source += " · AI 原页精读，需回查原件"
    if stage < 2 or not ref.get("document_id"):
        doc.add_paragraph(f"{source} · {ref['id']}")
        return
    role = {"case": "参考案例（写法与拓展思路）", "support": "本案支持（本次拓展依据）"}[ref["kind"]]
    doc.add_paragraph(f"{role} · {source}")
    doc.add_paragraph(f"证据编号 {ref['id']} · 工作台版本记录可打开原件")


def add_prior_review(doc, rules, result, review_note, *, revision=None, comparison=None):
    numbers = {claim["id"]: number for number, claim in enumerate(rules["claims"], 1)}
    before = {(row["claim_id"], row["document_id"]): row for row in rules.get("prior_review", {}).get("before", [])}
    doc.add_heading("指定现有技术对照", level=1)
    previous_label = "改前"
    if revision and "restored_from" in revision:
        previous_label = "历史依据"
        change = "本次结构变化见上方与改前版本的对照。" if comparison else "本次与改前版本的结构对照待核对。"
        doc.add_paragraph(f"历史对照依据版本 {revision.get('prior_before_id') or '待核对'}。"
                          f"历史命中沿用原修订记录。{change}")
    doc.add_paragraph("以下为已录入具体结构的核对结果。通式范围、文字披露、立体信息及新颖性由 IP 复核。")
    for row in result.get("prior_comparison", []):
        previous = before.get((row["claim_id"], row["document_id"]))
        current_matches = row["matches"]
        number = numbers[row["claim_id"]]
        doc.add_heading(f"权利要求 {number} 与 {row['title']}", level=2)
        metadata = " · ".join(value for value in (row.get("publication"), row.get("published")) if value)
        if metadata:
            doc.add_paragraph(metadata)
        old_count = f"{previous_label} {len(previous['matches'])} 条命中，" if previous else ""
        doc.add_paragraph(f"{old_count}本版 {len(current_matches)} 条明确结构命中。")
        hits = {}
        for label, snapshot in ((previous_label, previous), ("本版", row)):
            if snapshot:
                for hit in snapshot["matches"]:
                    item = hits.setdefault(hit["evidence_id"], {"hit": hit, "stages": []})
                    item["stages"].append(label)
        for item in hits.values():
            hit = item["hit"]
            stages = "、".join(item["stages"])
            doc.add_paragraph(f"{stages}命中 · {hit['label']} · 原件第 {hit['page']} 页 · {hit['smiles']}")
            doc.add_paragraph(f"证据编号 {hit['evidence_id']}")
        for hit in row.get("stereo_review", []):
            doc.add_paragraph(f"构型待复核 · {hit['label']} · 原件第 {hit['page']} 页 · {hit['smiles']}")
        for reason in row.get("review_reasons", []):
            doc.add_paragraph(reason)
    if review_note:
        doc.add_heading("版本确认说明", level=1)
        doc.add_paragraph(review_note)


def draft_docx(project, revision, rules, result, refs, *, comparison=None, review_note="", draw=add_structure_image):
    doc = Document()
    stage1 = revision["stage"] == 1
    configure_draft_styles(doc)
    if stage1:
        section = doc.sections[0]
        section.page_width, section.page_height = Inches(8.27), Inches(11.69)
        section.top_margin = section.bottom_margin = Inches(0.88)
        section.left_margin = section.right_margin = Inches(1.03)
        page_number = section.footer.paragraphs[0]
        page_number.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = page_number.add_run("1")
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), "PAGE")
        field.append(run._r)
        page_number._p.append(field)
    else:
        doc.sections[0].top_margin = Inches(0.72)
        doc.sections[0].bottom_margin = Inches(0.7)
    title = {1: "基础马库什权利要求草稿", 2: "分层马库什权利要求草稿", 3: "现有技术对照修订权利要求草稿"}
    if stage1:
        doc.core_properties.title = title[1]
        heading = doc.add_heading("权 利 要 求 书", 0)
        heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
        heading.paragraph_format.keep_with_next = True
        check = WordCheck(draw)
        try:
            from .fragment_layout import append_definitions, append_fragments
            prefix, content = add_stage1_document(doc, revision, rules, result, check.draw)
            supplement = append_definitions(doc, check.draw, content.get("definition_graphics", ()))
            supplement.extend(append_fragments(doc, check.draw, revision.get("fragment_selection", ((), ()))))
        except DrawingIntegrityError:
            raise
        except ValueError as error:
            raise DraftRenderingError(str(error)) from error
    else:
        doc.add_heading(title[revision["stage"]], 0)
        doc.add_paragraph(project["name"])
        add_layered_document(doc, revision, rules, result, comparison, refs, draw)
        if rules.get('reason'):
            doc.add_heading('本版修改理由', level=1)
            doc.add_paragraph(rules['reason'])
        if refs:
            doc.add_heading("引用与支持依据", level=1)
            for ref in refs:
                add_reference(doc, ref, revision["stage"])
        if result.get("prior_comparison"):
            add_prior_review(doc, rules, result, review_note, revision=revision, comparison=comparison)
    if stage1 and doc.element.body[-2].tag == qn("w:tbl"):
        # Word keeps a terminal paragraph after the last table even when it
        # has no authored text. Size it explicitly so it can fit on the page.
        tail = doc.add_paragraph()
        tail.paragraph_format.space_before = Pt(0)
        tail.paragraph_format.space_after = Pt(0)
        tail.paragraph_format.line_spacing = Pt(1)
        tail.add_run().font.size = Pt(1)
    try:
        if not stage1:
            return save_checked(doc)
        out = io.BytesIO()
        doc.save(out)
        check.verify(out.getvalue(), prefix, content["body"], supplement)
        return out.getvalue()
    except ValueError as error:
        raise DrawingIntegrityError(str(error)) from error

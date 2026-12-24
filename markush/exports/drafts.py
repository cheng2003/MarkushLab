"""Assemble claims and render the checked system draft, layered draft or prior-art comparison."""
import io
import re
from collections import Counter, defaultdict
from itertools import groupby

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from PIL import Image, ImageChops, ImageDraw, ImageFont
from rdkit import Chem
from rdkit.Chem.Draw import rdMolDraw2D

from .cdx_audit import DraftRenderingError, DrawingIntegrityError
from markush.chemistry import (DIRECT_BONDS, LINKED_R_VALUE, atom_variable_count, core_site_labels, direct_bond_type,
                        draw_substituent, draw_variable_labels, ring_label_boxes, ring_labels,
                        fragment_endpoint_order, is_atom_variable, labels, linked_r_layout, linked_r_outer_bonds, molecule,
                        split_linked_r_values, validate_linked_r_values)
from markush.substituents.fragments.split import prune_group_sub_definitions, sub_definition_option_matches
from markush.formulas.names import naming_issues
from markush.linked_r_batch import chain_sites, linked_r_chain, linked_r_graph
from markush.substituents.review.partial_evidence import read_partial_evidence
from markush.claims.clauses import ApplicabilityLimit, clause_limits, inherited_restrictions, vacancy_requirements
from markush.claims.subdefinitions import read_manual_definitions
from .claim_readback import WordCheck
from markush.claims.text_audit import (APPLICABILITY_INTRO, CHOICE_INTRO, COMBINATION_LIMIT_INTRO, PAIR_CONNECTIONS,
                          SHARED_SUFFIX, VACANCY_RULE, audit_formula_text, read_combination_limits,
                          read_site_terms, read_vacancy_rules, rendered_digest)
from markush.claims.upper_layering import option_values
from markush.work import groups_for_claim
# Keep the original import surface for route handlers and readers of older drafts.
from markush.claims.outline import allowed_combinations, claim_content, stage1_draft, structure_references
from .styles import (BODY_VARIABLE_TOKEN, CARBON_RANGE_TOKEN, WORD_FONT_SIZE, _add_formatted_runs,
                          add_word_text, configure_draft_styles, draft_word_variables, word_variable_pattern)
from markush.substituents.notation import (
    SHORT_ACYCLIC_NAMES, SHORT_DIVALENT_NAMES, SUBSTITUENT_NAMES, _SHORT_ACYCLIC_TEMPLATES,
    _SHORT_SYMMETRIC_DIVALENT_TEMPLATES, _canonical_fragment_key, _direction_note, _linked_figure_order,
    fragment_definitions, fragment_sites, short_divalent_name, short_substituent_name,
)
from .definitions import (
    FRAGMENT_REFERENCE, _peeled_sub_paragraphs, _preferred_l3_sentence, _site_definition_entries,
    _unknown_references, claim_display_parts, combination_definition, combination_limit_content,
    factor_stage1_combinations, linked_formula_content, nested_definition_paragraphs, restriction_sentence,
    site_definition_paragraphs, stage1_formula_content, stage1_term, upper_definition_paragraphs,
)
from . import figures as _figures
from .figures import (
    FRAGMENT_DRAWING_SIZES, FragmentNeedsRow, _FRAGMENT_DPI, _FRAGMENT_SCALE, _draw_ring_labels,
    _draw_structure, _fixed_fragment, _fragment_canvas, _ring_font, add_claim_definition,
    add_fixed_structures, add_formula_figure, add_fragment_figures, add_structure_image, add_table_row,
    claim_fragment_size, claim_fragment_size_class, fragment_bond_points, fragment_inches, structure_table,
    text_table,
)


def render_structure_png(mol, width, height, *, monochrome=False, x_sites=0, substituent=False,
                         inline_fragment=False, legend="", atom_pixels=None):
    # The public entry accepts drawing overrides used by older clients to verify failed renders.
    return _figures.render_structure_png(
        mol, width, height, monochrome=monochrome, x_sites=x_sites, substituent=substituent,
        inline_fragment=inline_fragment, legend=legend, atom_pixels=atom_pixels, draw_structure=_draw_structure,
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


def stage1_claim_body(rules, draft, inherit=False, *, upper=(), generalization=None, patent_guidance=None,
                      include_scope=False):
    references = draft["structures"]
    gen_by_group = {grp["group"]: grp for grp in (generalization or {}).get("groups", ())}
    plans_by_group = defaultdict(dict)
    for plan in (patent_guidance or {}).get("site_plans", ()):
        if plan.get("group") and plan.get("site") is not None:
            plans_by_group[plan["group"]][plan["site"]] = plan
    fragment_labels = {}
    audit_labels = {}
    mappings = []
    inputs = []
    body = []
    formulas_to_check = []
    matched_formulas = []
    fragment_inputs = defaultdict(dict)
    occurrence_inputs = defaultdict(dict)
    group_labels = {g["name"]: core_site_labels(g["core"]) for g in rules["groups"]}
    linked_figures = set()
    sub_figure_meta = {}
    active_sub_definitions = []
    issues = [item["reason"] for item in naming_issues(rules)]
    scope_definitions = []
    finite_draft = rules.get("stage") == 1 and not (inherit or generalization or upper or patent_guidance)
    write_limits = finite_draft and rules.get("write_combination_limits")
    restricted = inherited_restrictions(rules["claims"])

    def collect_scope(claim, group, paragraphs, combinations, definitions=(), errors=(), limits=None, conditions=(),
                      applicability_review=None, children=()):
        if include_scope:
            # Each occurrence has its own terms, even for two claims sharing a formula.
            exact_children = len(children) == len(definitions) and all(
                not item.get("category_max") and sub_definition_option_matches(item, option, fragment["smiles"])
                for item in children for option in item["options"] for fragment in option["fragments"]
            )
            scope_definitions.append({
                "claim_id": claim["id"],
                "parent": claim.get("parent"),
                "name": group["name"],
                "core": group["core"],
                "x_sites": atom_variable_count(group),
                "atom_choices": group.get("atom_choices"),
                "terms": sorted({term for paragraph in paragraphs for term in paragraph.get("scope_terms", ())}),
                "witness_candidates": combinations,
                "combination_limits": limits,
                "conditions": conditions,
                "applicability_review": applicability_review,
                "open_text": bool(claim.get("text")) or inherit,
                "children": children,
                "partial": bool(not exact_children or errors or generalization),
            })

    def append_definitions(paragraphs, claim_id, name):
        for paragraph in paragraphs:
            paragraph.pop("scope_terms", None)
            paragraph.setdefault("fragment_edit", {"group": name})
            paragraph["claim_id"] = claim_id
            body.append({"kind": "text", **paragraph})

    def append_scope_and_definitions(claim, group, core, layout, paragraphs, combinations, definitions, errors):
        limits = None
        applicability_review = None
        children = []
        extra, conditions = [], []
        if finite_draft and not errors:
            try:
                def short_name(value, count):
                    if count == 1:
                        return short_substituent_name(value)
                    if count == 2:
                        return short_divalent_name(value)

                emitted = read_site_terms(paragraphs, core, layout, fragment_labels, short_name)
                if emitted != {part for combo in combinations for part in combo}:
                    raise ValueError("组合限定引用了正文未完整列出的取值。")
                explicit = group["name"] in restricted[claim["id"]]
                try:
                    whole, local = clause_limits(group, combinations, explicit=explicit, write_all=write_limits)
                except ApplicabilityLimit as reason:
                    # Keep the user's combinations. Only the necessary chemical
                    # conditions can be stated until the full scope is checked.
                    whole, local = False, []
                    applicability_review = str(reason)
                    anchors = vacancy_requirements(group, emitted)
                    names = core_site_labels(core)
                    extra = [{"text": f"当{names.get(r, f'R{r}')}不存在时，X{x}须为N。", "role":"limit"}
                             for r, x in anchors.items() if x is not None]
                    labels_here = "、".join(names.get(r, f"R{r}") for r in anchors)
                    extra.append({"text": f"对于{labels_here}，{VACANCY_RULE}", "role":"limit"})
                    read_vacancy_rules(extra, anchors, names)
                if whole:
                    lines, options = combination_limit_content(combinations, core, layout, fragment_labels, linked_figures)
                    limits = read_combination_limits(lines, options, combinations, core=core, figures=fragment_labels)
                    extra.extend(lines)
                for projection in local:
                    subset = {part for row in projection for part in row}
                    lines, options = combination_limit_content(projection, core, layout, fragment_labels,
                                                              linked_figures, local=subset != emitted)
                    conditions.append(read_combination_limits(lines, options, projection, local=subset != emitted,
                                                              core=core, figures=fragment_labels))
                    extra.extend(lines)
                # Keep the original whole-row limits in a review draft even if a split fails readback.
                children = read_manual_definitions(paragraphs, definitions, core, fragment_labels,
                                                   short_substituent_name)
            except ValueError as error:
                errors = (*errors, str(error))
                formula_label = references[group["name"]]["label"]
                issues.append(f"权利要求 {number} · {formula_label} · {error}")
        collect_scope(claim, group, paragraphs, combinations, definitions, errors, limits, conditions,
                      applicability_review, children)
        for paragraph in extra:
            paragraph["fragment_edit"] = {"group": group["name"], "read_only": True}
        append_definitions([*paragraphs, *extra], claim["id"], group["name"])

    def definitions_for(group, name, reference, claim):
        if claim.get("parent"):
            return []
        upper_for_group = [item for item in upper if item["group"] == name]
        upper_sites = {item["site"] for item in upper_for_group}
        if any(item.get("parent_id") for item in group.get("sub_definitions", ())):
            group = dict(group)
            prune_group_sub_definitions(group)
        manual_for_group = [item for item in group.get("sub_definitions", []) if item["site"] not in upper_sites]
        combined = [*upper_for_group, *manual_for_group]
        by_id = {item.get("id"): item for item in combined}
        for defn in combined:
            variables = defn.get("variables", [f"R{defn['site']}a"])
            parent = by_id.get(defn.get("parent_id")) if defn.get("parent_id") else None
            meta_base = {
                "sub_definition_id": defn.get("id"),
                "sub_group": name,
                "sub_site": defn["site"],
                "sub_variables": variables,
                "sub_manual": defn.get("source") == "manual",
            }
            if parent:
                meta_base["sub_parent_variable"] = parent["variables"][defn["parent_index"]]
            sub_figure_meta[defn["figure"]] = {**meta_base, "sub_role": "template"}
            for option in defn["options"]:
                ids = [identifier for frag in option["fragments"] for identifier in frag.get("input_ids", [])]
                for identifier in ids:
                    fragment_inputs[defn["figure"]][identifier] = None
                    occurrence_inputs[claim["id"], name, defn.get("id"), None, defn["figure"]][identifier] = None
                for value in option_values(option):
                    if value:
                        sub_figure_meta.setdefault(value, {**meta_base, "sub_role": "value"})
                        for identifier in ids:
                            fragment_inputs[value][identifier] = None
                            occurrence_inputs[claim["id"], name, defn.get("id"), None, value][identifier] = None
            if defn.get("source") == "manual" and defn.get("id"):
                site_names = core_site_labels(group["core"])
                active_sub_definitions.append({
                    "id": defn["id"],
                    "group": name,
                    "formula_label": reference["label"],
                    "site": defn["site"],
                    "site_label": (parent["variables"][defn["parent_index"]] if parent
                                   else site_names.get(defn["site"], f"R{defn['site']}")),
                    "parent_id": defn.get("parent_id"),
                    "variables": variables,
                    "figure": defn["figure"],
                    "matched_count": sum(len(option["fragments"]) for option in defn["options"]),
                    "display_mode": defn.get("display_mode", "independent"),
                })
        return combined
    for claim, content in zip(rules["claims"], draft["claims"]):
        groups = {group["name"]: group for group in groups_for_claim(rules, claim)}
        number = content["number"]
        formulas, fixed = content["formulas"], content["fixed"]
        if not formulas and not fixed:
            heading = f"{number}. 范围待补充。"
            issues.append(f"权利要求 {number} 没有列出可核对的分子结构。")
        elif len(formulas) == 1 and not fixed:
            label = references[formulas[0]]["label"]
            if claim.get("parent") or inherit:
                salt = "，或其药学上可接受的盐、立体异构体" if inherit and not claim.get("parent") else ""
                heading = f"{number}. {content['subject']}，其结构如{label}所示{salt}。"
            else:
                heading = f"{number}. 一种{label}所示的化合物。"
        else:
            lead = "选自下列任一项" if formulas else "选自下列结构式所示的具体化合物"
            salt = "，或其药学上可接受的盐、立体异构体" if inherit and not claim.get("parent") else ""
            heading = f"{number}. {content['subject']}，{lead}{salt}。"
        body.append({"kind": "text", "text": heading, "role": "claim", "claim_id":claim["id"]})
        for index, name in enumerate(formulas, 1):
            reference = references[name]
            if len(formulas) > 1 or fixed:
                body.append({"kind": "text", "text": f"（{index}）{reference['label']}所示的化合物，", "role": "intro"})
            group = groups[name]
            core = molecule(group["core"])
            site_names = core_site_labels(core) if core is not None else {}
            formula = {"kind": "formula", "group": name, "label": reference["label"], "claim_id":claim["id"],
                       "smiles": group["core"], "x_sites": atom_variable_count(group),
                       "site_labels": {str(site): label for site, label in site_names.items()}}
            body.append(formula)
            if group.get("attachment"):
                from markush.formulas.variable_attachment import validate_case
                validate_case(group)
                ref = group["attachment"]
                moved_names = list(dict.fromkeys(site_names[e["site"]] for e in ref["rule"]["ends"]))
                body.append({"kind":"text", "role":"intro",
                             "text":f"在{reference['label']}中，{'、'.join(moved_names)}与骨架的连接位置以该式所示为准。"})
            if unknown := _unknown_references(group, reference):
                issues.append(f"权利要求 {number} · {reference['label']} · 限定组包含通式图未定义的变量 {'、'.join(unknown)}。")
                continue
            if evidence := read_partial_evidence(group):
                issues.append(f"权利要求 {number} · {reference['label']} · {len(evidence)} 条结构的归属待核对。")
                if group.get("combinations") is None:
                    verified = {key: parts for key, parts in group["assignments"].items() if key not in evidence}
                    if not verified:
                        continue
                    group = {**group, "assignments": verified}
            grp_gen = gen_by_group.get(name) if not claim.get("parent") else None
            site_gen = None
            if grp_gen:
                if raw_summary := (grp_gen.get("summary_paragraph") or "").strip():
                    inner = raw_summary.removeprefix("其中，").removesuffix("。")
                    clauses = [part.strip() for part in inner.split("；") if part.strip()]
                    if clauses:
                        body.append({"kind": "text", "text": "其中，", "role": "summary-lead"})
                        for idx, clause in enumerate(clauses):
                            punct = "。" if idx == len(clauses) - 1 else "；"
                            body.append({"kind": "text", "text": f"{clause}{punct}", "role": "summary-item"})
                site_gen = {}
                for var in grp_gen.get("variables", ()):
                    if var.get("site") is not None:
                        site_gen[var["site"]] = var
                    elif var.get("sites"):
                        site_gen[tuple(var["sites"])] = var
            try:
                layout = linked_r_layout(core) if core is not None else {}
            except ValueError as exc:
                issues.append(f"权利要求 {number} · {reference['label']} · {exc}")
                continue
            if layout:
                formula["linked_r"] = True
                edges = linked_r_chain(core)
                formula["linked_chain"] = bool(edges)
                if not edges and linked_r_graph(core):
                    formula["linked_graph"] = True
                formula["linked_sites"] = [site_names.get(int(site[1:]), site) for site in (chain_sites(edges) if edges else layout)]
                combos = list(dict.fromkeys(tuple(sorted(combo)) for combo in allowed_combinations(group)))
                if any(LINKED_R_VALUE.fullmatch(part) for combo in combos for part in combo):
                    definitions = definitions_for(group, name, reference, claim)
                    paragraphs, matches, entries, errors = linked_formula_content(
                        combos, core, layout, fragment_labels, linked_figures,
                        definitions=definitions, group_name=name, site_names=site_names,
                        site_generalization=site_gen, site_plans=plans_by_group.get(name),
                    )
                    if errors:
                        formula["linked_r_pending"] = True
                    append_scope_and_definitions(claim, group, core, layout, paragraphs, list(matches), definitions, errors)
                    mappings.extend((str(number), reference["label"], *entry) for entry in entries)
                    matched_formulas.append((number, reference, group, matches))
                    issues.extend(f"权利要求 {number} · {reference['label']} · {error}" for error in errors)
                    continue
                formula["linked_r_pending"] = True
            fragments, combinations, paragraphs = stage1_formula_content(group, audit_labels)
            definitions = definitions_for(group, name, reference, claim)
            emitted = site_definition_paragraphs(
                combinations, fragment_labels, definitions, site_names=site_names, site_generalization=site_gen,
                site_plans=plans_by_group.get(name),
            )
            append_scope_and_definitions(claim, group, core, layout, emitted, combinations, definitions,
                                         ("linked",) if layout else ())
            formulas_to_check.append((number, reference, group, fragments, combinations, paragraphs))
            mappings.extend((str(number), reference["label"],
                             "、".join(site_names.get(site, f"R{site}") for site in sites),
                             fragment_labels.get(smiles, label), smiles) for smiles, (sites, label) in fragments.items())
        if fixed:
            if formulas:
                body.append({"kind": "text", "text": f"（{len(formulas)+1}）下列结构式所示的具体化合物。", "role": "intro"})
            body.append({"kind": "fixed", "figures": [{"group": name, "label": references[name]["label"],
                                                        "smiles": groups[name]["core"]} for name in fixed]})
            for name in fixed:
                collect_scope(claim, groups[name], (), [()])
        if content["text"]:
            body.append({"kind": "text", "text": content["text"], "role": "plain"})
    def figure_index(labels):
        return {label: {"label": label, "smiles": smiles, "sites": fragment_sites(smiles),
                        "end_order": fragment_endpoint_order(smiles)} for smiles, label in labels.items()}

    figures = figure_index(fragment_labels)
    audit_figures = figure_index(audit_labels)
    for number, reference, group, fragments, combinations, paragraphs in formulas_to_check:
        try:
            if (core := molecule(group["core"])) is not None:
                labels(core, core=True)
            matches = audit_formula_text(reference["sites"], fragments, combinations, paragraphs, audit_figures)
        except ValueError as exc:
            issues.append(f"权利要求 {number} · {reference['label']} · {exc}")
            continue
        matched_formulas.append((number, reference, group, matches))
    fragment_site_names = {}
    for number, reference, group, matches in matched_formulas:
        group_site_names = {str(k): v for k, v in core_site_labels(group["core"]).items()}
        assignments = defaultdict(list)
        for identifier, combo in group["assignments"].items():
            key = tuple(sorted(combo))
            if key in matches:
                assignments[key].append(identifier)
                for part in combo:
                    value = match[2] if (match := LINKED_R_VALUE.fullmatch(part)) else part
                    fragment_inputs[value][identifier] = None
                    linked_site = int(match[1][1:]) if match else None
                    claim_id = rules["claims"][number - 1]["id"]
                    occurrence_inputs[claim_id, group["name"], None, linked_site, value][identifier] = None
                    if group_site_names and value not in fragment_site_names:
                        fragment_site_names[value] = group_site_names
        by_clause = defaultdict(list)
        for combo, clause in matches.items():
            by_clause[clause].extend(assignments.get(combo, ()))
        inputs.extend((str(number), reference["label"], clause, "、".join(identifiers))
                      for clause, identifiers in by_clause.items() if identifiers)
    for figure in figures.values():
        if figure["smiles"] in linked_figures:
            figure["linked_value"] = True
        if meta := sub_figure_meta.get(figure["smiles"]):
            figure.update(meta)
        if names := fragment_site_names.get(figure["smiles"]):
            figure["site_labels"] = names
        figure["input_ids"] = list(fragment_inputs[figure["smiles"]])
        figure["size"] = claim_fragment_size_class(molecule(figure["smiles"]), figure["sites"])
    def occurrence(block, smiles):
        location = block["fragment_edit"]
        name = location["group"]
        key = (block["claim_id"], name, location.get("split_id"), location.get("linked_site"), smiles)
        return {"site_labels": group_labels[name], "input_ids": list(occurrence_inputs.get(key, ()))}

    for block in body:
        if tf_map := block.get("text_fragments"):
            for entry in tf_map.values():
                entry.update(occurrence(block, entry["smiles"]))
        if block.get("role") in {"limit", "choice", "choice-heading", "subchoice"}:
            text = block["text"]
            references_in_text = [label for sequence in FRAGMENT_REFERENCE.findall(text)
                                  for label in re.split("[、或]", sequence)]
            if not references_in_text:
                continue
            parts = claim_display_parts(text, figures)
            structures = [entry for part in parts for entry in part.get("structures", ())]
            displayed_text = "".join(part["text"] if "text" in part else
                                     "".join(entry["label"] + entry["separator"] for entry in part["structures"])
                                     for part in parts)
            if displayed_text != text or [entry["label"] for entry in structures] != references_in_text:
                issues.append(f"正文中 {references_in_text[0]} 所在限定的片段插图或顺序与文字不一致。")
            else:
                block["display_parts"] = parts
                if "fragment_edit" in block:
                    block["fragment_sources"] = {
                        label: occurrence(block, figures[label]["smiles"]) for label in references_in_text
                    }
    result = {"body": body, "fragments": list(figures.values()), "mappings": mappings, "inputs": inputs,
              "sub_definitions": active_sub_definitions, "text_audit": {"ok": not issues, "issues": issues}}
    if include_scope:
        result["scope_definitions"] = scope_definitions
    return result


def add_stage1_claims(doc, draft, content, draw, dedupe=False):
    figures = {figure["label"]: figure for figure in content["fragments"]}
    variable_pattern = draft_word_variables(draft, figures.values(), content.get("body", ()))
    drawn = set()
    for block in content["body"]:
        if block["kind"] == "formula":
            if dedupe and block["label"] in drawn:
                continue
            image = add_formula_figure(doc, block["label"], {"core": block["smiles"], "x_sites": block["x_sites"]},
                                       3.7, draw=draw, strict=True)
            drawn.add(block["label"])
            if draw is add_structure_image and len(image._p.xpath(".//w:drawing")) != 1:
                raise DraftRenderingError(f"Word 正文缺少{block['label']}的通式图，无法导出。")
        elif block["kind"] == "fixed":
            groups = [{"name": figure["group"], "core": figure["smiles"]} for figure in block["figures"]]
            table = add_fixed_structures(doc, groups, draft["structures"], draw=draw)
            if draw is add_structure_image and len(table._tbl.xpath(".//w:drawing")) != len(groups):
                raise DraftRenderingError("Word 正文的固定结构图数量不一致，无法导出。")
        else:
            paragraph = add_claim_definition(doc, block, figures, draw, variable_pattern)
            if draw is add_structure_image and block.get("display_parts"):
                output = "".join((node.text or "") if node.tag == qn("w:t") else (node.get("descr") or "")
                                 for node in paragraph._p.xpath(".//w:t | .//wp:docPr"))
                if output != block["text"]:
                    raise DraftRenderingError("Word 正文的片段图或排列未通过核对，无法导出。")
            if block["role"] in {"claim", "intro", "choice-heading", "notation", "draft-note", "summary-lead"}:
                paragraph.paragraph_format.keep_with_next = True


def upper_draft_docx(project, revision, draft, upper, refs, *, draw=add_structure_image):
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
    if upper.get("model"):
        doc.add_paragraph(f"生成模型 {upper['model']}。")
    elif upper.get("source") == "workbuddy_api":
        doc.add_paragraph("生成方式为 WorkBuddy 企业 Agent。")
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
    guidance = upper.get("patent_guidance") or {}
    if guidance.get("style_notes") or guidance.get("site_plans"):
        doc.add_heading("参考专利写法借鉴", 2)
        for item in guidance.get("style_notes", ()):
            doc.add_paragraph(item["note"])
            for cid in item.get("case_ids", ()):
                if cid in references:
                    add_reference(doc, references[cid], 2)
        for plan in guidance.get("site_plans", ()):
            formula = draft["structures"].get(plan["group"], {}).get("label", plan["group"])
            pref = f"（优选收窄：{'、'.join(plan['preferred_l3'])}）" if plan.get("preferred_l3") else ""
            doc.add_paragraph(f"{formula} {plan['variable']}{pref} · {plan.get('note', '')}")
            for cid in plan.get("case_ids", ()):
                if cid in references:
                    add_reference(doc, references[cid], 2)
    for item in upper["definitions"]:
        formula = draft["structures"][item["group"]]["label"]
        variables = item.get("variables", [f"R{item['site']}a"])
        site_label = f"R{item['site']}"
        pattern = word_variable_pattern([site_label, *variables])
        add_word_text(doc.add_heading(level=2), f"{formula} {site_label}（{'、'.join(variables)}）", pattern)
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
            add_reference(doc, references[identifier], 2)
    cited = {identifier for item in upper["definitions"] for identifier in item["case_ids"] + item.get("support_ids", [])}
    case_links = upper.get("case_claim_links", ())
    pair_ids = {identifier for link in case_links for identifier in link.values()}
    if case_links:
        doc.add_heading("参考专利的母项与从属项", 2)
        for link in case_links:
            parent, child = references[link["parent_id"]], references[link["child_id"]]
            doc.add_paragraph(f"{child['title']} · 母项 {parent['label']}（原件第 {parent['page']} 页）"
                              f" → 从属项 {child['label']}（原件第 {child['page']} 页）")
    other_refs = [ref for ref in refs if ref["id"] not in pair_ids]
    if other_refs and not cited:
        doc.add_heading("检索到的参考页", 2)
        for ref in other_refs:
            add_reference(doc, ref, 2)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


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
    doc.add_paragraph(program + decision)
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
        links, figures = definition_graphics(content, revision["definition_columns"],
                                              revision["fragment_selection"][0])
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
    doc.add_paragraph("IP 已确认版本" if revision["reviewed_at"] else "供 IP 审阅的待确认版本")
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
    application = rules.get("layering_application")
    if application:
        site = f" · {application['site']}" if application.get("site") else ""
        doc.add_paragraph(f"采纳建议 {application['opinion_id']}")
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


def add_prior_review(doc, rules, result, review_note):
    numbers = {claim["id"]: number for number, claim in enumerate(rules["claims"], 1)}
    before = {(row["claim_id"], row["document_id"]): row for row in rules.get("prior_review", {}).get("before", [])}
    doc.add_heading("指定现有技术对照", level=1)
    doc.add_paragraph("以下为已录入具体结构的核对结果。通式范围、文字披露、立体信息及新颖性由 IP 复核。")
    for row in result.get("prior_comparison", []):
        previous = before.get((row["claim_id"], row["document_id"]))
        current_matches = row["matches"]
        number = numbers[row["claim_id"]]
        doc.add_heading(f"权利要求 {number} 与 {row['title']}", level=2)
        metadata = " · ".join(value for value in (row.get("publication"), row.get("published")) if value)
        if metadata:
            doc.add_paragraph(metadata)
        old_count = f"改前 {len(previous['matches'])} 条命中，" if previous else ""
        doc.add_paragraph(f"{old_count}本版 {len(current_matches)} 条明确结构命中。")
        hits = {}
        for label, snapshot in (("改前", previous), ("本版", row)):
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
        doc.add_heading("IP 复核记录", level=1)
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
            add_prior_review(doc, rules, result, review_note)
    if stage1 and doc.element.body[-2].tag == qn("w:tbl"):
        # Word keeps a terminal paragraph after the last table even when it
        # has no authored text. Size it explicitly so it can fit on the page.
        tail = doc.add_paragraph()
        tail.paragraph_format.space_before = Pt(0)
        tail.paragraph_format.space_after = Pt(0)
        tail.paragraph_format.line_spacing = Pt(1)
        tail.add_run().font.size = Pt(1)
    out = io.BytesIO()
    doc.save(out)
    if stage1:
        try:
            check.verify(out.getvalue(), prefix, content["body"], supplement)
        except ValueError as error:
            raise DrawingIntegrityError(str(error)) from error
    return out.getvalue()

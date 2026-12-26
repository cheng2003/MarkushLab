"""Deterministic RDKit upper-generalization (L4 -> L3/L2) rule engine.

Implements the four-layer patent substituent generalization rules loaded from
``markush/assets/generalization_rules.json`` (with optional user overrides):
- L1: Top-level summary definition ("其中，...") for IP review
- L2: Chemical categories (halogen, alkyl, cycloalkyl, heterocycle, heteroaryl, ...)
- L3: Ranged/tiered categories strictly supported by observed L4 fragments
- L4: Verified concrete fragments extracted in Stage 1

Key invariants:
- ``l3_without_support`` (categories with zero observed support) are NEVER emitted in draft text.
- ``suggest`` (common members for reference) are NEVER emitted in draft text.
- Ring categories pick a SINGLE tier per variable based on the maximum ring-system atom count.
- Fused heteroaryls prioritize ``heteroaryl`` over ``carboaryl``.
- Direction-sensitive groups (sulfonyl via S, amido via N, acyl via carbonyl C, sulfoximine)
  are strictly distinguished; non-default-table groups are flagged for human confirmation.
- Divalent/bridging groups use "亚" nomenclature (C1-C6亚烷基, 4-7元亚杂环基, C6-C10亚芳基, ...).
- Deuterated alkyls are expressed via optional-deuteration sentence phrasing rather than a
  standalone L3 category.
- Nested substitution permissions ("所述 ... 任选地被 Rxa 取代") are preserved.
"""

from collections import Counter, defaultdict
import re

from rdkit import Chem

from markush.chemistry import (
    LINKED_R_VALUE,
    core_site_labels,
    is_atom_variable,
    molecule,
)
from markush.chem.branches import HYDROGEN, UPPER_PORT, join_branch, normalized_fragment
from .generalization_rules import (
    DEFAULT_COMPILED, DEFAULT_RULES_PATH as DEFAULT_RULES_PATH,
    L2_CATALOG as L2_CATALOG, L3_RULES as L3_RULES, _compile_rule_set,
    default_rule_config as default_rule_config, load_rule_config as load_rule_config,
    save_rule_config as save_rule_config, validate_rule_config as validate_rule_config,
)
from .fragment_classification import (
    HALOGENS as HALOGENS, HALOGEN_NAMES as HALOGEN_NAMES,
    HETERO_ELEMENT_NAMES as HETERO_ELEMENT_NAMES, HETERO_ELEMENT_ZH as HETERO_ELEMENT_ZH,
    _connected_ring_systems as _connected_ring_systems,
    _is_terminal_double_oxygen as _is_terminal_double_oxygen,
    _parse_fragment as _parse_fragment,
    _strip_regular_hydrogens as _strip_regular_hydrogens,
    _tier_for, classify_fragment,
)


CONNECTION_MODE_LABELS = {
    "ring_C": "环碳直接连接",
    "ring_N": "环氮直接连接",
    "ring_hetero": "环杂原子直接连接",
    "linker_ring": "经非环链连接环系",
    "acyclic_C": "非环碳连接",
    "O": "氧原子连接",
    "N": "氮原子连接",
    "S": "硫原子连接",
    "halogen": "卤素直接连接",
    "cyano": "氰基连接",
    "acyl": "羰基碳连接",
    "other": "其他连接方式",
}

DRAFT_REVIEW_MARKER = (
    "〔待审核草案——以下“其中”段上位定义为基于上位概括规则库自动起草，未经 IP 定稿确认；定稿后删除本标注〕。"
)


def _fragment_sites(smiles):
    return tuple(sorted({int(site) for site in re.findall(r"\[(?:\d+)?\*:(\d+)\]", smiles or "")}))


def _format_heteroatom_note(rows):
    stats = [row.get("heteroatoms") for row in rows if row.get("heteroatoms")]
    if not stats:
        return ""
    counts = sorted({item["count"] for item in stats})
    elements = sorted({elem for item in stats for elem in item["elements"]})
    if not elements:
        return ""
    if len(counts) == 1:
        count_text = str(counts[0])
    elif len(counts) == 2 and counts[1] == counts[0] + 1:
        count_text = f"{counts[0]}或{counts[1]}"
    else:
        count_text = f"{counts[0]}至{counts[-1]}"
    if len(elements) == 1 and elements[0] in {"N", "O", "S"}:
        zh = {"N": "氮", "O": "氧", "S": "硫"}[elements[0]]
        return f"含{count_text}个环{zh}原子"
    return f"含{count_text}个选自{'、'.join(elements)}的环杂原子"


def _alternatives(items):
    items = list(items)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return "、".join(items[:-1]) + "或" + items[-1]


def _format_l3_sentence(variable_label, categories, *, has_h=False, has_bond=False, has_absent=False,
                        independent=False, verb_prefix="在一些实施方案中，"):
    names = [cat["name"] for cat in categories]
    if has_bond:
        names.insert(0, "单键")
    if has_h:
        names.append("H")
    if has_absent and not names:
        return f"{verb_prefix}{variable_label}不存在。"
    if not names:
        return ""

    adv = "独立地" if independent and len(names) > 1 else ""
    verb = f"{adv}选自" if len(names) > 1 else "为"
    body = f"{variable_label}{verb}{_alternatives(names)}"

    perm_groups = defaultdict(list)
    deuterated_names = []
    for cat in categories:
        if cat.get("deuterated"):
            deuterated_names.append(cat["name"])
        subs = tuple(cat.get("substituted_by") or ())
        if subs:
            perm_groups[subs].append(cat["name"])

    clauses = []
    if deuterated_names:
        target = "和".join(deuterated_names) if len(deuterated_names) <= 2 else (
            "、".join(deuterated_names[:-1]) + "和" + deuterated_names[-1]
        )
        clauses.append(f"所述{target}任选地被1个或多个D取代")
    for subs, cat_names in perm_groups.items():
        if len(cat_names) == 1:
            target = f"所述{cat_names[0]}"
            each = ""
        elif len(cat_names) == 2:
            target = f"所述{cat_names[0]}和{cat_names[1]}"
            each = "各自独立地"
        else:
            target = "所述" + "、".join(cat_names[:-1]) + "和" + cat_names[-1]
            each = "各自独立地"
        sub_text = _alternatives(subs)
        clauses.append(f"{target}{each}任选地被{sub_text}取代")

    if clauses:
        body += "，" + "；".join(clauses)
    return f"{verb_prefix}{body}。" if verb_prefix else body


def generalize_variable(variable_label, items, *, independent=False, rule_set=None, split_by_mode=False):
    """Generalize a list of fragment entries for one variable (R site, bridged site, or sub-variable)."""
    rs = rule_set or DEFAULT_COMPILED
    l3_by_id = rs["l3_by_id"]

    classified = []
    has_h = False
    has_bond = False
    has_absent = False
    seen_original = set()

    for entry in items:
        original = entry["smiles"]
        if original in seen_original:
            continue
        seen_original.add(original)
        target_smiles = entry.get("classify_smiles") or original
        info = classify_fragment(target_smiles, rule_set=rs)
        if info["kind"] == "hydrogen":
            has_h = True
            continue
        if info["kind"] == "bond":
            has_bond = True
            continue
        if info["kind"] == "absent":
            has_absent = True
            continue
        classified.append({
            **info,
            "original_smiles": original,
            "classify_smiles": target_smiles,
            "substituted_by": list(entry.get("substituted_by") or ()),
            "input_ids": list(entry.get("input_ids") or ()),
            "_entry": entry,
        })

    # Apply single-tier rule per ring family (separating monovalent vs divalent if ever mixed).
    family_max = {}
    for row in classified:
        family = row.get("family")
        if family and row.get("covered") and row.get("measure") is not None:
            key = (family, bool(row.get("divalent")))
            family_max[key] = max(family_max.get(key, 0), row["measure"])

    family_tier = {key: _tier_for(key[0], maximum, rs) for key, maximum in family_max.items()}

    buckets = defaultdict(list)
    uncovered = []
    for row in classified:
        if not row["covered"]:
            uncovered.append({
                "smiles": row["original_smiles"],
                "classify_smiles": row["classify_smiles"],
                "reason": row["reason"],
                "special_group": row.get("special_group"),
                "input_ids": row["input_ids"],
            })
            continue
        is_div = bool(row.get("divalent"))
        effective_l3 = family_tier.get((row.get("family"), is_div)) if row.get("family") else row["l3"]
        if not effective_l3 or effective_l3 not in l3_by_id:
            uncovered.append({
                "smiles": row["original_smiles"],
                "classify_smiles": row["classify_smiles"],
                "reason": row["reason"] or "超出默认分档范围，需人工确认。",
                "special_group": row.get("special_group"),
                "input_ids": row["input_ids"],
            })
            continue
        buckets[(effective_l3, is_div)].append(row)

    l3_categories = []
    for (rule_id, is_div), rows in sorted(buckets.items(), key=lambda item: (l3_by_id[item[0][0]]["order"], item[0])):
        rule = l3_by_id[rule_id]
        display_name = rule["divalent_name"] if (is_div and rule.get("divalent_name")) else rule["name"]
        subs = []
        for row in rows:
            for name in row["substituted_by"]:
                if name not in subs:
                    subs.append(name)
        measures = [row["measure"] for row in rows if row.get("measure") is not None]
        l3_categories.append({
            "id": f"{rule_id}_divalent" if is_div else rule_id,
            "base_rule_id": rule_id,
            "l2": rule["l2"],
            "name": display_name,
            "divalent": is_div,
            "matched_count": len(rows),
            "matched_smiles": [row["original_smiles"] for row in rows],
            "max_measure": max(measures) if measures else None,
            "measure_unit": rows[0].get("measure_unit") if rows else None,
            "heteroatom_note": _format_heteroatom_note(rows),
            "substituted_by": subs if rule.get("substitutable") else [],
            "deuterated": any(row.get("deuterated") for row in rows),
            "suggest": list(rule["suggest"]),
        })

    non_h_total = len(classified)
    covered_count = non_h_total - len(uncovered)
    coverage_pct = round(100.0 * covered_count / non_h_total, 1) if non_h_total else 100.0

    # Split-variable signal: top1 attachment mode share < 50% with >= 2 distinct attachment modes.
    split_signal = None
    split_clauses = []
    if non_h_total >= 3:
        modes = Counter(row.get("connection_mode", "other") for row in classified)
        if len(modes) >= 2:
            top_mode, top_count = modes.most_common(1)[0]
            top_share = top_count / non_h_total
            if top_share < 0.5:
                breakdown = "、".join(
                    f"{CONNECTION_MODE_LABELS.get(mode, mode)}({count})"
                    for mode, count in modes.most_common()
                )
                mode_groups = []
                for idx, (mode, count) in enumerate(modes.most_common()):
                    mode_rows = [row for row in classified if row.get("connection_mode", "other") == mode]
                    mode_items = [row["_entry"] for row in mode_rows]
                    sub_gen = generalize_variable(variable_label, mode_items, rule_set=rs, split_by_mode=False)
                    mode_cats = [cat["name"] for cat in sub_gen["l3_categories"]]
                    mode_label = CONNECTION_MODE_LABELS.get(mode, mode)
                    mode_groups.append({
                        "mode": mode,
                        "label": mode_label,
                        "count": count,
                        "l3_names": mode_cats,
                    })
                    if split_by_mode and sub_gen["l3_categories"]:
                        lead = "在一些实施方案中，" if idx == 0 else "在另一些实施方案中，"
                        clause_body = _format_l3_sentence(
                            variable_label, sub_gen["l3_categories"],
                            has_h=(has_h and idx == 0), verb_prefix="",
                        )
                        split_clauses.append({
                            "mode": mode,
                            "label": mode_label,
                            "sentence": f"{lead}当{variable_label}经{mode_label}时，{clause_body}。",
                        })
                split_signal = {
                    "top1_mode": top_mode,
                    "top1_share": round(top_share * 100, 1),
                    "modes": dict(modes),
                    "groups": mode_groups,
                    "active": bool(split_by_mode and split_clauses),
                    "message": (
                        f"{variable_label} 连接方式分散（最大组占比 {round(top_share * 100, 1)}% < 50%）："
                        f"{breakdown}。建议按连接方式拆变量或分句定义。"
                    ),
                }

    supported_base_ids = {cat["base_rule_id"] for cat in l3_categories}
    supported_families = {key[0] for key in family_tier}
    l3_without_support = []
    seen_families = set()
    for rule_id, rule in l3_by_id.items():
        if rule_id in supported_base_ids:
            continue
        family = rule.get("family")
        if family:
            if family in supported_families or family in seen_families:
                continue
            seen_families.add(family)
        l3_without_support.append({"id": rule_id, "name": rule["name"]})

    l3_sentence = _format_l3_sentence(
        variable_label, l3_categories, has_h=has_h, has_bond=has_bond,
        has_absent=has_absent, independent=independent, verb_prefix="在一些实施方案中，",
    )
    l1_clause = _format_l3_sentence(
        variable_label, l3_categories, has_h=has_h, has_bond=has_bond,
        has_absent=has_absent, independent=independent, verb_prefix="",
    )

    return {
        "variable": variable_label,
        "total_count": non_h_total,
        "covered_count": covered_count,
        "coverage_pct": coverage_pct,
        "has_h": has_h,
        "has_bond": has_bond,
        "has_absent": has_absent,
        "l3_categories": l3_categories,
        "uncovered": uncovered,
        "l3_without_support": [item["name"] for item in l3_without_support],
        "l3_without_support_count": len(l3_without_support),
        "split_signal": split_signal,
        "split_clauses": split_clauses,
        "l3_sentence": l3_sentence,
        "l1_clause": l1_clause,
    }


def _base_scaffold_smiles(definition):
    scaffold = definition.get("scaffold")
    if not scaffold:
        return None
    mol = molecule(scaffold)
    if mol is None:
        return None
    sub_ports = sorted({
        atom.GetAtomMapNum()
        for atom in mol.GetAtoms()
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() >= UPPER_PORT
    })
    current = scaffold
    for port in sub_ports:
        h_cap = HYDROGEN.get(port)
        if h_cap is None:
            params = Chem.SmilesParserParams()
            params.removeHs = False
            h_cap = Chem.MolFromSmiles(f"[H][*:{port}]", params)
        current = join_branch(molecule(current), h_cap)
        if not current:
            return None
    return current


def generalize_rules(rules, definitions=(), *, rule_config=None, split_variables=()):
    """Run L4 -> L3 generalization across every formula group, X site, R site, bridged site, and nested sub-variable."""
    rs = _compile_rule_set(rule_config) if rule_config is not None else DEFAULT_COMPILED
    split_set = set(split_variables or ())

    group_reports = []
    total_non_h = 0
    total_covered = 0
    total_uncovered = 0
    split_warnings = []

    from .review_policy import option_values
    from markush.substituents.fragments.nested_peeling import peel_variable_hierarchy

    reserved = {label for group in rules.get("groups", ()) for label in core_site_labels(group["core"]).values()}
    reserved.update(name for item in definitions for name in item.get("variables", ()))
    reserved.update(name for group in rules.get("groups", ()) for item in group.get("sub_definitions", ())
                    for name in item.get("variables", ()))
    for group in rules.get("groups", []):
        name = group["name"]
        core = molecule(group["core"])
        site_names = core_site_labels(core) if core is not None else {}
        allowed = group.get("combinations")
        allowed_set = {tuple(sorted(parts)) for parts in allowed} if allowed is not None else None

        x_values = defaultdict(list)
        r_entries = defaultdict(lambda: defaultdict(list))
        bridged_entries = defaultdict(lambda: defaultdict(list))

        for identifier, combo in group.get("assignments", {}).items():
            if allowed_set is not None and tuple(sorted(combo)) not in allowed_set:
                continue
            for part in combo:
                if is_atom_variable(part):
                    pos, val = part.split("=", 1)
                    if val not in x_values[pos]:
                        x_values[pos].append(val)
                    continue
                if match := LINKED_R_VALUE.fullmatch(part):
                    site_num = int(match[1][1:])
                    smiles = match[2]
                    r_entries[site_num][smiles].append(identifier)
                    continue
                sites = _fragment_sites(part)
                if len(sites) == 1:
                    r_entries[sites[0]][part].append(identifier)
                elif len(sites) > 1:
                    bridged_entries[sites][part].append(identifier)

        upper_sites = {defn["site"] for defn in definitions if defn["group"] == name}
        manual_defs = [
            defn for defn in group.get("sub_definitions", [])
            if defn["site"] not in upper_sites and not defn.get("parent_id")
        ]
        group_defs = defaultdict(list)
        for defn in [*(d for d in definitions if d["group"] == name), *manual_defs]:
            group_defs[defn["site"]].append(defn)

        variables = []
        l1_clauses = []

        for pos in sorted(x_values, key=lambda key: int(re.sub(r"\D", "", key) or 0)):
            vals = x_values[pos]
            l1_clauses.append(f"{pos}为{_alternatives(vals)}")

        for site_num in sorted(r_entries):
            label = site_names.get(site_num, f"R{site_num}")
            frag_map = r_entries[site_num]
            site_defs = group_defs.get(site_num, [])

            nested_lookup = {}
            sub_var_reports = []
            # Pre-register all sub-variable names across every definition on this site to prevent collisions.
            used_sub_names = reserved | {
                sub_var
                for defn in site_defs
                for sub_var in (defn.get("variables") or [f"{label}a"])
            }
            for defn in site_defs:
                base_smiles = _base_scaffold_smiles(defn)
                sub_vars = defn.get("variables") or [f"{label}a"]
                active_sub_vars = []
                for idx, sub_var in enumerate(sub_vars):
                    sub_items = []
                    for option in defn.get("options", []):
                        vals = option_values(option)
                        val = vals[idx] if idx < len(vals) else None
                        ids = [
                            ident
                            for frag in option.get("fragments", [])
                            for ident in frag.get("input_ids", [])
                        ]
                        if not val:
                            sub_items.append({"smiles": "[H][*:1]", "input_ids": ids})
                        else:
                            sub_items.append({"smiles": val, "input_ids": ids})
                    peeled_sub_items, sub_peeled_layer, deeper_sub_reports = peel_variable_hierarchy(
                        label, sub_items, used_names=used_sub_names, max_depth=2, rule_set=rs,
                    )
                    for deeper in deeper_sub_reports:
                        used_sub_names.add(deeper["variable"])
                        deeper.update({"group": name, "parent_site": site_num})
                    sub_report = generalize_variable(sub_var, peeled_sub_items, rule_set=rs)
                    if sub_report["total_count"] > 0:
                        active_sub_vars.append(sub_var)
                        sub_var_reports.append({
                            **sub_report,
                            "group": name,
                            "parent_site": site_num,
                            "parent_variable": label,
                            "is_sub_variable": True,
                            "source": "scaffold",
                            "depth": 1,
                            "peeled_layer": sub_peeled_layer,
                        })
                        sub_var_reports.extend(deeper_sub_reports)
                for option in defn.get("options", []):
                    for frag in option.get("fragments", []):
                        nested_lookup[frag["smiles"]] = (base_smiles, active_sub_vars)

            items = []
            for smiles, ids in frag_map.items():
                if smiles in nested_lookup:
                    base_smiles, active_subs = nested_lookup[smiles]
                    norm = normalized_fragment(base_smiles) if base_smiles else None
                    classify_target = Chem.MolToSmiles(norm, isomericSmiles=True, canonical=True) if norm else smiles
                    items.append({
                        "smiles": smiles,
                        "classify_smiles": classify_target,
                        "substituted_by": active_subs,
                        "input_ids": ids,
                    })
                else:
                    items.append({"smiles": smiles, "input_ids": ids})

            items, peeled_layer, peeled_sub_reports = peel_variable_hierarchy(
                label, items, used_names=used_sub_names, site_num=site_num, rule_set=rs,
            )
            for peeled_sub in peeled_sub_reports:
                peeled_sub.update({"group": name, "parent_site": site_num})
            sub_var_reports.extend(peeled_sub_reports)
            reserved.update(sub["variable"] for sub in sub_var_reports)

            split_key = f"{name}:{label}"
            want_split = split_key in split_set or label in split_set
            report = generalize_variable(label, items, rule_set=rs, split_by_mode=want_split)
            report.update({
                "group": name,
                "site": site_num,
                "split_key": split_key,
                "is_sub_variable": False,
                "peeled_layer": peeled_layer,
                "sub_variables": sub_var_reports,
            })
            variables.append(report)
            if report["l1_clause"]:
                l1_clauses.append(report["l1_clause"])
            for sub_rep in sub_var_reports:
                if sub_rep["l1_clause"]:
                    l1_clauses.append(sub_rep["l1_clause"])
                total_non_h += sub_rep["total_count"]
                total_covered += sub_rep["covered_count"]
                total_uncovered += len(sub_rep["uncovered"])
                if sub_rep["split_signal"]:
                    split_warnings.append(sub_rep["split_signal"]["message"])

            total_non_h += report["total_count"]
            total_covered += report["covered_count"]
            total_uncovered += len(report["uncovered"])
            if report["split_signal"]:
                split_warnings.append(report["split_signal"]["message"])

        # Bridged / divalent sites (using '亚'系 naming when covered).
        for sites_tuple in sorted(bridged_entries):
            label = "、".join(site_names.get(s, f"R{s}") for s in sites_tuple)
            bridge_label = f"连接{label}的基团"
            items = [{"smiles": smi, "input_ids": ids} for smi, ids in bridged_entries[sites_tuple].items()]
            report = generalize_variable(bridge_label, items, rule_set=rs)
            report.update({
                "group": name, "site": None, "sites": list(sites_tuple),
                "split_key": f"{name}:{bridge_label}",
                "is_sub_variable": False, "sub_variables": [],
            })
            variables.append(report)
            if report["l1_clause"]:
                l1_clauses.append(report["l1_clause"])
            total_non_h += report["total_count"]
            total_covered += report["covered_count"]
            total_uncovered += len(report["uncovered"])

        summary_paragraph = ("其中，" + "；".join(l1_clauses) + "。") if l1_clauses else ""
        group_reports.append({
            "group": name,
            "summary_marker": DRAFT_REVIEW_MARKER if summary_paragraph else "",
            "summary_paragraph": summary_paragraph,
            "variables": variables,
        })

    overall_pct = round(100.0 * total_covered / total_non_h, 1) if total_non_h else 100.0
    return {
        "rule_count": rs["l2_count"] + rs["l3_count"],
        "l2_count": rs["l2_count"],
        "l3_count": rs["l3_count"],
        "split_variables": sorted(split_set),
        "summary": {
            "total_fragments": total_non_h,
            "covered_fragments": total_covered,
            "uncovered_fragments": total_uncovered,
            "coverage_pct": overall_pct,
            "split_warnings": split_warnings,
        },
        "groups": group_reports,
    }

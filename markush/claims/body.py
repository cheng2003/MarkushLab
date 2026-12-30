"""Assemble claim text, scope witnesses and fragment metadata without a Word renderer."""

from markush.export import resolve_hook
from collections import defaultdict

from markush.chemistry import (
    LINKED_R_VALUE,
    atom_variable_count,
    core_site_labels,
    labels,
    linked_r_layout,
    molecule,
)
from markush.formulas.names import naming_issues
from markush.substituents.fragments.split import prune_group_sub_definitions, sub_definition_option_matches
from markush.substituents.matching.linked_solver import chain_sites
from markush.substituents.matching.linked_topology import linked_r_chain, linked_r_graph
from markush.substituents.notation import short_skeletal_name, short_substituent_name
from markush.substituents.review.partial_evidence import read_partial_evidence
from .clauses import ApplicabilityLimit, clause_limits, inherited_restrictions, vacancy_requirements
from .coverage import groups_for_claim
from .definitions import (
    combination_limit_content,
    linked_formula_content,
    site_definition_paragraphs,
    stage1_formula_content,
    unknown_references,
)
from .fragment_sources import FragmentSources, figure_index
from .outline import allowed_combinations
from .subdefinitions import read_manual_definitions
from .text_audit import (
    VACANCY_RULE,
    audit_formula_text,
    read_combination_limits,
    read_site_terms,
    read_vacancy_rules,
)


def _short_name(value, count):
    if count == 1:
        return short_substituent_name(value)
    if count == 2:
        return short_skeletal_name(value)


class _ClaimBody:
    """A single assembly run. No labels, issues or scope records are shared across runs."""

    def __init__(self, rules, draft, inherit, upper, generalization, patent_guidance, include_scope):
        self.rules = rules
        self.inherit = inherit
        self.upper = upper
        self.generalization = generalization
        self.include_scope = include_scope
        self.fragments = FragmentSources(rules)
        self.references = draft["structures"]
        self.gen_by_group = {grp["group"]: grp for grp in (generalization or {}).get("groups", ())}
        self.plans_by_group = defaultdict(dict)
        for plan in (patent_guidance or {}).get("site_plans", ()):
            if plan.get("group") and plan.get("site") is not None:
                self.plans_by_group[plan["group"]][plan["site"]] = plan
        self.audit_labels = {}
        self.mappings = []
        self.body = []
        self.formulas_to_check = []
        self.matched_formulas = []
        self.issues = [item["reason"] for item in naming_issues(rules)]
        self.scope_definitions = []
        self.name_conflicts = set()
        self.finite_draft = rules.get("stage") == 1 and not (
            inherit or generalization or upper or patent_guidance
        )
        self.write_limits = self.finite_draft and rules.get("write_combination_limits")
        self.restricted = inherited_restrictions(rules["claims"])

    def collect_scope(
        self,
        claim,
        group,
        paragraphs,
        combinations,
        definitions=(),
        errors=(),
        limits=None,
        conditions=(),
        applicability_review=None,
        children=(),
    ):
        if self.include_scope:
            # Each occurrence has its own terms, even for two claims sharing a formula.
            exact_children = len(children) == len(definitions) and all(
                not item.get("category_max")
                and sub_definition_option_matches(item, option, fragment["smiles"])
                for item in children
                for option in item["options"]
                for fragment in option["fragments"]
            )
            self.scope_definitions.append(
                {
                    "claim_id": claim["id"],
                    "parent": claim.get("parent"),
                    "name": group["name"],
                    "core": group["core"],
                    "x_sites": atom_variable_count(group),
                    "atom_choices": group.get("atom_choices"),
                    "terms": sorted(
                        {term for paragraph in paragraphs for term in paragraph.get("scope_terms", ())}
                    ),
                    "witness_candidates": combinations,
                    "combination_limits": limits,
                    "conditions": conditions,
                    "applicability_review": applicability_review,
                    "open_text": bool(claim.get("text")) or self.inherit,
                    "children": children,
                    "partial": bool(not exact_children or errors or self.generalization),
                }
            )

    def append_definitions(self, paragraphs, claim_id, name):
        for paragraph in paragraphs:
            paragraph.pop("scope_terms", None)
            paragraph.setdefault("fragment_edit", {"group": name})
            paragraph["claim_id"] = claim_id
            self.body.append({"kind": "text", **paragraph})

    def append_scope_and_definitions(
        self, number, claim, group, core, layout, paragraphs, combinations, definitions, errors
    ):
        limits = None
        applicability_review = None
        children = []
        extra, conditions = [], []
        # Layered drafts use the same finite rows even when their headings
        # inherit a parent. A list per site cannot encode correlated choices.
        layered = self.inherit and self.rules.get("stage") in (2, 3)
        restricted = group["name"] in self.restricted[claim["id"]]
        if layered and errors:
            self.issues.append(f"权利要求 {number} · {group['name']} · 组合限定待核对。")
        if (self.finite_draft or layered) and not errors:
            try:
                emitted = read_site_terms(paragraphs, core, layout, self.fragments.labels, _short_name)
                if emitted != {part for combo in combinations for part in combo}:
                    raise ValueError("组合限定引用了正文未完整列出的取值。")
                explicit = restricted or (layered and (
                    self.rules.get("scope") == "finite" or group.get("combinations") is not None
                ))
                try:
                    whole, local = clause_limits(
                        group, combinations, explicit=explicit, write_all=self.write_limits
                    )
                except ApplicabilityLimit as reason:
                    # Keep the user's combinations. Only the necessary chemical
                    # conditions can be stated until the full scope is checked.
                    whole, local = False, []
                    applicability_review = str(reason)
                    if layered:
                        self.issues.append(f"权利要求 {number} · {group['name']} · {reason}")
                    anchors = vacancy_requirements(group, emitted)
                    names = core_site_labels(core)
                    extra = [
                        {"text": f"当{names.get(r, f'R{r}')}不存在时，X{x}须为N。", "role": "limit"}
                        for r, x in anchors.items()
                        if x is not None
                    ]
                    labels_here = "、".join(names.get(r, f"R{r}") for r in anchors)
                    extra.append({"text": f"对于{labels_here}，{VACANCY_RULE}", "role": "limit"})
                    read_vacancy_rules(extra, anchors, names)
                if whole:
                    lines, options = resolve_hook("combination_limit_content", combination_limit_content)(
                        combinations,
                        core,
                        layout,
                        self.fragments.labels,
                        self.fragments.linked_figures,
                    )
                    limits = read_combination_limits(
                        lines,
                        options,
                        combinations,
                        core=core,
                        figures=self.fragments.labels,
                    )
                    extra.extend(lines)
                for projection in local:
                    subset = {part for row in projection for part in row}
                    lines, options = resolve_hook("combination_limit_content", combination_limit_content)(
                        projection,
                        core,
                        layout,
                        self.fragments.labels,
                        self.fragments.linked_figures,
                        local=subset != emitted,
                    )
                    conditions.append(
                        read_combination_limits(
                            lines,
                            options,
                            projection,
                            local=subset != emitted,
                            core=core,
                            figures=self.fragments.labels,
                        )
                    )
                    extra.extend(lines)
                # Keep the original whole-row limits in a review draft even if a split fails readback.
                children = read_manual_definitions(
                    paragraphs, definitions, core, self.fragments.labels, short_substituent_name
                )
            except ValueError as error:
                errors = (*errors, str(error))
                formula_label = self.references[group["name"]]["label"]
                self.issues.append(f"权利要求 {number} · {formula_label} · {error}")
        self.collect_scope(
            claim,
            group,
            paragraphs,
            combinations,
            definitions,
            errors,
            limits,
            conditions,
            applicability_review,
            children,
        )
        for paragraph in extra:
            paragraph["fragment_edit"] = {"group": group["name"], "read_only": True}
        self.append_definitions([*paragraphs, *extra], claim["id"], group["name"])

    def definitions_for(self, group, reference, claim):
        if claim.get("parent"):
            return []
        upper_for_group = [item for item in self.upper if item["group"] == group["name"]]
        upper_sites = {item["site"] for item in upper_for_group}
        if any(item.get("parent_id") for item in group.get("sub_definitions", ())):
            group = dict(group)
            prune_group_sub_definitions(group)
        manual_for_group = [
            item for item in group.get("sub_definitions", []) if item["site"] not in upper_sites
        ]
        combined = [*upper_for_group, *manual_for_group]
        # Old saved opinions can predate collision-free allocation. Never
        # silently relabel their text or certify two meanings for a name.
        occupied = set(self.fragments.group_labels[group["name"]].values())
        for item in combined:
            for variable in item.get("variables", ()):
                if variable in occupied:
                    self.name_conflicts.add(variable)
                    self.issues.append(f"{reference['label']} · 变量 {variable} 重名，请重新核对分层定义。")
                occupied.add(variable)
        self.fragments.record_definitions(combined, claim, group, reference)
        return combined

    def add_claim(self, claim, content):
        groups = {group["name"]: group for group in groups_for_claim(self.rules, claim)}
        number = content["number"]
        formulas, fixed = content["formulas"], content["fixed"]
        if not formulas and not fixed:
            heading = f"{number}. 范围待补充。"
            self.issues.append(f"权利要求 {number} 没有列出可核对的分子结构。")
        elif len(formulas) == 1 and not fixed:
            label = self.references[formulas[0]]["label"]
            if claim.get("parent") or self.inherit:
                salt = (
                    "，或其药学上可接受的盐、立体异构体" if self.inherit and not claim.get("parent") else ""
                )
                heading = f"{number}. {content['subject']}，其结构如{label}所示{salt}。"
            else:
                heading = f"{number}. 一种{label}所示的化合物。"
        else:
            lead = "选自下列任一项" if formulas else "选自下列结构式所示的具体化合物"
            salt = "，或其药学上可接受的盐、立体异构体" if self.inherit and not claim.get("parent") else ""
            heading = f"{number}. {content['subject']}，{lead}{salt}。"
        self.body.append({"kind": "text", "text": heading, "role": "claim", "claim_id": claim["id"]})
        for index, name in enumerate(formulas, 1):
            reference = self.references[name]
            if len(formulas) > 1 or fixed:
                self.body.append(
                    {
                        "kind": "text",
                        "text": f"（{index}）{reference['label']}所示的化合物，",
                        "role": "intro",
                    }
                )
            self.add_formula(claim, number, groups[name], reference)
        if fixed:
            if formulas:
                self.body.append(
                    {
                        "kind": "text",
                        "text": f"（{len(formulas) + 1}）下列结构式所示的具体化合物。",
                        "role": "intro",
                    }
                )
            figures = [
                {"group": name, "label": self.references[name]["label"], "smiles": groups[name]["core"]}
                for name in fixed
            ]
            self.body.append({"kind": "fixed", "figures": figures})
            for name in fixed:
                self.collect_scope(claim, groups[name], (), [()])
        if content["text"]:
            self.body.append({"kind": "text", "text": content["text"], "role": "plain"})

    def add_formula(self, claim, number, group, reference):
        name = group["name"]
        core = molecule(group["core"])
        site_names = core_site_labels(core) if core is not None else {}
        formula = {
            "kind": "formula",
            "group": name,
            "label": reference["label"],
            "claim_id": claim["id"],
            "smiles": group["core"],
            "x_sites": atom_variable_count(group),
            "site_labels": {str(site): label for site, label in site_names.items()},
        }
        self.body.append(formula)
        if group.get("attachment"):
            from markush.formulas.variable_attachment import validate_case

            validate_case(group)
            ref = group["attachment"]
            moved_names = list(dict.fromkeys(site_names[e["site"]] for e in ref["rule"]["ends"]))
            self.body.append(
                {
                    "kind": "text",
                    "role": "intro",
                    "text": f"在{reference['label']}中，{'、'.join(moved_names)}与骨架的连接位置以该式所示为准。",
                }
            )
        if unknown := unknown_references(group, reference):
            self.issues.append(
                f"权利要求 {number} · {reference['label']} · 限定组包含通式图未定义的变量 {'、'.join(unknown)}。"
            )
            return
        if evidence := read_partial_evidence(group):
            self.issues.append(
                f"权利要求 {number} · {reference['label']} · {len(evidence)} 条结构的归属待核对。"
            )
            if group.get("combinations") is None:
                verified = {key: parts for key, parts in group["assignments"].items() if key not in evidence}
                if not verified:
                    return
                group = {**group, "assignments": verified}
        grp_gen = self.gen_by_group.get(name) if not claim.get("parent") else None
        site_gen = None
        if grp_gen:
            if raw_summary := (grp_gen.get("summary_paragraph") or "").strip():
                inner = raw_summary.removeprefix("其中，").removesuffix("。")
                clauses = [part.strip() for part in inner.split("；") if part.strip()]
                if clauses:
                    self.body.append({"kind": "text", "text": "其中，", "role": "summary-lead"})
                    for idx, clause in enumerate(clauses):
                        punct = "。" if idx == len(clauses) - 1 else "；"
                        self.body.append({"kind": "text", "text": f"{clause}{punct}", "role": "summary-item"})
            site_gen = {}
            for var in grp_gen.get("variables", ()):
                if var.get("site") is not None:
                    site_gen[var["site"]] = var
                elif var.get("sites"):
                    site_gen[tuple(var["sites"])] = var
        try:
            layout = linked_r_layout(core) if core is not None else {}
        except ValueError as exc:
            self.issues.append(f"权利要求 {number} · {reference['label']} · {exc}")
            return
        if layout:
            formula["linked_r"] = True
            edges = linked_r_chain(core)
            formula["linked_chain"] = bool(edges)
            if not edges and linked_r_graph(core):
                formula["linked_graph"] = True
            sites = chain_sites(edges) if edges else layout
            formula["linked_sites"] = [site_names.get(int(site[1:]), site) for site in sites]
            combos = list(dict.fromkeys(tuple(sorted(combo)) for combo in allowed_combinations(group)))
            if any(LINKED_R_VALUE.fullmatch(part) for combo in combos for part in combo):
                definitions = self.definitions_for(group, reference, claim)
                paragraphs, matches, entries, errors = resolve_hook("linked_formula_content", linked_formula_content)(
                    combos,
                    core,
                    layout,
                    self.fragments.labels,
                    self.fragments.linked_figures,
                    definitions=definitions,
                    group_name=name,
                    site_names=site_names,
                    site_generalization=site_gen,
                    site_plans=self.plans_by_group.get(name),
                )
                if errors:
                    formula["linked_r_pending"] = True
                self.append_scope_and_definitions(
                    number,
                    claim,
                    group,
                    core,
                    layout,
                    paragraphs,
                    list(matches),
                    definitions,
                    errors,
                )
                self.mappings.extend((str(number), reference["label"], *entry) for entry in entries)
                self.matched_formulas.append((number, reference, group, matches))
                self.issues.extend(f"权利要求 {number} · {reference['label']} · {error}" for error in errors)
                return
            formula["linked_r_pending"] = True
        fragments, combinations, paragraphs = resolve_hook("stage1_formula_content", stage1_formula_content)(group, self.audit_labels)
        definitions = self.definitions_for(group, reference, claim)
        emitted = resolve_hook("site_definition_paragraphs", site_definition_paragraphs)(
            combinations,
            self.fragments.labels,
            definitions,
            core=core,
            site_names=site_names,
            site_generalization=site_gen,
            site_plans=self.plans_by_group.get(name),
        )
        self.append_scope_and_definitions(
            number,
            claim,
            group,
            core,
            layout,
            emitted,
            combinations,
            definitions,
            ("linked",) if layout else (),
        )
        self.formulas_to_check.append((number, reference, group, fragments, combinations, paragraphs))
        for smiles, (sites, label) in fragments.items():
            names = "、".join(site_names.get(site, f"R{site}") for site in sites)
            figure_label = self.fragments.labels.get(smiles, label) if label.startswith("片段 A") else label
            self.mappings.append((str(number), reference["label"], names, figure_label, smiles))

    def audit_formulas(self):
        audit_figures = figure_index(self.audit_labels)
        for number, reference, group, fragments, combinations, paragraphs in self.formulas_to_check:
            try:
                if (core := molecule(group["core"])) is not None:
                    labels(core, core=True)
                matches = resolve_hook("audit_formula_text", audit_formula_text)(
                    reference["sites"], fragments, combinations, paragraphs, audit_figures
                )
            except ValueError as exc:
                self.issues.append(f"权利要求 {number} · {reference['label']} · {exc}")
                continue
            self.matched_formulas.append((number, reference, group, matches))

    def finish(self):
        figures = figure_index(self.fragments.labels)
        self.audit_formulas()
        inputs = self.fragments.assign_inputs(self.rules, self.matched_formulas, figures, self.body)
        self.fragments.bind_occurrences(self.body, figures, self.issues)
        result = {
            "body": self.body,
            "fragments": list(figures.values()),
            "mappings": self.mappings,
            "inputs": inputs,
            "sub_definitions": self.fragments.active_sub_definitions,
            "text_audit": {"ok": not self.issues, "issues": self.issues},
        }
        if self.name_conflicts:
            result["text_audit"]["name_conflicts"] = sorted(self.name_conflicts)
        if self.include_scope:
            result["scope_definitions"] = self.scope_definitions
        return result


def stage1_claim_body(
    rules, draft, inherit=False, *, upper=(), generalization=None, patent_guidance=None, include_scope=False
):
    """Build the same checked semantic content for previews, audits and Word exports."""
    assembly = _ClaimBody(rules, draft, inherit, upper, generalization, patent_guidance, include_scope)
    for claim, content in zip(rules["claims"], draft["claims"]):
        assembly.add_claim(claim, content)
    return assembly.finish()

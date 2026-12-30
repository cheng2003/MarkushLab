"""Cross-check emitted draft references without changing the stored rules or export."""

from collections import defaultdict
from markush.chemistry import LINKED_R_VALUE, atom_variable_count, is_atom_variable, molecule
from markush.revisions.mutations import combo_key, term_key
from markush.substituents.notation import fragment_definitions, fragment_sites
from .coverage import groups_for_claim
from .outline import allowed_combinations


def audit_draft(rules, draft):
    """Scope each comparison to one claim and one displayed formula."""
    formulas = defaultdict(list)
    definitions = set()
    figures = defaultdict(list)
    references = defaultdict(list)
    for item in draft["body"]:
        if item["kind"] == "formula":
            formulas[item["claim_id"], item["group"]].append(item)
        if (
            item.get("role") in ("limit", "choice", "choice-heading", "subchoice")
            and item.get("text", "").strip()
        ):
            definitions.add((item.get("claim_id"), item.get("fragment_edit", {}).get("group")))
    for item in draft["fragments"]:
        figures[item["label"]].append(item["smiles"])
    for number, label, site, figure, term in draft["structure_review"]["mappings"]:
        references[str(number), label].append((term, site, figure))

    short_names = {}
    findings = []
    total = checked = skipped = 0
    for rule, claim in zip(rules["claims"], draft["claims"], strict=True):
        groups = {g["name"]: g for g in groups_for_claim(rules, rule)}
        for name in claim["formulas"]:
            group = groups[name]
            ref = draft["structures"][name]
            core = molecule(group["core"])
            labels = ref.get("site_labels", {})
            number = claim["number"]
            key = rule["id"], name
            matches = formulas.get(key, [])
            sources = defaultdict(list)
            # A value common to a parent and child does not imply all the same inputs.
            allowed = {combo_key(c) for c in allowed_combinations(group)}
            representatives = {}
            for row in allowed_combinations(group):
                for part in row:
                    representatives.setdefault(term_key(part), part)
            included = []
            for identifier, parts in group["assignments"].items():
                if combo_key(parts) not in allowed:
                    continue
                included.append(identifier)
                for term in dict.fromkeys(parts):
                    sources[representatives[term_key(term)]].append(identifier)

            def note(code, message, term=None, site=None):
                nonlocal total
                total += 1
                if len(findings) < 80:
                    ids = sources.get(term, []) if term else included
                    findings.append(
                        dict(
                            code=code,
                            claim=number,
                            group=name,
                            formula=ref["label"],
                            site=site or "、".join(ref.get("display_sites", [])) or "通式",
                            message=message,
                            ids=ids[:30],
                            total=len(ids),
                        )
                    )

            if (
                len(matches) != 1
                or matches[0].get("smiles") != group["core"]
                or matches[0].get("label") != ref["label"]
                or matches[0].get("x_sites") != atom_variable_count(group)
                or matches[0].get("site_labels") != labels
            ):
                note("diagram_reference", "请对照正文中的图号、母核和位置标记。")
            values = dict.fromkeys(representatives.values())
            if (
                group.get("attachment")
                or group.get("sub_definitions")
                or any(LINKED_R_VALUE.fullmatch(t) for t in values)
            ):
                # These have their own variable domains and figure conventions.
                skipped += 1
                continue

            # X elements use text-only definitions. Their own check stays separate
            # while the ordinary substituent mappings on the same drawing remain auditable.
            if any(is_atom_variable(t) for t in values):
                skipped += 1
                values = {t: None for t in values if not is_atom_variable(t)}

            def names_for(term):
                return "、".join(labels.get(str(i), f"R{i}") for i in fragment_sites(term))

            mapped = defaultdict(list)
            for term, site, figure in references.get((str(number), ref["label"]), []):
                mapped[term].append((site, figure))
                if term not in values:
                    note("unlisted_value", "图文对照中有超出本项定义的取值。", term, site)
            if values and key not in definitions:
                note("missing_definition", "正文中未找到本项的取值定义。")
            for term in values:
                site = names_for(term)
                checked += 1
                if not mapped[term]:
                    note("missing_value", "本项的取值缺少图文对照记录。", term, site)
                    continue
                if len(mapped[term]) != 1:
                    note("repeated_value", "同一取值出现多条对照记录。", term, site)
                actual, figure = mapped[term][0]
                if actual != site:
                    note("different_site", "取值所连位置与标注不同。", term, site)
                if (figure.startswith("片段 ") or figure in figures) and figures.get(figure) != [term]:
                    note("figure_mismatch", f"{figure} 的图缺失、重复或与取值不一致。", term, site)
                elif figure not in figures:
                    source = (group["core"], term)
                    if source not in short_names:
                        short_names[source] = fragment_definitions([(term,)], core=core)[0][term][1]
                    if figure != short_names[source]:
                        note("text_value", "对照表中的名称与该取值不一致。", term, site)
    return dict(checked=checked, skipped=skipped, count=total, findings=findings)

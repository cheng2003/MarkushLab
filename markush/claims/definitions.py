"""Compose formula definitions, alternatives and dependent-claim restrictions."""

import re
from collections import Counter, defaultdict
from itertools import groupby

from markush.chemistry import (
    DIRECT_BONDS,
    LINKED_R_VALUE,
    atom_variable_count,
    core_site_labels,
    direct_bond_type,
    fragment_endpoint_order,
    is_atom_variable,
    linked_r_outer_bonds,
    molecule,
    split_linked_r_values,
    validate_linked_r_values,
)
from markush.revisions.mutations import term_key
from markush.claims.outline import allowed_combinations
from markush.claims.text_audit import (
    APPLICABILITY_INTRO,
    CHOICE_INTRO,
    COMBINATION_LIMIT_INTRO,
    PAIR_CONNECTIONS,
    SHARED_SUFFIX,
)
from markush.substituents.notation import (
    SUBSTITUENT_NAMES,
    direction_note,
    linked_figure_order,
    fragment_definitions,
    fragment_sites,
    short_skeletal_name,
    short_substituent_name,
)
from .review_policy import option_values
from markush.substituents.skeletal import bridge_label


FRAGMENT_REFERENCE = re.compile(r"片段 A[1-9]\d*(?:[、或]片段 A[1-9]\d*)*")


def claim_display_parts(text, figures):
    """Resolve structural alternatives beside the words that define them."""
    parts = []
    start = 0
    for match in FRAGMENT_REFERENCE.finditer(text):
        terms = re.split(r"([、或])", match[0])
        if any(name not in figures for name in terms[::2]):
            continue
        if match.start() > start:
            parts.append({"text": text[start : match.start()]})
        end = match.end()
        punctuation = text[end : end + 1]
        trailing = punctuation if len(terms) > 3 and punctuation in {"，", "。"} else ""
        parts.append(
            {
                "structures": [
                    {"label": name, "separator": terms[index + 1] if index + 1 < len(terms) else trailing}
                    for index, name in enumerate(terms)
                    if index % 2 == 0
                ],
                "multiline": len(terms) > 3,
            }
        )
        start = end + len(trailing)
    if parts and start < len(text):
        parts.append({"text": text[start:]})
    return parts


def restriction_sentence(group, parent_group, parent_number, fragments):
    """Write a dependent claim in per-site language when it is exactly a per-site filter of its parent."""
    if parent_group is None or group.get("atom_choices") or atom_variable_count(group):
        return None
    child = {tuple(sorted(combo)) for combo in allowed_combinations(group)}
    parent = {tuple(sorted(combo)) for combo in allowed_combinations(parent_group)}
    if not child or not child < parent:
        return None
    values, order, parent_values = {}, {}, {}
    for combo in parent:
        for part in combo:
            sites = fragment_sites(part)
            if len(sites) == 1:
                parent_values.setdefault(sites[0], set()).add(part)
    for combo in child:
        for part in combo:
            sites = fragment_sites(part)
            if len(sites) != 1:
                return None
            values.setdefault(sites[0], set()).add(part)
            order.setdefault(sites[0], [])
            if part not in order[sites[0]]:
                order[sites[0]].append(part)
    filtered = set()
    for combo in parent:
        keep = True
        for site, parts in values.items():
            found = [part for part in combo if fragment_sites(part) == (site,)]
            if len(found) != 1 or found[0] not in parts:
                keep = False
                break
        if keep:
            filtered.add(combo)
    if filtered != child:
        return None
    terms = []
    for site in sorted(values):
        if values[site] == parent_values.get(site):
            continue
        parts = sorted(values[site], key=order[site].index)
        labels = [fragments[part][1] for part in parts]
        if len(labels) == 1:
            terms.append(f"R{site}为{labels[0]}")
        else:
            terms.append(f"R{site}选自" + "、".join(labels))
    if not terms:
        return None
    return "其中，" + "，".join(terms) + f"，其余限定沿用权利要求 {parent_number}。"


def combination_definition(combo, fragments):
    terms = []
    for sites, name in sorted(fragments[part] for part in combo if not is_atom_variable(part)):
        if len(sites) == 1:
            terms.append(f"R{sites[0]}不存在" if name == "不存在" else f"R{sites[0]}为{name}")
        elif sites:
            positions = "、".join(f"R{site}" for site in sites)
            terms.append(f"{positions}由{name}共同连接")
        else:
            terms.append(f"{name}的连接位置待核对")
    return "，".join(terms) + "。" if terms else "取代基限定待核对。"


def factor_stage1_combinations(combinations, fragments, directions):
    """Merge alternatives at one position only when every other choice matches."""
    positions = {}
    for part in dict.fromkeys(part for combo in combinations for part in combo):
        if is_atom_variable(part):
            positions[part] = ("X", int(part[1 : part.index("=")]))
        else:
            positions[part] = ("R", *fragments[part][0])
    partitions = defaultdict(list)
    for combo in combinations:
        ordered = sorted(combo, key=lambda part: (positions[part][0] != "X", positions[part][1:]))
        sites = tuple(positions[part] for part in ordered)
        orientation = tuple(directions.get(part, ()) for part in ordered)
        partitions[sites, orientation].append(tuple(frozenset((part,)) for part in ordered))

    for (sites, _), clauses in partitions.items():
        # Prefer grouping changes at the later sites before trying the earlier sites.
        for index in reversed(range(len(sites))):
            matched = defaultdict(set)
            for clause in clauses:
                matched[clause[:index] + clause[index + 1 :]].update(clause[index])
            clauses = [
                shared[:index] + (frozenset(values),) + shared[index:] for shared, values in matched.items()
            ]
        yield from ((sites, clause) for clause in clauses)


def stage1_term(position, parts, fragments, directions):
    kind, *sites = position
    if kind == "X":
        values = "或".join(dict.fromkeys(part.split("=", 1)[1] for part in parts))
        return f"X{sites[0]}为{values}"
    names = list(dict.fromkeys(fragments[part][1] for part in parts))
    if not sites:
        return f"{'、'.join(names)}的连接位置待核对"
    options = "、".join(names[:-1]) + "或" + names[-1] if len(names) > 1 else names[0]
    label = "、".join(f"R{site}" for site in sites)
    if len(sites) > 2:
        order = "、".join(f"R{site}" for site in directions[parts[0]])
        return f"{label}由{options}共同连接（图中波浪线端自左至右依次连接 {order}）"
    if len(sites) > 1:
        return f"{label}由{options}共同连接"
    if names == ["不存在"]:
        return f"{label}不存在"
    return f"{label}{'选自' if len(names) > 1 else '为'}{options}"


def unknown_references(group, reference):
    # The join numbers inside a linked fragment are local ports, not variables.
    sites = set()
    for combo in allowed_combinations(group):
        for term in combo:
            if is_atom_variable(term) or LINKED_R_VALUE.fullmatch(term):
                sites.add(term.split("=", 1)[0])
            else:
                sites.update(f"R{i}" for i in fragment_sites(term))
    return sorted(sites.difference(reference["sites"]), key=lambda name: (name[0], int(name[1:])))


def display_combinations(group):
    """Use one original spelling per chemical term within this formula only.

    Preserve the assignments for editing. FragmentSources joins all input IDs
    back to these rows by the same map- and stereo-aware chemical identity.
    """
    spellings = {}
    rows = {}
    for combo in allowed_combinations(group):
        row = tuple(sorted(spellings.setdefault(term_key(part), part) for part in combo))
        rows[row] = None
    return list(rows)


def stage1_formula_content(group, fragment_labels):
    combinations = display_combinations(group)
    fragments, _ = fragment_definitions(combinations, fragment_labels, core=molecule(group["core"]))
    directions = {
        part: fragment_endpoint_order(part) for part, (sites, _) in fragments.items() if len(sites) > 2
    }
    option_order = {
        part: index
        for index, part in enumerate(dict.fromkeys(part for combo in combinations for part in combo))
    }
    clauses = list(factor_stage1_combinations(combinations, fragments, directions))
    paragraphs = []
    if any(len(sites) == 2 for sites, _ in fragments.values()):
        paragraphs.append({"text": PAIR_CONNECTIONS, "role": "notation"})
    if len(clauses) > 1:
        paragraphs.append({"text": CHOICE_INTRO, "role": "intro"})

    index = 1
    for positions, rows in groupby(clauses, key=lambda row: row[0]):
        terms = [
            [
                stage1_term(position, sorted(parts, key=option_order.__getitem__), fragments, directions)
                for position, parts in zip(positions, choices)
            ]
            for _, choices in rows
        ]
        shared = {i for i, column in enumerate(zip(*terms)) if len(set(column)) == 1}
        if len(terms) > 1 and 0 < len(shared) < len(positions):
            heading = "，".join(text for i, text in enumerate(terms[0]) if i in shared)
            children = ["，".join(text for i, text in enumerate(row) if i not in shared) for row in terms]
            # Keep the flat form when sharing text would make the draft longer.
            if len(heading + SHARED_SUFFIX) + sum(len(text) + 1 for text in children) < sum(
                len("，".join(row)) for row in terms
            ):
                paragraphs.append({"text": f"{index}）{heading}{SHARED_SUFFIX}", "role": "choice-heading"})
                paragraphs.extend(
                    {"text": f"（{child}）{text}。", "role": "subchoice"}
                    for child, text in enumerate(children, 1)
                )
                index += 1
                continue
        for row in terms:
            prefix = f"{index}）" if len(clauses) > 1 else "其中，"
            paragraphs.append(
                {
                    "text": prefix + ("，".join(row) or "变量取值待核对") + "。",
                    "role": "choice" if len(clauses) > 1 else "limit",
                }
            )
            index += 1
    return fragments, combinations, paragraphs


def combination_limit_content(combinations, core, layout, fragment_labels, linked_figures, *, local=False):
    """Return the written conditions and vocabulary for the separate reader."""
    if core is None or not combinations:
        raise ValueError("缺少可写入组合限定的通式或取值。")
    sites = core_site_labels(core)
    outer = linked_r_outer_bonds(core, layout)
    fragments, terms, directions = {}, {}, {}
    options = defaultdict(dict)
    order = {
        part: index for index, part in enumerate(dict.fromkeys(part for row in combinations for part in row))
    }
    for part in order:
        if is_atom_variable(part):
            position, value = part.split("=", 1)
            label = position
        else:
            linked = LINKED_R_VALUE.fullmatch(part)
            smiles = linked[2] if linked else part
            fragment = molecule(smiles)
            if fragment is None:
                raise ValueError("组合限定的取代基无法解析。")
            marks = fragment_sites(smiles)
            external = tuple(number for number in marks if number in outer)
            numbers = tuple(sorted((int(linked[1][1:]), *external))) if linked else marks
            if not numbers:
                raise ValueError("组合限定缺少取代基的连接位置。")
            variable_names = "、".join(sites.get(number, f"R{number}") for number in numbers)
            label = variable_names if len(numbers) == 1 else f"连接{variable_names}的基团"

            # Scope the meaning to this formula. The same cut path can have
            # a figure number from a joint ring in a different formula.
            value = bridge_label(smiles, core) if not linked and len(numbers) == 2 else None
            if linked and not external:
                if fragment.GetNumAtoms() == 2 and any(
                    atom.GetAtomicNum() == 1 and not atom.GetIsotope() for atom in fragment.GetAtoms()
                ):
                    value = "H"
                elif (direct := direct_bond_type(fragment)) is not None:
                    value = DIRECT_BONDS[direct]
                elif len(layout.get(linked[1], ())) == 2:
                    value = short_skeletal_name(smiles)
            if value is None:
                value = fragment_labels.get(smiles)
            if value is None and len(numbers) == 1:
                simple = SUBSTITUENT_NAMES.get(re.sub(r"\[\*:\d+\]", "[*]", smiles))
                value = {"氢": "H", "不存在": "无取代基"}.get(simple, simple) or short_substituent_name(
                    smiles
                )
            if value is None or (value in options[label] and options[label][value] != part):
                value = fragment_labels.setdefault(smiles, f"片段 A{len(fragment_labels) + 1}")
            fragments[part] = (numbers, value)
            if value.startswith("片段 A"):
                if linked:
                    linked_figures.add(smiles)
                    endpoints = linked_figure_order(smiles, layout[linked[1]], external, sites)
                else:
                    endpoints = tuple(sites.get(n, f"R{n}") for n in fragment_endpoint_order(smiles))
                if len(endpoints) > 1:
                    directions[part] = endpoints
        if value in options[label] and options[label][value] != part:
            raise ValueError(f"{label} 的组合限定存在同名取值。")
        options[label][value] = part
        terms[part] = (label, value)

    paragraphs = [{"text": APPLICABILITY_INTRO if local else COMBINATION_LIMIT_INTRO, "role": "intro"}]
    for index, (_, choices) in enumerate(factor_stage1_combinations(combinations, fragments, directions), 1):
        conditions = []
        for row in choices:
            parts = sorted(row, key=order.__getitem__)
            label = terms[parts[0]][0]
            values = [terms[part][1] for part in parts]
            # Only alternatives with the same visible destinations are factored together.
            # Opposite atom maps can produce identical PNGs, so the order must be printed.
            suffix = direction_note(directions[parts[0]]) if parts[0] in directions else ""
            conditions.append(f"{label}{'选自' if len(values) > 1 else '为'}{'或'.join(values)}{suffix}")
        paragraphs.append({"text": f"{index}）{'，'.join(conditions)}。", "role": "choice"})
    return paragraphs, options


def upper_definition_paragraphs(definition, labels, *, site_names=None):
    position = (site_names or {}).get(definition["site"], f"R{definition['site']}")
    variables = definition.get("variables", [position + "a"])
    start = f"在一些实施方案中，{position}选自"
    figure = definition["figure"]
    term = labels.setdefault(figure, f"片段 A{len(labels) + 1}")
    text_frags = {}

    def resolve_value(value):
        if value is None:
            return "H"
        if not value.strip():
            return "待核对"
        if short := short_skeletal_name(value) or short_substituent_name(value):
            text_frags[short] = {"label": short, "smiles": value, "sites": list(fragment_sites(value))}
            return short
        return labels.setdefault(value, f"片段 A{len(labels) + 1}")

    terms = [[resolve_value(value) for value in option_values(option)] for option in definition["options"]]

    def sort_choices(raw_choices):
        return sorted(
            dict.fromkeys(raw_choices),
            key=lambda item: (0 if item == "H" else 1 if not item.startswith("片段 A") else 2),
        )

    def format_choices(variable, raw_choices):
        choices = sort_choices(raw_choices)
        if len(choices) == 1:
            return f"{variable}为{choices[0]}"
        return f"{variable}选自" + "、".join(choices[:-1]) + "或" + choices[-1]

    def attach_text_frags(paragraph, names_used):
        matched = {name: dict(text_frags[name]) for name in names_used if name in text_frags}
        if matched:
            paragraph["text_fragments"] = matched
        return paragraph

    out = []
    if maximum := definition.get("category_max"):
        low = definition.get("category", {}).get("min_carbons", 1)
        carbons = f"C{low}–C{maximum}" if maximum > low else f"C{maximum}"
        out.append(
            {
                "text": f"{start}{carbons} {definition['category']['name']}，"
                f"所述基团任选被一个下文所列的 {variables[0]} 取代。",
                "role": "limit",
            }
        )

    if definition.get("source") == "manual" and definition.get("display_mode") == "paired":
        out.append({"text": f"{start}{term}，其中子变量符合下列任一组取值。", "role": "limit"})
        for index, row in enumerate(dict.fromkeys(tuple(row) for row in terms), 1):
            choices = "，".join(f"{name}为{value}" for name, value in zip(variables, row, strict=True))
            out.append(attach_text_frags({"text": f"{index}）{choices}。", "role": "limit"}, row))
        return out

    if definition.get("source") == "manual" and definition.get("display_mode") == "independent":
        out.append({"text": f"{start}{term}。", "role": "limit"})
        for index, variable in enumerate(variables):
            col = [row[index] for row in terms]
            out.append(
                attach_text_frags(
                    {"text": f"在一些实施方案中，{format_choices(variable, col)}。", "role": "limit"},
                    col,
                )
            )
        return out

    if len(variables) == 1:
        choices = sort_choices(row[0] for row in terms)
        if len(choices) == 1:
            limit = f"{variables[0]} 为{choices[0]}"
        else:
            limit = f"{variables[0]} 选自" + "、".join(choices[:-1]) + "或" + choices[-1]
    else:
        columns = [sort_choices(row[index] for row in terms) for index in range(len(variables))]
        if all(col == columns[0] for col in columns[1:]):
            var_list = "、".join(variables[:-1]) + "和" + variables[-1]
            choices = columns[0]
            if len(choices) == 1:
                limit = f"{var_list}均为{choices[0]}"
            else:
                limit = f"{var_list}各自独立地选自" + "、".join(choices[:-1]) + "或" + choices[-1]
        else:
            limit = "；".join(
                format_choices(variable, columns[index]) for index, variable in enumerate(variables)
            )
    out.append(
        attach_text_frags(
            {"text": f"{start}{term}，其中 {limit}。", "role": "limit"},
            [item for row in terms for item in row],
        )
    )
    return out


def nested_definition_paragraphs(parent, children, labels):
    paragraphs = []
    for definition in children.get(parent["id"], ()):
        position = parent["variables"][definition["parent_index"]]
        figure = definition["figure"]
        term = labels.setdefault(figure, f"片段 A{len(labels) + 1}")
        context = {
            "group": definition["group"],
            "split_id": definition["id"],
            "template_label": term,
            "site_label": position,
            "variables": definition["variables"],
            "nested": True,
        }
        paragraphs.append(
            {
                "text": f"在上述{position}的取值中，符合下列任一组取值的片段如{term}所示。",
                "role": "limit",
                "fragment_edit": context,
            }
        )
        rows = dict.fromkeys(tuple(option_values(item)) for item in definition["options"])
        for index, values in enumerate(rows, 1):
            terms = []
            for variable, value in zip(definition["variables"], values, strict=True):
                if value is None:
                    name = "H"
                elif not value.strip():
                    name = "待核对"
                else:
                    name = short_skeletal_name(value) or labels.setdefault(value, f"片段 A{len(labels) + 1}")
                terms.append(f"{variable}为{name}")
            paragraphs.append(
                {"text": f"{index}）{'，'.join(terms)}。", "role": "limit", "fragment_edit": context}
            )
        paragraphs.extend(nested_definition_paragraphs(definition, children, labels))
    return paragraphs


def _peeled_sub_paragraphs(var_gen, labels, *, lead="在一些实施方案中，", include_self_mid=True):
    """Emit colleague-style mid-layer parent skeletons and recursive R1a -> R1b -> R1c paragraphs."""
    out = []

    def resolve_term(smi):
        simple = SUBSTITUENT_NAMES.get(re.sub(r"\[\*:\d+\]", "[*]", smi))
        if simple == "氢":
            return "H"
        if simple == "不存在":
            return "不存在"
        name = short_skeletal_name(smi) or short_substituent_name(smi)
        if name:
            return name
        return labels.setdefault(smi, f"片段 A{len(labels) + 1}")

    def alt(items):
        items = list(dict.fromkeys(items))
        if not items:
            return ""
        return "、".join(items[:-1]) + "或" + items[-1] if len(items) > 1 else items[0]

    def emit_mid_layer(var_label, peeled_layer, has_h=False):
        if not peeled_layer or not peeled_layer.get("peel_count"):
            return
        all_terms = [resolve_term(smi) for smi in peeled_layer.get("all_parents", ())]
        if has_h and "H" not in all_terms:
            all_terms.append("H")
        sub_terms = list(
            dict.fromkeys(resolve_term(smi) for smi in peeled_layer.get("substituted_parents", ()))
        )
        if not all_terms or not sub_terms:
            return
        sub_var = peeled_layer["sub_variable"]
        verb = "选自" if len(all_terms) > 1 else "为"
        each = "各自独立地" if len(sub_terms) > 1 else ""
        sub_phrase = (
            "和".join(sub_terms) if len(sub_terms) <= 2 else "、".join(sub_terms[:-1]) + "和" + sub_terms[-1]
        )
        out.append(
            {
                "text": f"{lead}{var_label}{verb}{alt(all_terms)}，所述{sub_phrase}{each}任选地被{sub_var}取代。",
                "role": "limit",
            }
        )

    if include_self_mid:
        emit_mid_layer(var_gen["variable"], var_gen.get("peeled_layer"), has_h=var_gen.get("has_h", False))

    for sub_var in var_gen.get("sub_variables", ()):
        if sub_var.get("l3_categories") and sub_var.get("l3_sentence"):
            out.append({"text": sub_var["l3_sentence"], "role": "upper-limit"})
        if sub_var.get("source") == "peeled":
            if sub_var.get("peeled_layer"):
                emit_mid_layer(
                    sub_var["variable"], sub_var["peeled_layer"], has_h=sub_var.get("has_h", False)
                )
            else:
                terms = [resolve_term(smi) for smi in sub_var.get("concrete_smiles", ())]
                if sub_var.get("has_h") and "H" not in terms:
                    terms.append("H")
                if terms:
                    verb = "选自" if len(terms) > 1 else "为"
                    out.append({"text": f"{lead}{sub_var['variable']}{verb}{alt(terms)}。", "role": "limit"})
    return out


def preferred_l3_sentence(var_gen, preferred_names):
    """Build a patent-guided preferred narrowing sentence preserving substitution permissions."""
    if not var_gen or not preferred_names:
        return ""
    by_name = {cat["name"]: cat for cat in var_gen.get("l3_categories", ())}
    chosen = [by_name[name] for name in preferred_names if name in by_name]
    if not chosen or len(chosen) >= len(var_gen.get("l3_categories", ())):
        return ""
    names = [cat["name"] for cat in chosen]
    alt = "、".join(names[:-1]) + "或" + names[-1] if len(names) > 1 else names[0]
    verb = "优选自" if len(names) > 1 else "优选为"
    body = f"在一些实施方案中，{var_gen['variable']}{verb}{alt}"
    perm_groups = defaultdict(list)
    for cat in chosen:
        subs = tuple(cat.get("substituted_by") or ())
        if subs:
            perm_groups[subs].append(cat["name"])
    clauses = []
    for subs, cat_names in perm_groups.items():
        if len(cat_names) == 1:
            target, each = f"所述{cat_names[0]}", ""
        elif len(cat_names) == 2:
            target, each = f"所述{cat_names[0]}和{cat_names[1]}", "各自独立地"
        else:
            target = "所述" + "、".join(cat_names[:-1]) + "和" + cat_names[-1]
            each = "各自独立地"
        sub_text = "、".join(subs[:-1]) + "或" + subs[-1] if len(subs) > 1 else subs[0]
        clauses.append(f"{target}{each}任选地被{sub_text}取代")
    if clauses:
        body += "，" + "；".join(clauses)
    return body + "。"


def _site_definition_entries(
    combinations, labels, upper=(), *, core=None, site_names=None, site_generalization=None, site_plans=None
):
    """List each site's observed values as (kind, site_num, paragraph) entries."""
    names = site_names or {}
    gen_map = site_generalization or {}
    plan_map = site_plans or {}
    atoms, sites = defaultdict(dict), defaultdict(dict)
    for part in dict.fromkeys(part for combo in combinations for part in combo):
        if is_atom_variable(part):
            position, value = part.split("=", 1)
            atoms[int(position[1:])][value] = None
        else:
            positions = fragment_sites(part)
            if len(positions) > 1:
                order = fragment_endpoint_order(part)
                positions = order if set(order) == set(positions) else ()
            simple = SUBSTITUENT_NAMES.get(re.sub(r"\[\*:\d+\]", "[*]", part))
            term = {"氢": "H", "不存在": "不存在"}.get(simple)
            if term is None and len(positions) == 1:
                term = short_substituent_name(part)
            if term is None and len(positions) == 2:
                term = bridge_label(part, core)
            if term is None:
                term = labels.setdefault(part, f"片段 A{len(labels) + 1}")
            sites[positions].setdefault(term, set()).add(part)

    def sort_terms(raw_terms):
        return sorted(
            raw_terms,
            key=lambda option: (
                0
                if option == "H"
                else 1
                if (option != "不存在" and not option.startswith("片段 A"))
                else 2
                if option.startswith("片段 A")
                else 3
            ),
        )

    def text_fragment_map(positions, options, chosen_terms):
        mapped = {}
        for term in chosen_terms:
            if term in {"H", "不存在"} or term.startswith("片段 A"):
                continue
            smiles_set = options.get(term)
            if smiles_set and len(smiles_set) == 1:
                smiles = next(iter(smiles_set))
                mapped[term] = {"label": term, "smiles": smiles, "sites": list(positions)}
        return mapped or None

    def alternatives(values):
        values = list(values)
        return "、".join(values[:-1]) + "或" + values[-1] if len(values) > 1 else values[0]

    def display(site):
        return names.get(site, f"R{site}")

    lead = "在一些实施方案中，"
    entries = [
        (
            "x",
            position,
            {
                "text": f"{lead}X{position}为{alternatives(atoms[position])}。",
                "role": "limit",
                "scope_terms": [f"X{position}={value}" for value in atoms[position]],
            },
        )
        for position in sorted(atoms)
    ]
    definitions = defaultdict(list)
    nested_children = defaultdict(list)
    for definition in upper:
        if parent_id := definition.get("parent_id"):
            nested_children[parent_id].append(definition)
        else:
            definitions[definition["site"]].append(definition)
    for positions in sorted(sites, key=lambda value: (len(value), value)):
        options = sites[positions]
        label = "、".join(display(site) for site in positions)
        var_gen = gen_map.get(positions[0]) if len(positions) == 1 else gen_map.get(tuple(positions))
        site_plan = plan_map.get(positions[0]) if len(positions) == 1 else None
        if len(positions) == 1 and var_gen and var_gen.get("l3_categories"):
            if var_gen.get("split_clauses"):
                for clause in var_gen["split_clauses"]:
                    entries.append(("r", positions[0], {"text": clause["sentence"], "role": "upper-limit"}))
            elif var_gen.get("l3_sentence"):
                entries.append(("r", positions[0], {"text": var_gen["l3_sentence"], "role": "upper-limit"}))
            if site_plan and site_plan.get("preferred_l3"):
                pref_sentence = preferred_l3_sentence(var_gen, site_plan["preferred_l3"])
                if pref_sentence:
                    entries.append(("r", positions[0], {"text": pref_sentence, "role": "upper-limit"}))
        elif len(positions) > 1 and var_gen and var_gen.get("l3_categories") and var_gen.get("l3_sentence"):
            entries.append(("bridge", None, {"text": var_gen["l3_sentence"], "role": "upper-limit"}))
        if len(positions) == 1 and definitions[positions[0]]:
            site_num = positions[0]
            remaining = sort_terms(options)
            partitioned = False
            for definition in definitions[site_num]:
                mapped = {term_key(row["smiles"]) for option in definition["options"] for row in option["fragments"]}
                matched = [term for term in remaining if {term_key(part) for part in options[term]} <= mapped]
                if not matched:
                    continue
                variables = "和".join(definition.get("variables", [label + "a"]))
                group = upper_definition_paragraphs(definition, labels, site_names=names)
                if definition.get("source") == "manual" and definition.get("id"):
                    context = {
                        "group": definition["group"],
                        "split_id": definition["id"],
                        "template_label": labels[definition["figure"]],
                        "site_label": label,
                        "variables": definition["variables"],
                    }
                    for paragraph in group:
                        paragraph["fragment_edit"] = context
                if partitioned:
                    group[0]["text"] = group[0]["text"].replace(lead, "在另一些实施方案中，", 1)
                entries.extend(("r", site_num, para) for para in group)
                if definition.get("id"):
                    entries.extend(
                        ("r", site_num, para)
                        for para in nested_definition_paragraphs(definition, nested_children, labels)
                    )
                matched_para = {
                    "text": f"{lead}上述含{variables}的{label}基团具体选自{alternatives(matched)}。",
                    "role": "limit",
                    "scope_terms": sorted({part for term in matched for part in options[term]}),
                }
                if tf := text_fragment_map(positions, options, matched):
                    matched_para["text_fragments"] = tf
                entries.append(("r", site_num, matched_para))
                remaining = [term for term in remaining if term not in matched]
                partitioned = True
            if partitioned:
                if remaining:
                    phrase = (
                        f"{label}不存在"
                        if remaining == ["不存在"]
                        else f"{label}选自{alternatives(remaining)}"
                    )
                    rem_para = {
                        "text": f"在另一些实施方案中，{phrase}。",
                        "role": "limit",
                        "scope_terms": sorted({part for term in remaining for part in options[term]}),
                    }
                    if tf := text_fragment_map(positions, options, remaining):
                        rem_para["text_fragments"] = tf
                    entries.append(("r", site_num, rem_para))
                if var_gen:
                    entries.extend(
                        ("r", site_num, para)
                        for para in _peeled_sub_paragraphs(var_gen, labels, lead=lead, include_self_mid=False)
                    )
                continue
        if len(positions) == 1 and var_gen and (var_gen.get("peeled_layer") or var_gen.get("sub_variables")):
            entries.extend(
                ("r", positions[0], para)
                for para in _peeled_sub_paragraphs(var_gen, labels, lead=lead, include_self_mid=True)
            )
        if not positions:
            phrase = f"{alternatives(options)}的连接位置待核对"
            entries.append(("bridge", None, {"text": f"{lead}{phrase}。", "role": "limit"}))
        elif len(positions) > 1:
            phrase = f"连接{label}的基团选自{alternatives(options)}"
            if any(name.startswith("片段 A") for name in options):
                phrase += f"（图中波浪线端自左至右依次连接{label}）"
            para = {
                "text": f"{lead}{phrase}。",
                "role": "limit",
                "scope_terms": sorted({part for parts in options.values() for part in parts}),
            }
            if tf := text_fragment_map(positions, options, options):
                para["text_fragments"] = tf
            entries.append(("bridge", None, para))
        elif len(options) == 1 and "不存在" in options:
            phrase = f"{label}不存在"
            entries.append(
                (
                    "r",
                    positions[0],
                    {"text": f"{lead}{phrase}。", "role": "limit", "scope_terms": sorted(options["不存在"])},
                )
            )
        else:
            values = sort_terms(options)
            phrase = f"{label}选自{alternatives(values)}"
            para = {
                "text": f"{lead}{phrase}。",
                "role": "limit",
                "scope_terms": sorted({part for term in values for part in options[term]}),
            }
            if tf := text_fragment_map(positions, options, values):
                para["text_fragments"] = tf
            entries.append(("r", positions[0], para))
    return entries


def site_definition_paragraphs(
    combinations, labels, upper=(), *, core=None, site_names=None, site_generalization=None, site_plans=None
):
    """List each site's observed values, keeping a bridging fragment intact."""
    return [
        para
        for _, _, para in _site_definition_entries(
            combinations,
            labels,
            upper,
            core=core,
            site_names=site_names,
            site_generalization=site_generalization,
            site_plans=site_plans,
        )
    ]


def linked_formula_content(
    combinations,
    core,
    layout,
    fragment_labels,
    linked_figures,
    definitions=(),
    *,
    group_name,
    site_names=None,
    site_generalization=None,
    site_plans=None,
):
    names = site_names if site_names is not None else core_site_labels(core)

    def display(site_num):
        return names.get(site_num, f"R{site_num}")

    other_bonds = linked_r_outer_bonds(core, layout)
    other_sites = Counter(other_bonds.keys())
    matches, mappings, issues = {}, [], []
    valid_ordinary = []
    linked_hydrogen = defaultdict(bool)
    linked_bonds = defaultdict(set)
    linked_text_values = defaultdict(dict)  # site_num -> {chinese_name: smiles}
    linked_groups = defaultdict(
        lambda: defaultdict(dict)
    )  # site_num -> (extra_sites, order) -> {label: None}
    scope_values = defaultdict(lambda: defaultdict(set))

    for index, combo in enumerate(combinations, 1):
        try:
            values, ordinary = split_linked_r_values(combo)
            molecules = validate_linked_r_values(layout, values, other_bonds)
            external = {
                site: tuple(port for port in fragment_sites(value) if port in other_bonds)
                for site, value in values.items()
            }
            occupied = Counter(port for ports in external.values() for port in ports)
            occupied.update(site for part in ordinary for site in fragment_sites(part))
            if occupied != other_sites:
                raise ValueError("其余取代基须逐一对应未拆分的 R 位，请核对原来的整段片段是否已替换。")
            # Validate a full row before any of its values enter the shared vocabulary.
            orders = {
                site: linked_figure_order(value, layout[site], external[site], names)
                for site, value in values.items()
            }
        except ValueError as exc:
            message = re.sub(r"\bR([1-9]\d*)\b", lambda match: display(int(match[1])), str(exc))
            issues.append(f"第 {index} 组取值 · {message}")
            continue

        for site, ports in layout.items():
            site_num = int(site[1:])
            site_disp = display(site_num)
            value = values[site]
            fragment = molecules[site]
            if fragment.GetNumAtoms() == 2 and any(
                atom.GetAtomicNum() == 1 and not atom.GetIsotope() for atom in fragment.GetAtoms()
            ):
                linked_hydrogen[site_num] = True
                mappings.append((site_disp, "氢", value))
                scope_values[site_num]["H"].add(f"{site}={value}")
                continue
            if (direct := direct_bond_type(fragment)) is not None:
                bond_name = DIRECT_BONDS[direct]
                linked_bonds[site_num].add(bond_name)
                mappings.append((site_disp, bond_name, value))
                scope_values[site_num][bond_name].add(f"{site}={value}")
                continue
            extra_sites = external[site]
            if not extra_sites:
                short = (
                    short_substituent_name(value)
                    if len(ports) == 1
                    else short_skeletal_name(value)
                    if len(ports) == 2
                    else None
                )
                if short:
                    linked_text_values[site_num][short] = value
                    mappings.append((site_disp, short, value))
                    scope_values[site_num][short].add(f"{site}={value}")
                    continue
            label = fragment_labels.setdefault(value, f"片段 A{len(fragment_labels) + 1}")
            linked_figures.add(value)
            linked_groups[site_num][(extra_sites, orders[site])][label] = None
            mappings.append((site_disp, label, value))
            scope_values[site_num][label].add(f"{site}={value}")

        valid_ordinary.append(ordinary)
        ordinary_fragments, _ = fragment_definitions([ordinary], fragment_labels, core=core)
        for part in ordinary:
            if not is_atom_variable(part):
                sites, label = ordinary_fragments[part]
                mappings.append(("、".join(display(site) for site in sites), label, part))
        matches[combo] = str(index)

    def alternatives(values):
        values = list(values)
        return "、".join(values[:-1]) + "或" + values[-1] if len(values) > 1 else values[0]

    # Build clean per-site paragraphs: X sites first, then all single R sites (ordinary + linked) in numeric order, then bridges.
    paragraphs = []
    ordinary_entries = (
        _site_definition_entries(
            valid_ordinary,
            fragment_labels,
            definitions,
            core=core,
            site_names=names,
            site_generalization=site_generalization,
            site_plans=site_plans,
        )
        if valid_ordinary
        else []
    )
    ordinary_x = [para for kind, _, para in ordinary_entries if kind == "x"]
    ordinary_single = defaultdict(list)
    for kind, site_num, para in ordinary_entries:
        if kind == "r" and site_num is not None:
            ordinary_single[site_num].append(para)
    ordinary_bridges = [para for kind, _, para in ordinary_entries if kind == "bridge"]

    paragraphs.extend(ordinary_x)

    linked_site_nums = sorted(int(site[1:]) for site in layout)
    all_single_nums = sorted(set(ordinary_single) | set(linked_site_nums))
    for site_num in all_single_nums:
        if site_num in ordinary_single:
            paragraphs.extend(ordinary_single[site_num])
        if site_num not in linked_site_nums:
            continue
        var_gen = (site_generalization or {}).get(site_num)
        site_plan = (site_plans or {}).get(site_num)
        if var_gen and var_gen.get("l3_categories"):
            if var_gen.get("split_clauses"):
                for clause in var_gen["split_clauses"]:
                    paragraphs.append({"text": clause["sentence"], "role": "upper-limit"})
            elif var_gen.get("l3_sentence"):
                paragraphs.append({"text": var_gen["l3_sentence"], "role": "upper-limit"})
            if site_plan and site_plan.get("preferred_l3"):
                pref_sentence = preferred_l3_sentence(var_gen, site_plan["preferred_l3"])
                if pref_sentence:
                    paragraphs.append({"text": pref_sentence, "role": "upper-limit"})
        if var_gen and (var_gen.get("peeled_layer") or var_gen.get("sub_variables")):
            paragraphs.extend(_peeled_sub_paragraphs(var_gen, fragment_labels, include_self_mid=True))
        site = display(site_num)
        has_h = linked_hydrogen[site_num]
        bonds = [name for name in DIRECT_BONDS.values() if name in linked_bonds[site_num]]
        text_vals = linked_text_values[site_num]
        groups_here = linked_groups[site_num]
        if not groups_here and not has_h and not bonds and not text_vals:
            continue
        # Separate regular entries (no extra outer R sites) from bridged entries.
        regular = [(order, list(lbls)) for (extra, order), lbls in groups_here.items() if not extra]
        bridged = [(extra, order, list(lbls)) for (extra, order), lbls in groups_here.items() if extra]
        text_frag_entries = {
            name: {"label": name, "smiles": val, "sites": list(fragment_sites(val)), "linked_value": True}
            for name, val in text_vals.items()
        }
        emitted = False
        if regular:
            for idx, (order, lbls) in enumerate(regular):
                lead = "在另一些实施方案中，" if emitted else "在一些实施方案中，"
                items = list(lbls)
                attached_tf = None
                if idx == 0 and len(regular) == 1:
                    prefix = []
                    if has_h:
                        prefix.append("H")
                        has_h = False
                    prefix.extend(bonds)
                    bonds = []
                    if text_vals:
                        prefix.extend(text_vals.keys())
                        attached_tf = text_frag_entries
                        text_vals = {}
                    items = prefix + items
                verb = "选自" if len(items) > 1 else "为"
                para = {
                    "text": f"{lead}{site}{verb}{alternatives(items)}{direction_note(order)}。",
                    "role": "limit",
                    "scope_terms": sorted({part for item in items for part in scope_values[site_num][item]}),
                    "fragment_edit": {
                        "group": group_name,
                        "linked_site": site_num,
                        "site_label": site,
                        "connections": order,
                    },
                }
                if attached_tf:
                    para["text_fragments"] = attached_tf
                paragraphs.append(para)
                emitted = True
        plain_items = []
        if has_h:
            plain_items.append("H")
        plain_items.extend(bonds)
        if text_vals:
            plain_items.extend(text_vals.keys())
        if plain_items:
            lead = "在另一些实施方案中，" if emitted else "在一些实施方案中，"
            verb = "选自" if len(plain_items) > 1 else "为"
            para = {
                "text": f"{lead}{site}{verb}{alternatives(plain_items)}。",
                "role": "limit",
                "scope_terms": sorted(
                    {part for item in plain_items for part in scope_values[site_num][item]}
                ),
            }
            if text_vals:
                para["text_fragments"] = text_frag_entries
                para["fragment_edit"] = {"group": group_name, "linked_site": site_num, "site_label": site}
            paragraphs.append(para)
            emitted = True
        for extra, order, lbls in bridged:
            lead = "在另一些实施方案中，" if emitted else "在一些实施方案中，"
            joint = "、".join(display(n) for n in sorted((site_num, *extra)))
            verb = "选自" if len(lbls) > 1 else "为"
            paragraphs.append(
                {
                    "text": f"{lead}连接{joint}的基团{verb}{alternatives(lbls)}{direction_note(order)}。",
                    "role": "limit",
                    "scope_terms": sorted({part for item in lbls for part in scope_values[site_num][item]}),
                    "fragment_edit": {
                        "group": group_name,
                        "linked_site": site_num,
                        "site_label": site,
                        "connections": order,
                    },
                }
            )
            emitted = True

    paragraphs.extend(ordinary_bridges)
    return paragraphs, matches, list(dict.fromkeys(mappings)), issues

"""Every displayed variable must designate one position within its own formula."""

from collections import Counter

from markush.chemistry import atom_variable_count, core_site_labels, molecule, substituent_variable_label
from markush.claims.upper_layering import UPPER_PORT
from markush.chem.sites import site_display_name


def _template_matches(definition):
    """Check the labels the drawing renderer will use, including their mapped positions."""
    custom = definition.get("custom_variables")
    if custom and any(alias and alias != name for alias, name in zip(custom, definition["variables"])):
        return False  # A later prune would silently switch to the stale alias.
    figure = molecule(definition.get("figure"))
    if figure is None:
        return False
    visible = sorted((a.GetAtomMapNum(), substituent_variable_label(a))
                     for a in figure.GetAtoms() if not a.GetAtomicNum())
    expected = [(1, ""), *enumerate(definition["variables"], UPPER_PORT)]
    return visible == expected


def variable_locations(group):
    """Display names are local to a formula. Keep atom indices in the displayed figure's order."""
    x_count = atom_variable_count(group)
    figures = [(group["core"], x_count, False)]
    figures.extend((item["figure"], 0, True) for item in group.get("sub_definitions", ()) if item.get("figure"))
    for smiles, xs, child in figures:
        mol = molecule(smiles)
        if mol is None:
            continue
        for atom in mol.GetAtoms():
            port = atom.GetAtomMapNum()
            if child:
                if atom.GetAtomicNum() or port < UPPER_PORT:
                    continue
                name = substituent_variable_label(atom)
            elif not atom.GetAtomicNum() and port:
                name = site_display_name(atom)
            elif atom.GetAtomicNum() and 1 <= port <= xs:
                name = f"X{port}"
            else:
                continue
            if name:
                yield name, {"figure": smiles, "atom": atom.GetIdx(), "x_sites": xs, "child": child}


def occupied_names(group):
    names = set(core_site_labels(group["core"]).values())
    names.update(f"X{i+1}" for i in range(atom_variable_count(group)))
    for item in group.get("sub_definitions", ()):
        names.update(item["variables"])
    return names


def available_r(group, extra=()):
    taken = occupied_names(group).union(extra)
    taken.update(f"R{i}" for i in core_site_labels(group["core"]))
    return next((f"R{i}" for i in range(1, 1000) if f"R{i}" not in taken), None)


def group_name_issues(group):
    definitions = group.get("sub_definitions", ())
    # A normalized core without CX labels has only numbered R positions.
    if not definitions and "|" not in group["core"]:
        return
    names = Counter(core_site_labels(group["core"]).values())
    names.update(f"X{i+1}" for i in range(atom_variable_count(group)))
    for item in definitions:
        names.update(item["variables"])
    duplicates = sorted(name for name, count in names.items() if count > 1)
    if duplicates:
        yield {"group": group["name"], "id": None, "line": None, "code": "variable_name_conflict",
               "sites": duplicates,
               "reason": f"通式 {group['name']} 中的变量名 {'、'.join(duplicates)} 重复，请为不同位置使用不同名称。"}
    for item in definitions:
        if item.get("source", "manual") == "manual" and not _template_matches(item):
            yield {"group": group["name"], "id": None, "line": None, "code": "sub_variable_label",
                   "sites": list(item["variables"]),
                   "reason": f"通式 {group['name']} 中的子变量 {'、'.join(item['variables'])} 与模板图的标注不一致，请核对拆分。"}


def naming_issues(rules):
    if rules.get("stage") != 1:
        return []
    return [issue for group in rules["groups"] for issue in group_name_issues(group)]

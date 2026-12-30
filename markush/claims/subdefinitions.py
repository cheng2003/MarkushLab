"""Read the finite manual split clauses as printed, including their template references."""
import re
from collections import defaultdict

from markush.chemistry import core_site_labels, molecule
from markush.revisions.mutations import term_key
from markush.substituents.skeletal import short_skeletal_name
from .upper_layering import canonical, option_values


def _sentence(text):
    match = re.fullmatch(r"在(?:另)?一些实施方案中，(.+)。", text)
    if not match:
        raise ValueError("子变量定义的适用范围或标点不完整。")
    return match[1]


def _column(text, variable):
    match = re.fullmatch(re.escape(variable) + r"\s*(为|选自)(.+)", text)
    if not match:
        raise ValueError(f"子变量 {variable} 的名称或取值写法有误。")
    values = re.split("[、或]", match[2])
    if (match[1] == "为" and len(values) != 1) or len(set(values)) != len(values):
        raise ValueError(f"子变量 {variable} 的取值重复或限定关系不一致。")
    return set(values)


def _read_pairs(lines, variables, expected):
    remaining = set(expected)
    for number, text in enumerate(lines, 1):
        match = re.fullmatch(r"([1-9]\d*)）(.+)。", text)
        if not match or int(match[1]) != number:
            raise ValueError("子变量配对编号或标点有误。")
        terms = match[2].split("，")
        if len(terms) != len(variables):
            raise ValueError("子变量配对位置不完整。")
        values = []
        for name, term in zip(variables, terms, strict=True):
            if not term.startswith(name + "为"):
                raise ValueError(f"子变量 {name} 的配对位置有误。")
            values.append(term[len(name) + 1:])
        if tuple(values) not in remaining:
            raise ValueError(f"子变量第 {number} 组取值与实际配对不一致。")
        remaining.remove(tuple(values))
    if remaining:
        raise ValueError("正文遗漏了子变量的配对取值。")


def _read_columns(lines, variables, rows, legacy):
    if legacy is None:
        columns = [_sentence(text) for text in lines]
    else:
        # Older manual splits used the compact single-sentence upper-layer grammar.
        together = "、".join(variables[:-1]) + "和" + variables[-1]
        if len(variables) > 1 and legacy.startswith(together):
            suffix = legacy[len(together):]
            if not suffix.startswith(("均为", "各自独立地选自")):
                raise ValueError("正文未说明子变量是否独立取值。")
            shared = suffix.removeprefix("各自独立地").removeprefix("均")
            columns = [variable + shared for variable in variables]
        else:
            columns = legacy.split("；")
    if len(columns) != len(variables):
        raise ValueError("正文未完整列明各子变量的独立取值。")
    for index, name in enumerate(variables):
        if _column(columns[index], name) != {row[index] for row in rows}:
            raise ValueError(f"子变量 {name} 的正文与独立取值不一致。")


def read_manual_definitions(paragraphs, definitions, core, figures, short_name):
    """Use split IDs only to locate sentences. Require the visible words and mapped graph to agree."""
    manual = {item["id"]: item for item in definitions if item.get("source") == "manual"}
    if not manual:
        return []
    names = core_site_labels(core)
    blocks = defaultdict(list)
    concrete = {}
    for paragraph in paragraphs:
        split = paragraph.get("fragment_edit", {}).get("split_id")
        if split:
            if split not in manual or paragraph.get("role") != "limit":
                raise ValueError("子变量正文引用了未定义的拆分。")
            blocks[split].append(paragraph["text"])
        elif not paragraph.get("scope_terms"):
            raise ValueError("正文存在无法对应取值或拆分定义的限定。")
        elif "上述含" in paragraph["text"]:
            label = _sentence(paragraph["text"]).split("具体选自", 1)[0]
            if label in concrete:
                raise ValueError("同一子变量重复列出了母片段。")
            concrete[label] = {term_key(t) for t in paragraph["scope_terms"]}

    checked = []
    for key, item in manual.items():
        variables = item["variables"]
        parent = manual.get(item.get("parent_id"))
        if item.get("parent_id") and not parent:
            raise ValueError("嵌套子变量缺少对应的母定义。")
        position = (parent["variables"][item["parent_index"]] if parent else
                    names.get(item["site"], f"R{item['site']}"))
        template = figures.get(item["figure"])
        drawn, scaffold = molecule(item["figure"]), molecule(item["scaffold"])
        if not template or not drawn or not scaffold or canonical(drawn) != canonical(scaffold):
            raise ValueError(f"{position} 的子变量模板图与回拼骨架不一致。")
        if not blocks[key]:
            raise ValueError(f"{position} 缺少子变量定义。")
        heading, *lines = blocks[key]
        mode = item.get("display_mode")
        legacy = None
        if parent:
            if heading != f"在上述{position}的取值中，符合下列任一组取值的片段如{template}所示。":
                raise ValueError(f"{position} 的嵌套子变量与模板图引用不一致。")
        else:
            title = f"上述含{'和'.join(variables)}的{position}基团"
            fragments = {term_key(frag["smiles"]) for opt in item["options"] for frag in opt["fragments"]}
            if concrete.pop(title, None) != fragments:
                raise ValueError(f"{position} 的子变量与正文列举的母片段不一致。")
            stem = f"{position}选自{template}"
            sentence = _sentence(heading)
            if mode is None and not lines and sentence.startswith(stem + "，其中 "):
                legacy = sentence[len(stem + "，其中 "):]
                mode = "independent"
            elif sentence != stem + ("，其中子变量符合下列任一组取值" if mode == "paired" else ""):
                raise ValueError(f"{position} 的子变量配对方式或模板图引用有误。")

        def resolve(value):
            if value is None:
                return "H"
            label = short_skeletal_name(value) or (None if parent else short_name(value)) or figures.get(value)
            if not label:
                raise ValueError(f"{position} 的子变量取值缺少对应片段图。")
            return label

        rows = {tuple(resolve(value) for value in option_values(opt)) for opt in item["options"]}
        if parent or mode == "paired":
            _read_pairs(lines, variables, rows)
        else:
            _read_columns(lines, variables, rows, legacy)
        checked.append({**item, "display_mode": "paired" if parent else mode})
    if concrete:
        raise ValueError("正文含有无法对应拆分定义的母片段。")
    return checked

import json
import re
from hashlib import sha256
from itertools import product

from markush.chemistry import (ATOM_VARIABLE, DIRECT_BONDS, ELEMENT_VALUES, LINKED_R_VALUE, core_site_labels,
                        direct_bond_type, fragment_endpoint_order, labels, linked_r_layout, linked_r_outer_bonds, molecule)
from markush.chem.term_semantics import absent_site
from markush.substituents.skeletal import bridge_label


CHOICE_INTRO = "其中，各变量满足以下任一组限定。组内各项同时满足。"
COMBINATION_LIMIT_INTRO = "本式各变量的取值须符合下列任一组限定。每组内各项同时满足。"
APPLICABILITY_INTRO = "下列变量的取值须符合以下任一组条件。每组内各项同时满足，其他变量按本式原有定义取值。"
VACANCY_RULE = "仅当对应的连接原子为不带电且不带氢的芳香氮，且取值组合保持环系芳香性和原子价态时，该位置才可不存在。"
SHARED_SUFFIX = "，并满足下列任一项。"
PAIR_CONNECTIONS = "二价基团结构式的左、右波浪线端分别连接正文依次列明的两个 R 位。"

ATOM_TERM = re.compile(r"(X[1-9]\d*)为(.+)")
SINGLE_TERM = re.compile(r"(R[1-9]\d*)(?:为|选自)(.+)")
ABSENT_TERM = re.compile(r"(R[1-9]\d*)不存在")
BRIDGE_TERM = re.compile(r"(R[1-9]\d*(?:、R[1-9]\d*)+)由(.+)共同连接")
DIRECTED_BRIDGE_TERM = re.compile(r"(R[1-9]\d*(?:、R[1-9]\d*)+)由(.+)共同连接（图中波浪线端自左至右依次连接 (R[1-9]\d*(?:、R[1-9]\d*)+)）")
CHOICE = re.compile(r"([1-9]\d*)）(.+)")
SUBCHOICE = re.compile(r"（([1-9]\d*)）(.+)")


def rendered_digest(content):
    """Bind the checked claim sequence and the actual figure identities to an export."""
    data = [content["body"], content["fragments"]]
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def read_vacancy_rules(paragraphs, anchors, names):
    """Check the direction of each implication. N alone never implies vacancy."""
    expected = {names.get(site, f"R{site}"):x for site, x in anchors.items()}
    if not paragraphs or not paragraphs[-1]["text"].endswith(VACANCY_RULE):
        raise ValueError("正文缺少芳香氮位点的缺省条件。")
    lead = paragraphs[-1]["text"].removesuffix(VACANCY_RULE)
    if lead != "对于" + "、".join(expected) + "，":
        raise ValueError("正文缺省条件引用的位置与通式不一致。")
    remaining = {label:x for label,x in expected.items() if x is not None}
    for item in paragraphs[:-1]:
        match = re.fullmatch(r"当(.+)不存在时，X([1-9]\d*)须为N。", item["text"])
        if not match or remaining.pop(match[1], None) != int(match[2]):
            raise ValueError("缺省位置与相邻的原子变量不一致。")
    if remaining:
        raise ValueError("正文遗漏了缺省位置相邻的原子变量。")


def claim_text_rows(paragraphs):
    """Read the finite rule representation used for structural audit."""
    if len(paragraphs) == 1 and paragraphs[0]["role"] == "limit":
        text = paragraphs[0]["text"]
        if text.startswith("其中，") and text.endswith("。"):
            yield "1", text[3:-1]
            return
    if not paragraphs or paragraphs[0] != {"text": CHOICE_INTRO, "role": "intro"}:
        raise ValueError("组合限定缺少适用条件。")
    main = child = 0
    shared = ""
    for paragraph in paragraphs[1:]:
        role, text = paragraph["role"], paragraph["text"]
        if role == "subchoice":
            match = SUBCHOICE.fullmatch(text.removesuffix("。"))
            child += 1
            if not shared or not text.endswith("。") or not match or int(match[1]) != child:
                raise ValueError("子项编号或对应的共同限定有误。")
            yield f"{main}.{child}", shared + "，" + match[2]
            continue
        if shared and child < 2:
            raise ValueError("共同限定未列出完整子项。")
        main += 1
        child, shared = 0, ""
        match = CHOICE.fullmatch(text)
        if not match or int(match[1]) != main:
            raise ValueError("限定组编号有误。")
        if role == "choice-heading" and match[2].endswith(SHARED_SUFFIX):
            shared = match[2].removesuffix(SHARED_SUFFIX)
        elif role == "choice" and match[2].endswith("。"):
            yield str(main), match[2][:-1]
        else:
            raise ValueError("限定组的写法无法回读。")
    if shared and child < 2:
        raise ValueError("共同限定未列出完整子项。")


def fragment_terms(fragments, figures):
    lookup = {}
    for smiles, (sites, name) in fragments.items():
        if name.startswith("片段 A"):
            figure = figures.get(name)
            structure = molecule(figure["smiles"]) if figure else None
            if (not structure or figure["smiles"] != smiles or tuple(figure["sites"]) != sites
                    or dict(labels(structure)) != dict.fromkeys(sites, 1)):
                raise ValueError(f"{name} 的结构图或连接位与引用不一致。")
        key = (tuple(f"R{site}" for site in sites), name)
        if key in lookup:
            raise ValueError(f"{name} 对应多个取代基。")
        lookup[key] = smiles
    return lookup


def read_choices(text, required, fragments, *, pair_connections=False):
    choices, covered = [], set()
    for term in text.split("，"):
        direction = None
        if match := ATOM_TERM.fullmatch(term):
            sites = (match[1],)
            values = match[2].split("或")
            if any(value not in ELEMENT_VALUES for value in values):
                raise ValueError(f"{match[1]} 的原子取值无效。")
            parts = [f"{match[1]}={value}" for value in values]
        elif match := ABSENT_TERM.fullmatch(term):
            sites = (match[1],)
            parts = [fragments.get((sites, "不存在"))]
            if None in parts:
                raise ValueError(f"{match[1]} 未定义不存在的连接方式。")
        elif match := DIRECTED_BRIDGE_TERM.fullmatch(term) or BRIDGE_TERM.fullmatch(term) or SINGLE_TERM.fullmatch(term):
            sites = tuple(match[1].split("、"))
            parts = [fragments.get((sites, name)) for name in re.split("[、或]", match[2])]
            if None in parts:
                raise ValueError(f"{match[1]} 引用了未定义的取代基或错误的连接位。")
            if match.lastindex == 3:
                direction = tuple(match[3].split("、"))
            elif len(sites) == 2 and pair_connections:
                direction = sites
        else:
            raise ValueError("存在无法回读的变量限定。")
        if len(sites) > 1 and any(tuple(f"R{i}" for i in fragment_endpoint_order(part)) != direction for part in parts):
            raise ValueError(f"{'、'.join(sites)} 的图示端点顺序与正文不一致或未定义。")
        if len(set(sites)) != len(sites) or covered.intersection(sites):
            raise ValueError("同一限定组内重复定义变量。")
        covered.update(sites)
        choices.append(parts)
    if covered != required:
        if missing := required - covered:
            raise ValueError(f"限定组缺少 {'、'.join(sorted(missing))} 的取值定义。")
        raise ValueError(f"限定组包含通式图未定义的变量 {'、'.join(sorted(covered - required))}。")
    return choices


def audit_formula_text(sites, fragments, combinations, paragraphs, figures):
    """Verify that the emitted words define exactly the recorded whole combinations."""
    required = set(sites)
    lookup = fragment_terms(fragments, figures)
    remaining = set(combinations)
    matched = {}
    pair_connections = bool(paragraphs and paragraphs[0] == {"text": PAIR_CONNECTIONS, "role": "notation"})
    if pair_connections:
        paragraphs = paragraphs[1:]
    for index, text in claim_text_rows(paragraphs):
        for parts in product(*read_choices(text, required, lookup, pair_connections=pair_connections)):
            combo = tuple(sorted(parts))
            if combo not in remaining:
                raise ValueError(f"限定组 {index} 写出了额外或重复的取值组合。")
            remaining.remove(combo)
            matched[combo] = index
    if remaining:
        raise ValueError(f"正文漏写 {len(remaining)} 组已列取值组合。")
    return matched


def _read_linked_order(value, connections, external, site):
    multiple = sum(p["atom_index"] is not None for p in connections) > 1
    targets = {}
    for p in connections:
        target = p["target"]
        if multiple and p["atom_index"] is not None:
            target = f"骨架端点 {p['port']}"
        elif target.startswith("R") and target[1:].isdigit():
            target = site(int(target[1:]))
        targets[p["port"]] = target
    targets.update({port: site(port) for port in external})
    order = fragment_endpoint_order(value)
    if len(order) != len(targets) or set(order) != targets.keys():
        raise ValueError("片段图存在缺失或未定义的波浪线端点。")
    return tuple(targets[port] for port in order)


def _limit_figure_orders(values_by_site, core, figures):
    """Resolve actual cut marks and destination labels independently of the writer."""
    names = core_site_labels(core) if core is not None else {}
    layout = linked_r_layout(core) if core is not None else {}
    outer = linked_r_outer_bonds(core, layout) if core is not None else {}

    def site(number):
        return names.get(number, f"R{number}")

    directions = {}
    for label, options in values_by_site.items():
        for name, part in options.items():
            if not name.startswith("片段 A"):
                continue
            link = LINKED_R_VALUE.fullmatch(part)
            value = link[2] if link else part
            fragment = molecule(value)
            if fragment is None or not figures or figures.get(value) != name:
                raise ValueError("组合限定引用的结构图与取值不一致。")
            ports = labels(fragment)
            if link:
                if link[1] not in layout:
                    raise ValueError("组合限定中的相连变量在通式中不存在。")
                external = [p for p in ports if p in outer]
                occupied = sorted([int(link[1][1:]), *external])
                order = _read_linked_order(value, layout[link[1]], external, site)
            else:
                occupied = sorted(ports)
                ends = fragment_endpoint_order(value)
                if sorted(ends) != occupied:
                    raise ValueError("组合限定的片段图未完整标出连接端点。")
                order = tuple(map(site, ends))
            shown = "、".join(map(site, occupied))
            if label != (shown if len(occupied) == 1 else f"连接{shown}的基团"):
                raise ValueError("组合限定的图示位置与通式不一致。")
            if len(order) > 1:
                directions[part] = order
    return directions


def read_combination_limits(paragraphs, values_by_site, combinations, *, local=False, core=None, figures=None):
    """Read the emitted OR of AND conditions and check its whole combinations."""
    if not paragraphs or paragraphs[0]["text"] != (APPLICABILITY_INTRO if local else COMBINATION_LIMIT_INTRO):
        raise ValueError("正文缺少组合限定的适用条件。")
    lookups = {label + verb: (label, options) for label, options in values_by_site.items()
               for verb in ("为", "选自")}
    directions = _limit_figure_orders(values_by_site, core, figures)
    prefixes = sorted(lookups, key=len, reverse=True)
    remaining = set(combinations)
    matched = []
    for number, paragraph in enumerate(paragraphs[1:], 1):
        text = paragraph["text"]
        match = CHOICE.fullmatch(text.removesuffix("。"))
        if not text.endswith("。") or not match or int(match[1]) != number:
            raise ValueError("组合限定编号或写法有误。")
        choices = []
        used = set()
        for condition in match[2].split("，"):
            prefix = next((item for item in prefixes if condition.startswith(item)), None)
            if prefix is None:
                raise ValueError("组合限定引用了通式中无法辨认的变量。")
            label, options = lookups[prefix]
            values, separator, tail = condition[len(prefix):].partition("（图中波浪线端自左至右依次连接")
            if separator and not tail.endswith("）"):
                raise ValueError("组合限定的端点顺序说明不完整。")
            order = tuple(tail[:-1].split("、")) if separator else ()
            names = values.split("或")
            if label in used or any(name not in options for name in names):
                raise ValueError("组合限定重复定义变量或引用了未列出的取值。")
            if any(directions.get(options[name], ()) != order for name in names):
                raise ValueError(f"{label} 的组合限定未写明正确的图示端点顺序。")
            used.add(label)
            choices.append([options[name] for name in names])
        for parts in product(*choices):
            combo = tuple(sorted(parts))
            if combo not in remaining:
                raise ValueError(f"第 {number} 组限定包含额外或重复的取值组合。")
            remaining.remove(combo)
            matched.append(combo)
    if remaining:
        raise ValueError(f"组合限定遗漏 {len(remaining)} 组允许的取值。")
    return matched


def read_site_terms(paragraphs, core, layout, figures, short_name):
    """Resolve visible finite site sentences independently of the combination prose.

    Scope metadata supplies the candidate vocabulary, never evidence of what
    the sentence actually says. Manual templates have separate child checks.
    """
    names = core_site_labels(core)
    outer = linked_r_outer_bonds(core, layout)
    seen = set()

    def site(number):
        return names.get(number, f"R{number}")

    def resolve(part):
        if atom := ATOM_VARIABLE.fullmatch(part):
            return "X" + atom[1], atom[2], ()
        if vacant := absent_site(part):
            return site(vacant), "不存在", ()
        link = LINKED_R_VALUE.fullmatch(part)
        value = link[2] if link else part
        fragment = molecule(value)
        if fragment is None:
            raise ValueError("正文引用了无法解读的取值。")
        ports = labels(fragment)
        if link:
            number = int(link[1][1:])
            external = [p for p in ports if p in outer]
            occupied = sorted([number, *external])
        else:
            occupied = sorted(ports)
        if not occupied:
            raise ValueError("正文有取值缺少连接位置。")
        direction = ()
        if len(occupied) == 1:
            label = site(occupied[0])
        else:
            if not link:
                occupied = fragment_endpoint_order(value)
                direction = tuple(map(site, occupied))
            label = "连接" + "、".join(map(site, occupied)) + "的基团"
            if not link and len(occupied) == 2 and (short := bridge_label(value, core)):
                return label, short, ()
        if len(occupied) == 1:
            if fragment.GetNumAtoms() == 2 and any(a.GetAtomicNum() == 1 and not a.GetIsotope()
                                                   for a in fragment.GetAtoms()):
                return label, "H", ()
            if link and (bond := direct_bond_type(fragment)) is not None:
                return label, DIRECT_BONDS[bond], ()
            if simple := short_name(value, len(layout[link[1]]) if link else 1):
                return label, simple, ()
        if link:
            direction = _read_linked_order(value, layout[link[1]], external, site)
        if value not in figures:
            raise ValueError(f"{label} 的取值缺少对应结构图。")
        return label, figures[value], direction

    for paragraph in paragraphs:
        terms = paragraph.get("scope_terms")
        if not terms:
            continue
        text = paragraph["text"]
        start = re.match(r"在(?:另)?一些实施方案中，", text)
        if not start or not text.endswith("。"):
            raise ValueError("逐位限定的适用范围或标点不完整。")
        text = text[start.end():-1]
        lookup = {}
        positions, directions = set(), set()
        for part in terms:
            label, value, order = resolve(part)
            positions.add(label)
            lookup.setdefault(value, []).append(part)
            if order:
                directions.add(order)
        if len(positions) != 1 or len(directions) > 1:
            raise ValueError("同一句中混用了不同位点或连接方向。")
        label, = positions
        if directions:
            order, = directions
            suffix = ("（波浪线端连接" if len(order) == 1 else "（图中波浪线端自左至右依次连接") + "、".join(order) + "）"
            if not text.endswith(suffix):
                raise ValueError(f"{label} 的图示端点顺序与正文不一致。")
            text = text.removesuffix(suffix)
        if text == label + "不存在":
            alternatives = ["不存在"]
        else:
            name = re.escape(label)
            match = re.fullmatch(rf"(?:{name}(?:为|选自)|上述含.+的{name}基团具体选自)(.+)", text)
            if not match:
                raise ValueError(f"{label} 的变量名或取值写法与通式不一致。")
            alternatives = re.split("[、或]", match[1])
        if set(alternatives) != lookup.keys() or len(alternatives) != len(lookup):
            raise ValueError(f"{label} 的逐位正文与实际取值不一致。")
        for value in alternatives:
            seen.update(lookup[value])
    return seen

import re
from itertools import product

from .chemistry import ELEMENT_VALUES, fragment_endpoint_order, labels, molecule


CHOICE_INTRO = "其中，各变量满足以下任一组限定。组内各项同时满足。"
COMBINATION_LIMIT_INTRO = "本式各变量的取值须符合下列任一组限定。每组内各项同时满足。"
SHARED_SUFFIX = "，并满足下列任一项。"
PAIR_CONNECTIONS = "二价基团结构式的左、右波浪线端分别连接正文依次列明的两个 R 位。"

ATOM_TERM = re.compile(r"(X[1-9]\d*)为(.+)")
SINGLE_TERM = re.compile(r"(R[1-9]\d*)(?:为|选自)(.+)")
ABSENT_TERM = re.compile(r"(R[1-9]\d*)不存在")
BRIDGE_TERM = re.compile(r"(R[1-9]\d*(?:、R[1-9]\d*)+)由(.+)共同连接")
DIRECTED_BRIDGE_TERM = re.compile(r"(R[1-9]\d*(?:、R[1-9]\d*)+)由(.+)共同连接（图中波浪线端自左至右依次连接 (R[1-9]\d*(?:、R[1-9]\d*)+)）")
CHOICE = re.compile(r"([1-9]\d*)）(.+)")
SUBCHOICE = re.compile(r"（([1-9]\d*)）(.+)")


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


def read_combination_limits(paragraphs, values_by_site, combinations):
    """Read the emitted OR of AND conditions and check its whole combinations."""
    if not paragraphs or paragraphs[0]["text"] != COMBINATION_LIMIT_INTRO:
        raise ValueError("正文缺少组合限定的适用条件。")
    lookups = {label + verb: (label, options) for label, options in values_by_site.items()
               for verb in ("为", "选自")}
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
            names = condition[len(prefix):].split("或")
            if label in used or any(name not in options for name in names):
                raise ValueError("组合限定重复定义变量或引用了未列出的取值。")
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

"""Link final definitions and exported values back to the independent per-input chemistry audit."""
from collections import Counter, defaultdict
import re
import unicodedata

from markush.chemistry import atom_variable_count, chain_length_sites, core_site_labels, linked_r_layout, molecule
from markush.revisions.mutations import term_key
from markush.substituents.notation import short_substituent_name
from markush.storage import encode, fingerprint
from .joint_values import review_ring
from .status import is_confirmed
from .terms import connection_directions, value_text


def _signature(entries):
    return fingerprint(encode(sorted(Counter(entries).items())))


def display_value(value, degree=None):
    if degree and value["kind"] in {"repeat_zero", "single_bond", "hydrogen"}:
        return "单键（重复次数为 0）" if degree == 2 else "氢"
    if value["text"]:
        return value["text"]
    if (value["kind"] == "fragment" and not value["direction"] and len(value["sites"]) == 1
            and molecule(value["value"])):
        return short_substituent_name(value["value"])
    return None


def _entry(line, key, term, text, order, direction):
    entry = (line, key, term_key(term["term"]), term["kind"], tuple(term["sites"]), text or "", tuple(order), direction)
    return entry + (encode(term["ring"]),) if term.get("ring") else entry


def source_index(checked, groups):
    from markush.substituents.matching.site_equivalence import free_permutations

    layout = {g["name"]: (core_site_labels(molecule(g["core"])), linked_r_layout(molecule(g["core"])))
              for g in groups}
    rules = {g["name"]: g for g in groups}
    cores = {g["name"]: molecule(g["core"]) for g in groups}
    exchanges = {g["name"]: free_permutations(g) for g in groups}
    by_site = defaultdict(list)
    for row in checked["validation"]["rows"]:
        for assignment in row["assignments"]:
            for term in assignment["terms"]:
                if term["kind"] == "unresolved":
                    continue
                name = assignment["group"]
                if ring := review_ring(cores[name], term, rules[name], checked, row["id"],
                                       assignment["terms"], exchanges[name]):
                    term = dict(term, ring=ring)
                entry = _entry(row["line"], row["id"], term, value_text(term), *connection_directions(term, *layout[assignment["group"]]))
                for slot in dict.fromkeys(term["slots"]):
                    by_site[(assignment["group"], slot)].append(entry)
    return {key: _signature(values) for key, values in by_site.items()}


def verify_columns(columns):
    """Compare multisets, so one missing occurrence cannot be masked by a duplicate."""
    for column in columns:
        rows = []
        label = column["group"] + " · " + column["label"]
        for value in column["values"]:
            if (len(value["lines"]) != len(value["ids"]) or not value["lines"]
                    or column["label"] not in value["sites"]):
                raise ValueError(label + " 的归属或原始编号不完整。")
            term = value["term"]
            if value["kind"] == "atom" or term.startswith("R") and "=" in term:
                shown = term.partition("=")[0]+"="+value["value"]
            else:
                shown = value["value"]
            if term_key(shown) != term_key(term):
                raise ValueError(label + " 的片段结构或连接端与原值不一致。")
            if "display" in value and value["display"] != display_value(value, column.get("chain_degree")):
                raise ValueError(label + " 的显示名称与实际结构不一致。")
            rows.extend(_entry(line, key, value, value["text"], value["order"], value["direction"])
                        for line, key in zip(value["lines"], value["ids"], strict=True))
        if _signature(rows) != column["source_digest"]:
            raise ValueError(label + " 有片段缺失、重复或归入其他变量，已停止导出。")


def bind_sources(columns, checked, groups):
    # Include empty slots too. Losing a whole column would otherwise skip all
    # per-value checks for that variable.
    expected = Counter()
    chains = {}
    for index, group in enumerate(groups):
        chains[group["name"]] = (index, chain_length_sites(molecule(group["core"])))
        labels = core_site_labels(molecule(group["core"]))
        for number, label in labels.items():
            expected[(group["name"], f"R{number}", label)] += 1
        for number in range(1, atom_variable_count(group)+1):
            expected[(group["name"], f"X{number}", f"X{number}")] += 1
    actual = Counter((c["group"], c["slot"], c["label"]) for c in columns)
    if actual != expected:
        group, _, label = next(iter((expected-actual) or (actual-expected)))
        raise ValueError(f"{group} · {label} 的变量列缺失、重复或名称与通式不符。")
    sources = source_index(checked, groups)
    for column in columns:
        index, lengths = chains[column["group"]]
        if column["key"] != f'{index}/{column["slot"]}':
            raise ValueError("变量索引与通式顺序不一致。")
        if column["slot"].startswith("R") and (bounds := lengths.get(int(column["slot"][1:]))):
            column["chain_degree"] = bounds[2]
        column["source_digest"] = sources.get((column["group"], column["slot"]), _signature([]))
    verify_columns(columns)


def _wording(text):
    # Accept changes to presentation only. Replacing an enumerated value, qualifier or
    # connector cannot be certified by matching the same variable names.
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).rstrip("。")


def _excluded_values(block, columns):
    """Recognize only an explicit single-value restriction using unique names already in this column."""
    if block["section"] != "maximum" or len(block["columns"]) != 1 or block.get("conflict"):
        return {}
    column = columns[block["columns"][0]]
    observed = column["values"]
    names = [v.get("display") for v in observed]
    if any(v["kind"] == "fragment" and v.get("text") for v in observed):
        # A compact skeletal label alone cannot establish a manual exclusion.
        return {}
    if not all(names) or len(set(names)) != len(names) or any(v["pending"] or v["direction"] for v in observed):
        return {}
    label = column["label"]
    sentence = _wording(block["text"])
    allowed = next((n for n in names if sentence in {f"其中,{label}仅为{n}", f"{label}仅为{n}"}), None)
    if not allowed:
        return {}
    return {line:f"{label} 实际为{v['display']}，人工上位范围仅列{allowed}"
            for v in observed if v["display"] != allowed for line in v["lines"]}


def assess_final(view, covered):
    sheet = view["check"]
    all_lines = {r["line"] for r in view["rows"]}
    affected = set()
    changes = []
    conflicts = defaultdict(list)
    columns = {c["key"]: c for c in view["variables"]}
    groups = {c["key"]: c["group"] for c in view["variables"]}
    if view["orphans"] or not sheet["text_audit"]["ok"]:
        affected.update(all_lines)
    for block in view["blocks"]:
        if not block.get("conflict") and _wording(block["text"]) == _wording(block["system"]):
            continue
        labels = {groups[c] for c in block["columns"]}
        if block["section"] == "definition":
            raw = view["engine"]["body"][block["source"]]
            scoped = raw.get("fragment_edit", {}).get("group")
            labels = {scoped} if scoped else set()
        lines = {row["line"] for row in view["rows"] if not labels or labels.intersection(row["groups"])}
        changes.append(dict(key=block["key"], section=block["section"], columns=block["columns"], lines=sorted(lines)))
        for line, message in _excluded_values(block,columns).items():
            conflicts[line].append(message)
        affected.update(lines)
    results = Counter()
    for row in view["rows"]:
        if not is_confirmed(row):
            status = "结构或位置待核对"
        elif row["line"] in conflicts:
            status = "人工范围与实际值不一致，" + "，".join(conflicts[row["line"]])
        elif row["line"] in affected:
            status = "正文需人工复核"
        elif row["id"] in covered:
            status = "定义与核验依据一致"
        elif not sheet["complete"]:
            status = "范围尚未核完"
        else:
            status = "未确认覆盖"
        row["wording"] = status
        results[status] += 1
    confirmed = results["定义与核验依据一致"]
    sheet["final"] = dict(confirmed=confirmed, pending=len(view["rows"])-confirmed,
                          changes=changes, counts=dict(results))

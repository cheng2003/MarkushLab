"""Shared Word layout for observed combinations. Source bonds use the import's atom order."""
from collections import defaultdict

from markush.chemistry import molecule
from markush.substituents.notation import short_skeletal_name


def figure_value(value):
    """Verified one-centre values are written as text. Joint rings keep their full image."""
    if value["kind"] in ("absent", "atom", "unresolved"):
        return None
    if value["kind"] == "fragment" and value.get("text") and not value.get("ring"):
        return None
    return value.get("ring", {}).get("figure", value["value"])


def _locations(rows):
    groups = defaultdict(list)
    for row in rows:
        bonds = "、".join(str(i+1) for i in row["bonds"])
        label = "原图键 " + bonds if bonds else "端点归属，无内部切键"
        groups[label].append(row["id"])
    return "　".join(label + ("（" + "、".join(ids) + "）" if len(groups) > 1 else "")
                    for label, ids in groups.items())


def append_fragments(doc, draw, selection):
    """Return independent paragraph tokens for the package audit, in actual reading order."""
    items, pending = selection
    if not items and not pending:
        return []
    manifest = []
    block = []

    def finish_block():
        # Let Word move a whole fragment to the next page when it fits there.
        # Do not chain different fragments or insert fixed page breaks.
        for paragraph in block[:-1]:
            paragraph.paragraph_format.keep_with_next = True
        block.clear()

    def line(text, level=None):
        p = doc.add_heading(text, level=level) if level else doc.add_paragraph(text)
        block.append(p)
        manifest.append((text, ()))

    def picture(smiles, tag, label, direction):
        mol = molecule(smiles)
        if mol is None:
            raise ValueError("完整片段或拆分结构无法绘制，已停止导出。")
        p = doc.add_paragraph()
        block.append(p)
        p.paragraph_format.keep_together = True
        p.add_run(label+"　").bold = True
        draw(doc, mol, 740, 360, 1.8, paragraph=p, description=tag, monochrome=True, substituent=True)
        p.add_run("　"+direction)
        manifest.append((label+"　\ufffc　"+direction, (tag,)))

    line("完整片段与实际切口", 1)
    line("按本版已采用的组合列示。键号按各原始分子的导入顺序从 1 开始。")
    for item in items:
        ref = f"{item['formula_label']} · {item['group']} · {item['reference']}"
        stem = f"fragment/{item['keys'][0]}/{item['id']}"
        count = sum(len(p["sources"]) for p in item["plans"])
        line(f"{ref}　{'、'.join(item['labels'])}　共 {count} 次", 2)
        picture(item["structure"], stem+"/whole", "完整片段", item["direction"])
        for i, plan in enumerate(item["plans"], 1):
            rows = plan["sources"]
            ids = "、".join(r["id"] for r in rows)
            line(f"切法 {i} · {len(rows)} 次 · 编号 {ids}")
            line(_locations(rows))
            notes = []
            for label in ("锁定", "人工选择", "按位置批选", "批量应用"):
                subset = [r["id"] for r in rows if (r["locked"] if label == "锁定" else r["origin"] == label)]
                if label == "按位置批选" and len(subset) == len(rows):
                    notes.append(label)
                elif subset and (label != "批量应用" or len(subset) < len(rows)):
                    notes.append(label+" "+"、".join(subset))
            if notes:
                line("　".join(notes))
            for part in plan["segments"]:
                tag = f"{stem}/{plan['id']}/{part['site']}"
                # This trace shows the actual cutting plan, including both port
                # positions. Pair the short value with its cut evidence here.
                name = short_skeletal_name(part["value"])
                label = part["label"] + ("　" + name if name else "")
                picture(part["value"], tag, label, part["direction"])
            for row in rows:
                if row["centers"]:
                    line(row["id"]+" · 原始手性 "+row["centers"])
        finish_block()
    for issue in pending:
        line(f"{issue['formula_label']} · {issue['group']} · {'、'.join(issue['labels'])}　完整片段或切口待核对")
        line("编号 "+"、".join(r["id"] for r in issue["sources"])+"。保留已知取值，未推断组合。")
        finish_block()
    return manifest


def definition_graphics(claims, columns, fragments, *, names=None):
    """Resolve only complete, audited series in one formula. Do not match names across claims."""
    from collections import Counter
    from markush.substituents.notation import _direction_note, short_divalent_name
    from markush.substituents.review.joint_values import display_columns
    from markush.revisions.mutations import term_key
    from markush.substituents.review.proof import display_value

    links, extras = {}, []
    def public(group):
        return group if names is None else names[group]

    shown = display_columns(columns)
    figures = {f["label"]: f for f in claims["fragments"]}
    for i, block in enumerate(claims["body"]):
        sources = block.get("fragment_sources")
        if not sources or block.get("role") != "limit":
            continue
        group = block["fragment_edit"]["group"]
        expected = Counter((term_key(figures[k]["smiles"]), identifier)
                           for k, entry in sources.items() for identifier in entry["input_ids"])
        for col in shown:
            if not col.get("joint") or col["group"] != group:
                continue
            original = next(c for c in columns if c["group"] == group and c["slot"] == col["slots"][0])
            entries = [v for v in original["values"] if v.get("ring", {}).get("slots") == col["slots"]]
            observed = Counter((term_key(v["term"]), identifier) for v in entries for identifier in v["ids"])
            # Never rewrite a mixed definition, a qualified clause or a manually edited paragraph.
            sites = col["label"].removesuffix("共同成环")
            lead = "在一些实施方案中，连接"+sites+"的基团"
            terms = list(sources)
            if len(terms) == 1:
                options = ("选自" + terms[0], "为" + terms[0])
            else:
                options = ("选自" + "、".join(terms[:-1]) + "或" + terms[-1],)
            suffix = _direction_note(sites.split("、")) + "。"
            if (not expected or expected != observed or block["text"] not in {lead + opt + suffix for opt in options}
                    or block.get("text_fragments") or block.get("scope_terms")):
                continue
            links[i] = f"在一些实施方案中，连接{sites}的基团与所连母核原子共同成环，见“{public(group)} · {col['label']}”的完整环图。"
            break

    linked = {key for item in fragments for key in item["keys"]}
    for col in shown:
        # Named values are already in the definition. Their sources remain in the optional audit.
        if not col.get("joint") or col["key"] in linked:
            continue
        for v in col["values"]:
            structure = figure_value(v)
            if not structure:
                continue
            short = display_value(v) or short_divalent_name(structure)
            extras.append(dict(key=col["key"], group=public(col["group"]), label=col["label"], id=v["id"],
                               ids=v["ids"], structure=structure, direction=v["direction"], name=short))
    return links, extras


def append_definitions(doc, draw, entries):
    if not entries:
        return []
    title = "共同成环结构图"
    doc.add_heading(title, level=1)
    manifest = [(title, ())]
    for item in entries:
        label = item["group"]+" · "+item["label"]
        if item["name"]:
            label += " · "+item["name"]
        caption = f"{label} · {len(item['ids'])} 次 · 编号 "+"、".join(item["ids"])
        doc.add_paragraph(caption).paragraph_format.keep_with_next = True
        manifest.append((caption, ()))
        tag = f"definition/{item['key']}#{item['id']}"
        p = doc.add_paragraph()
        draw(doc, molecule(item["structure"]), 740, 360, 1.8, paragraph=p,
             description=tag, monochrome=True, substituent=True)
        if item["direction"]:
            p.add_run(item["direction"])
        manifest.append(("\ufffc"+item["direction"], (tag,)))
    return manifest

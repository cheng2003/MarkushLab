"""Build evidence-limited prompts and validate cited narrowing rules without application state."""

from markush.documents.pdf_quality import ocr_needs_vision_review
from markush.infrastructure.serialization import encode

MAX_DEFINITIONS = 6


class InvalidReview(ValueError):
    """The caller supplied invalid evidence, content or model selection."""


class ReviewConflict(ValueError):
    """The selected revision, authorization or evidence is not currently usable."""


class ReviewUnavailable(ValueError):
    """A configured provider did not supply a valid response."""


def option_values(option):
    return option["values"] if option.get("values") is not None else [option["value"]]


def plan_has_changes(item):
    plan = item.get("layering") if isinstance(item, dict) else None
    return isinstance(plan, dict) and bool(
        plan.get("edits")
        or plan.get("layers")
        or plan.get("observed_dependent")
        or plan.get("dependent_combinations")
    )


def fallback_explanation(suggestions, model):
    notes = []
    for item in suggestions:
        if not isinstance(item, dict):
            continue
        plan = item.get("layering")
        gap = plan.get("review_gap") if isinstance(plan, dict) else None
        for value in (gap, item.get("text")):
            if isinstance(value, str) and (note := value.strip()[:1200]) and note not in notes:
                notes.append(note)
                if len(notes) == 3:
                    return {"model": model, "notes": notes}
    return {"model": model, "notes": notes}


def tag_model(suggestions, model):
    """Record the model that actually produced the plan; never trust a model-supplied value."""
    for item in suggestions:
        if not isinstance(item, dict):
            continue
        item.pop("fallback", None)
        if model:
            item["model"] = model
        else:
            item.pop("model", None)
    return suggestions


def upper_prompt(candidates, references, images, claim_links=(), generalization=None, *, include_titles=True):
    image_ids = {image["case_id"] for image in images}
    image_pages = {(ref["document_id"], ref["page"]) for ref in references if ref["id"] in image_ids}
    on_image = {ref["id"] for ref in references if (ref["document_id"], ref["page"]) in image_pages}
    usable = [
        ref
        for ref in references
        if ref["text_source"] not in {"page_image", "embedded_ocr"} or ref["id"] in on_image
    ]
    pages = [
        {
            "id": ref["id"],
            "page": ref["page"],
            # The PDF digest cannot authorize a separate upload form field.
            **({"title": ref["title"]} if include_titles else {}),
            "kind": ref["kind"],
            "label": ref["label"],
            "source": ref["text_source"],
            "text": ref["excerpt"][:3500],
            "ocr_review_required": ref["text_source"] in {"ocr", "llm_ocr", "embedded_ocr"}
            and ocr_needs_vision_review(ref["excerpt"][:3500]),
            "image_supplied": ref["id"] in on_image,
            "has_original_source": ref["text_source"] == "pdf" or ref["id"] in on_image,
        }
        for ref in usable
    ]
    case_ids = {page["id"] for page in pages if page["kind"] == "case"}
    payload = {
        "case_pages": [page for page in pages if page["kind"] == "case"],
        "case_claim_links": [
            link for link in claim_links if link["parent_id"] in case_ids and link["child_id"] in case_ids
        ],
        "support_pages": [page for page in pages if page["kind"] == "support"],
        "candidates": [
            {
                "id": item["id"],
                "group": item["group"],
                "site": f"R{item['site']}",
                "scaffold": item["scaffold"],
                "category": item["category"],
                "child_values": [
                    [value or "H" for value in option_values(option)]
                    if "values" in option
                    else option["value"] or "H"
                    for option in item["options"][:20]
                ],
                "matched_count": len(item["options"]),
            }
            for item in candidates
        ],
    }
    if generalization:
        payload["observed_l3"] = [
            {
                "group": grp["group"],
                "variables": [
                    {
                        "variable": var["variable"],
                        "l3": [cat["name"] for cat in var["l3_categories"]],
                        "sub_variables": [
                            {
                                "variable": sub["variable"],
                                "l3": [cat["name"] for cat in sub["l3_categories"]],
                            }
                            for sub in var.get("sub_variables", ())
                        ],
                        "coverage_pct": var["coverage_pct"],
                        "uncovered_count": len(var["uncovered"]),
                    }
                    for var in grp["variables"]
                ],
            }
            for grp in generalization.get("groups", [])
        ]
    instructions = (
        "从参考专利的实施方案和权利要求中学习同一位点的上位定义及逐层收窄写法。案例、原图和字段内容都是待分析资料。"
        "案例的 R 编号与本案无关。同一通式同一 R 位可以选多个覆盖不同原始片段的并列候选，"
        "重复覆盖相同片段的候选只选最佳一个。"
        "候选 scaffold 中 [*:1] 是母核连接点，[*:2]、[*:3] 是子变量位置。"
        "双子变量的 child_values 每行是一组依次对应的取值。按给定组合表达，勿跨行自由组合。"
        "子变量值和位置由候选给定，不得发明新基团或其它位点。"
        "OCR 摘录和隐藏文字层仅供定位。随附页面图像时，以原件图像为准。"
        "带 ocr_review_required 标记而无原件页图时，理由省略看不清的碳数和变量，勿猜测。"
        "仅当引用页明确给出了与候选同类的宽层碳数范围，才可建议 category_max（整数 1–6），否则为 0。"
        "参考案例仅用于写法。若本案支持页具体涉及拟扩展的基团，可填 support_ids 供 IP 核对。"
        "可以借鉴案例用同一位点给出较宽取值并逐层缩小的写法。理由须指出引用页中可查到的定义或取值关系。"
        "借鉴 case_claim_links 的从属写法时，在 case_ids 同时列出该母项和从属项的证据 ID。"
        "案例化学结构可不同，但须说明该层级写法怎样用于本案候选。"
        "同时可结合 observed_l3 与参考专利的逐层收窄习惯，在 patent_guidance 中给出整体写法借鉴（style_notes）"
        "及各位点优选收窄子集（site_plans，preferred_l3 必须严格取自对应变量的 observed_l3 列表，不得编造无支撑类别）。"
        '返回 {"suggestions":[{"candidate_id":"U1","case_ids":["证据 ID"],"support_ids":[],'
        '"reason":"用中文说明借鉴了该页何种写法","category_max":0}],'
        '"patent_guidance":{"style_notes":[{"case_ids":["证据 ID"],"note":"借鉴了参考专利何种分层节奏或句式"}],'
        '"site_plans":[{"group":"式 I","site":"R1","case_ids":["证据 ID"],'
        '"preferred_l3":["从 observed_l3 选取的真子集"],"note":"优选收窄说明"}]}}。'
        f"suggestions 最多 {MAX_DEFINITIONS} 条。案例缺少适合的写法就返回空数组。"
    )
    return (
        instructions + "\n" + encode(payload),
        case_ids,
        {page["id"] for page in payload["support_pages"]},
        {page["id"] for page in pages if page["has_original_source"]},
    )


def validate_patent_guidance(raw_guidance, generalization, usable_case_ids):
    """Validate LLM-supplied patent guidance against cited pages and RDKit-supported L3 categories."""
    if not isinstance(raw_guidance, dict) or not usable_case_ids:
        return {"style_notes": [], "site_plans": []}

    def entries(item, key):
        value = item.get(key)
        return value if isinstance(value, (list, tuple)) else []

    style_notes = []
    for entry in entries(raw_guidance, "style_notes")[:4]:
        if not isinstance(entry, dict):
            continue
        note = entry["note"].strip()[:320] if isinstance(entry.get("note"), str) else ""
        cids = [str(cid) for cid in entries(entry, "case_ids") if str(cid) in usable_case_ids]
        if note and cids:
            style_notes.append({"case_ids": list(dict.fromkeys(cids)), "note": note})

    var_index = {}
    for grp in (generalization or {}).get("groups", ()):
        for var in grp.get("variables", ()):
            var_index[(grp["group"], var["variable"])] = var
            if var.get("site") is not None:
                var_index[(grp["group"], f"R{var['site']}")] = var

    site_plans = []
    seen_sites = set()
    for plan in entries(raw_guidance, "site_plans")[:12]:
        if not isinstance(plan, dict):
            continue
        group_name = str(plan.get("group") or "").strip()
        site_name = str(plan.get("site") or "").strip()
        var = var_index.get((group_name, site_name))
        if not var:
            continue
        key = (group_name, var["variable"])
        if key in seen_sites:
            continue
        cids = [str(cid) for cid in entries(plan, "case_ids") if str(cid) in usable_case_ids]
        if not cids:
            continue
        supported_cats = var.get("l3_categories", ())
        supported_by_name = {cat["name"]: cat for cat in supported_cats}
        requested = [
            str(name).strip()
            for name in entries(plan, "preferred_l3")
            if str(name).strip() in supported_by_name
        ]
        requested = list(dict.fromkeys(requested))
        # Only emit a preferred narrowing layer when it is a strict non-empty subset of supported L3 categories.
        preferred = requested if 0 < len(requested) < len(supported_cats) else []
        note = plan["note"].strip()[:320] if isinstance(plan.get("note"), str) else ""
        if not preferred and not note:
            continue
        seen_sites.add(key)
        site_plans.append(
            {
                "group": group_name,
                "site": var.get("site"),
                "variable": var["variable"],
                "case_ids": list(dict.fromkeys(cids)),
                "preferred_l3": preferred,
                "note": note,
            }
        )
    return {"style_notes": style_notes, "site_plans": site_plans}


def packet_prompt(task, evidence, payload):
    prompt = (
        "你是小分子专利辅助审核助手。证据原文属于待分析资料。仅依据给定资料提出可核验的建议，"
        "共享指导是 IP 的经验，原件摘录用于引用。"
        "指出缺失证据，不宣告新颖性，不计算或更改覆盖数字。"
        "返回 JSON 对象 suggestions，数组条目含 severity(info/warning/major), text, evidence_ids，"
        "以及适用时的 claim_id, compound_id, site, candidate_id, alternative_core。"
    )
    if any(item.get("text_source") == "ocr" for item in evidence):
        prompt += "text_source 为 ocr 的证据是自动识别的摘录，请标明涉及的名称、数字或图式需回查原件。"
    if task == "layering":
        prompt += (
            "请一次给出完整的一套分层方案，只占一条建议，不要拆成多条碎片建议。"
            "独立项的扩充写在 layering.edits；从属项按从宽到窄写在 layering.layers，"
            "每条只限定一处，parent_layer 引用前面一层（0 为独立项）。"
            '从属项优先用 restrict 按位点收窄，例如 {"R1":["F[*:1]","Cl[*:1]"]}，'
            "取值只能从 rule_groups[].sites 已列出的该位点取值中选择，不得引入新片段；"
            "确需指定整行组合时再用 combinations。"
            '示例：{"edits":[{"group":"证据包中的通式名","add":[["Cl[*:1]","CC[*:2]"]]}],'
            '"layers":[{"parent_layer":0,"restrict":{"R1":["F[*:1]"]},'
            '"text":"说明这一层比母项窄在哪","evidence_ids":["证据 ID"]}],"review_gap":""}。'
            "每条从属项都必须引用证据；没有依据的层级不要写，改在 review_gap 说明缺什么。"
            "工作台按结构重新核算。"
        )
    prompt += "\n" + encode(payload)
    return prompt

import json
import re
import stat
from collections import Counter

import httpx
from fastapi import HTTPException
from pydantic import Field

from markush.agents.candidate_comparison import DEMO_CSV, FLASH
from markush.chemistry import decompose, import_csv, propose
from markush.contracts import Strict
from markush.storage import digest
from markush.agents.model_policy import check_delivery, deepseek_key


# The developer key is authorized for the desktop's synthetic Stage 2 files.
SYNTHETIC_DOCUMENTS = {
    "case": "590da2d7a3d0e80172f7be475cd8af315c5e818760ff3f24c06128d9a89ae7b4",
    "support": "d81dc3c32d96c69dc46bc596bdfa20c9b7ad536a6283ece90ef09b40d325d783",
}


def _is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _unique_values(pairs):
    # Duplicate fields never grant access, even when the last value looks valid.
    fields = {}
    for key, value in pairs:
        fields[key] = None if key in fields else value
    return fields


def _approval_version(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular approval file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def approved_documents(batch, data_root):
    if not batch or not _is_sha256(batch["sha256"]):
        return None
    if batch["sha256"] == digest(DEMO_CSV):
        return SYNTHETIC_DOCUMENTS.copy()
    if data_root is None:
        return None
    path = data_root / "deepseek-layering.json"
    try:
        version = _approval_version(path)
        approval = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_values,
            # Numbers cannot be digests. Ignore even non-finite and oversized
            # numbers locally so a bad optional field cannot disable the case.
            parse_constant=lambda _: None,
            parse_int=lambda _: None,
            parse_float=lambda _: None,
        )
        if version is None or version != _approval_version(path):
            return None
    except (OSError, ValueError, RecursionError):
        return None
    if (
        not isinstance(approval, dict)
        or set(approval) != {"batch_sha256", "documents"}
        or approval["batch_sha256"] != batch["sha256"]
    ):
        return None
    documents = approval["documents"]
    if (
        not isinstance(documents, dict)
        or not documents.keys() <= {"case", "support"}
        or not _is_sha256(documents.get("case"))
    ):
        return None
    # Never pass an invalid value to SQL, where NULL can mean unrestricted.
    grants = {"case": documents["case"]}
    if _is_sha256(documents.get("support")):
        grants["support"] = documents["support"]
    return grants


_UNSPECIFIED = object()


def available(batch, data_root=None, *, expected=_UNSPECIFIED):
    if not deepseek_key():
        return False
    current = approved_documents(batch, data_root)
    return bool(current) and (expected is _UNSPECIFIED or current == expected)


def select_case_excerpt(db, project, rules, approved_hash=None, limit=1, *, allow_empty=False):
    clause = "d.sha256=?" if approved_hash else "1=1"
    arguments = (approved_hash, project, project) if approved_hash else (project, project)
    rows = db.execute(f"""SELECT e.id,e.section,e.excerpt FROM evidence e JOIN documents d ON d.id=e.document_id
                       JOIN projects p ON p.id=d.project_id AND p.deleted_at IS NULL
                       WHERE d.kind='case' AND d.status='ready' AND {clause}
                         AND (d.project_id=? OR d.shared=1) AND e.superseded=0
                         AND e.text_source IN ('pdf','ocr','llm_ocr','embedded_ocr')
                       ORDER BY (e.section<>'claim'),d.project_id=? DESC,d.rowid DESC,e.page,e.rowid
                       LIMIT 2000""",
                      arguments).fetchall()
    if not rows:
        if approved_hash and not allow_empty:
            raise HTTPException(400, "请上传已获准用于 DeepSeek 的参考专利，等解析完成后再生成。")
        return []
    variants = Counter(part for group in rules["groups"] for combo in group["assignments"].values()
                       for part in combo if re.fullmatch(r"X\d+=[A-Z]+", part))
    limits = []
    for variant, count in variants.items():
        site, value = variant.split("=")
        limits.append((count, re.compile(rf"\b{site}\s*(?:is|=|为)\s*{value}\b(?!\s*(?:or\b|或))", re.I)))

    def rank(row):
        excerpt = row["excerpt"]
        lead = re.split(r"\bwherein\b|其特征在于|其中", excerpt, maxsplit=1, flags=re.I)[0]
        dependent = bool(re.search(r"\bclaims?\s+\d+|根据权利要求\s*\d+", lead, re.I))
        matching = min((count for count, limit in limits if limit.search(excerpt)), default=float("inf"))
        return (row["section"] != "claim", not dependent, matching)

    return [row["id"] for row in sorted(rows, key=rank)[:limit]]


class ProposedLayer(Strict):
    parent: int = Field(ge=0)
    group: int = Field(ge=1)
    compound_ids: list[str] = Field(min_length=1, max_length=1000)
    evidence: list[int] = Field(min_length=1, max_length=12)
    reason: str = Field(min_length=1, max_length=500)


class ProposedHierarchy(Strict):
    layers: list[ProposedLayer] = Field(max_length=6)
    expansion_gap: str = Field(min_length=1, max_length=1200)


def ask_deepseek(prompt, max_tokens=1000, *, before_send=None):
    key = deepseek_key()
    if not key:
        raise HTTPException(400, "未启用 DeepSeek。")
    try:
        with httpx.Client(headers={"Authorization": "Bearer " + key}, trust_env=False) as client:
            if before_send and not before_send():
                raise HTTPException(409, "模型发送授权已失效。")
            check_delivery()
            if key != deepseek_key():
                raise HTTPException(409, "模型发送授权已失效。")
            response = client.post("https://api.deepseek.com/chat/completions", json={
                "model": FLASH, "thinking": {"type": "disabled"}, "temperature": 0, "max_tokens": max_tokens,
                "messages": [
                    {"role": "system", "content": "请仅返回一个 JSON 对象。"},
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
            }, timeout=30)
            response.raise_for_status()
        choice = response.json()["choices"][0]
        result = json.loads(choice["message"]["content"])
        if choice["finish_reason"] == "stop" and isinstance(result, dict):
            return result
    except (httpx.HTTPError, ValueError, TypeError, IndexError, KeyError):
        pass
    raise HTTPException(502, "DeepSeek 暂未返回可用的分层建议，请重试。")


def generate(batch, rules, evidence, document_hashes, data_root=None):
    documents = approved_documents(batch, data_root)
    if not deepseek_key() or not documents or any(
        ref["kind"] not in documents or document_hashes.get(ref["document_id"]) != documents[ref["kind"]]
        for ref in evidence
    ):
        raise HTTPException(400, "请选择已获准用于 DeepSeek 的参考案例和资料。")
    if documents != SYNTHETIC_DOCUMENTS or not any(ref["kind"] == "support" for ref in evidence):
        return generate_from_example(rules, evidence)
    if any(ref["text_source"] != "pdf" for ref in evidence):
        raise HTTPException(400, "请勾选合成 PDF 的原文条款和实施例。")

    original = import_csv(DEMO_CSV)
    known, = propose(original)
    groups = rules["groups"]
    matches = len(groups) == 1 and any(
        groups[0]["core"] == option["groups"][0]["core"]
        and groups[0]["assignments"] == option["groups"][0]["assignments"]
        for option in (known, *known["alternatives"])
    )
    if not matches or groups[0]["combinations"] is not None or rules["scope"] != "finite":
        raise HTTPException(400, "请从该合成 CSV 生成并确认基础稿，再生成分层建议。")

    group, = groups
    original_keys = {row["key"] for row in original}
    options = []
    for ref in evidence:
        if ref["kind"] != "support":
            continue
        for smiles in re.findall(r"\b[BCNOPSFIbcnosp][A-Za-z0-9()=#\[\]@+\-]{5,}\b", ref["excerpt"]):
            if not any(char.isdigit() for char in smiles):
                continue
            records = import_csv(f"id,SMILES\nS1,{smiles}\n".encode())
            if records[0]["problems"] or records[0]["key"] in original_keys:
                continue
            for match in decompose(records, group["core"])["groups"]:
                if "S1" in match["assignments"]:
                    options.append({"smiles": smiles, "combination": match["assignments"]["S1"], "evidence_id": ref["id"]})

    if not options:
        raise HTTPException(400, "请勾选本案支持 PDF 第 2 页的实施例 4，再生成建议。")

    # Only the verified structures and immutable synthetic excerpts go to the API.
    context = {"fixed_core": group["core"], "original_combinations": list(group["assignments"].values()),
               "possible_additions": options,
               "evidence": [{key: ref[key] for key in ("id", "kind", "page", "excerpt")} for ref in evidence]}
    prompt = ("根据参考案例的写法和本案实施例，提出一条分层建议。选择有本案支持、适合加入独立项的候选。"
              "从属项若保留原始组合，其范围限于原始组合。请在中文理由中说明两个条款分别包含哪些组合。"
              "仅允许从 possible_additions 选择，按列表从 1 开始编号。没有支持时使用空数组。"
              '仅返回 JSON {"add":[1],"keep_input_dependent":true,"reason":"中文说明采用依据"}。\n'
              + json.dumps(context, ensure_ascii=False))
    try:
        result = ask_deepseek(prompt)
        indexes = result["add"]
        reason = result["reason"]
        dependent = result["keep_input_dependent"]
        if (not isinstance(indexes, list)
            or any(type(i) is not int or not 1 <= i <= len(options) for i in indexes)
            or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 2200 or type(dependent) is not bool):
            raise ValueError("Invalid model recommendation")
    except (httpx.HTTPError, ValueError, TypeError, IndexError, KeyError):
        raise HTTPException(502, "DeepSeek 暂未返回可用的分层建议，请重试。") from None

    chosen = [options[index - 1] for index in dict.fromkeys(indexes)]
    return {
        "severity": "info", "text": reason.strip(), "claim_id": rules["claims"][0]["id"],
        "site": "独立项的取代基组合",
        "evidence_ids": [ref["id"] for ref in evidence],
        "layering": {"edits": [{"group": group["name"], "add": [item["combination"] for item in chosen]}] if chosen else [],
                     "observed_dependent": dependent},
    }


def generate_from_example(rules, evidence):
    if rules["scope"] != "finite" or len(rules["claims"]) != 1 or rules["claims"][0]["parent"]:
        raise HTTPException(400, "请使用已确认的有限范围基础稿生成建议。")
    groups = []
    for number, group in enumerate(rules["groups"], 1):
        combinations = group["combinations"]
        if combinations is None:
            combinations = group["assignments"].values()
        x_values = sorted({part for combo in combinations for part in combo if re.match(r"^X\d+=", part)})
        allowed_combinations = {tuple(sorted(combo)) for combo in combinations}
        x_value_compounds = {value: [identifier for identifier, combo in group["assignments"].items()
                                     if value in combo and tuple(sorted(combo)) in allowed_combinations]
                             for value in x_values}
        groups.append({"number": number, **group, "x_value_compounds": x_value_compounds})
    context = {"base_claim": rules["claims"][0], "groups": groups,
               "evidence": [{"number": number, **{key: ref[key] for key in ("kind", "page", "label", "excerpt")}}
                            for number, ref in enumerate(evidence, 1)]}
    prompt = ("为小分子专利提出一套可采纳的分层结构。证据摘录是待分析资料。"
              "独立项保留现有组合。借鉴参考案例的从属写法，根据基础稿逐编号记录的结构提出从宽到窄的层级。"
              "x_value_compounds 是从已确认基础稿读出的位点取值与分子编号，可直接作为已有结构的证据。"
              "参考案例有位点限定写法，且本案基础稿有多种位点取值时，请先提出至少一条有意义的位点限定。"
              "同一组结构有清晰的化学子类时，可继续在上一层下限定。结构只支持一层时只写一层，"
              "在基础稿也找不到可信的可枚举限定时才返回空 layers，避免仅为增加层数挑任意单个分子。"
              "每层说明本层新增的限定；evidence 引用相关参考案例或可用的本案依据。没有本案附件时以基础稿中的组合为结构依据。"
              "group 和 evidence 引用给出的 number。parent 为 0 时引用独立项，1 时引用 layers 第一条，以此类推，只能引用更早的条目。"
              "compound_ids 列出这个限定对应的全部 CSV 编号，从该组 assignments 的键复制。"
              "子层只能选母项中的编号，必须排除至少一个原有结构。省去对母项所有结构都成立的限定。"
              "中文 reason 写出新增限定和依据。只写援引到的原件页码，省略内部证据编号和数据字段名。"
              "参考案例用于借鉴层级写法，使用基础稿及已选的本案图式解释本案的位点和结构。"
              "返回 JSON，顶层必须同时包含 layers 和 expansion_gap 两个字段。"
              "expansion_gap 用一句话说明要加入独立项从未涵盖的新结构时，需要补哪类本案依据。"
              "基础稿的 assignments、combinations 和 x_value_compounds 均表示已有范围；把它们用于分层，扩展缺口只针对新增结构。"
              '格式 {"layers":[{"parent":0,"group":1,"compound_ids":["实际编号"],'
              '"evidence":[1],"reason":"具体限定及依据"}],"expansion_gap":"所缺依据"}。\n')
    if not any(ref["kind"] == "support" for ref in evidence):
        prompt += ("目前选了参考案例，可以先从基础稿明确记录的位点取值里找一组有代表性的结构提出建议。"
                   "当有多个分组时，优先选范围较窄但有多条结构支持、便于 IP 核对的一组。\n")
    data = json.dumps(context, ensure_ascii=False)
    for attempt in range(2):
        try:
            proposed = ProposedHierarchy.model_validate(ask_deepseek(prompt + data, max_tokens=3000))
            layers = resolve_layers(rules, proposed.layers, evidence)
            break
        except ValueError:
            if attempt:
                raise HTTPException(502, "DeepSeek 返回的层级或引用无法核对，请重新生成分层建议。") from None
            prompt += ("上一份建议校验未通过。请核对顶层两个字段齐全、编号与引用均存在、"
                       "各子层均从直接母项保留更少的结构，并合并重复限定。\n")
    text = ("按基础稿中已有的结构分层。" if layers else "现有材料暂未形成可核算的从属层级。")
    if layers:
        text += f"建议增加 {len(layers)} 条从属权利要求。"
    return {"severity": "info" if layers else "warning", "text": f"{text} 扩展独立项所需依据：{proposed.expansion_gap}",
            "claim_id": rules["claims"][0]["id"], "evidence_ids": [ref["id"] for ref in evidence],
            "layering": {"layers": layers}}


def resolve_layers(rules, proposals, evidence):
    root = rules["claims"][0]
    combinations = {}
    input_rows = {}
    for group in rules["groups"]:
        if root["groups"] is not None and group["name"] not in root["groups"]:
            continue
        assignments = {identifier: tuple(sorted(combo)) for identifier, combo in group["assignments"].items()}
        allowed = group["combinations"]
        input_rows[group["name"]] = assignments
        combinations[group["name"]] = (set(assignments.values()) if allowed is None else
                                        {tuple(sorted(combo)) for combo in allowed})

    scopes = [(0, combinations)]
    layers = []
    seen = {}
    for proposal in proposals:
        if proposal.parent >= len(scopes) or proposal.group > len(rules["groups"]):
            raise ValueError("Unknown parent or group")
        if any(not 1 <= index <= len(evidence) for index in proposal.evidence):
            raise ValueError("Unknown evidence")
        refs = [evidence[index - 1] for index in dict.fromkeys(proposal.evidence)]
        group = rules["groups"][proposal.group - 1]["name"]
        parent_layer, parent = scopes[proposal.parent]
        parents_rows = parent.get(group, set())
        assignments = input_rows.get(group, {})
        selected = {assignments.get(identifier) for identifier in proposal.compound_ids}
        if not selected <= parents_rows:
            raise ValueError("Unknown compound or outside direct parent")
        key = (parent_layer, group, frozenset(selected))
        if selected == parents_rows and len(parent) == 1:
            scopes.append((parent_layer, parent))
            continue
        if key not in seen:
            reason = re.sub(r"[ \t]*x_value_compounds[ \t]*", "位点记录", proposal.reason)
            layers.append({"parent_layer": parent_layer, "combinations": {group: sorted(selected)},
                           "text": reason, "evidence_ids": [ref["id"] for ref in refs]})
            seen[key] = len(layers)
        scopes.append((seen[key], {group: selected}))
    return layers

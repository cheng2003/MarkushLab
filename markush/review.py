from fastapi import Depends, HTTPException
from pydantic import ValidationError

from . import contracts as c
from . import layering_models
from . import workbuddy_sdk
from .case_retrieval import PREVIEW_LIMIT, guided_preview
from .chemistry import molecule
from .deepseek_layering import FLASH, approved_documents, generate as generate_deepseek_layering, select_case_excerpt
from .managed_agents import WorkBuddyAPIError, available as workbuddy_api_available, request_suggestions
from .export import claim_content, fragment_sites
from .layering import program_layering
from .routes import access, evidence_rows, scoped
from .storage import audit, decode, encode, now, uid
from .work import coverage_snapshot, independent_expanded, range_comparison


def plan_has_changes(item):
    plan = item.get("layering") if isinstance(item, dict) else None
    return isinstance(plan, dict) and bool(plan.get("edits") or plan.get("layers")
                                          or plan.get("observed_dependent") or plan.get("dependent_combinations"))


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


def site_values(group, limit=60):
    """List the fragment values that already exist at each single-attachment site."""
    combos = group["combinations"] if group["combinations"] is not None else list(group["assignments"].values())
    seen = {}
    for combo in combos:
        for part in combo:
            sites = fragment_sites(part)
            if len(sites) == 1:
                values = seen.setdefault(f"R{sites[0]}", [])
                if part not in values:
                    values.append(part)
    return {site: values[:limit] for site, values in sorted(seen.items())}


def auto_evidence_ids(db, project, rules, case_limit=2, support_limit=2):
    """Pick the closest reference clauses and the project's own support pages without user selection."""
    ids = list(select_case_excerpt(db, project, rules, limit=case_limit))
    rows = db.execute("""SELECT e.id FROM evidence e JOIN documents d ON d.id=e.document_id
                         WHERE d.kind='support' AND d.status='ready' AND d.project_id=?
                           AND e.text_source IN ('pdf','ocr')
                         ORDER BY (e.section<>'example'), e.page, e.rowid LIMIT ?""",
                      (project, support_limit)).fetchall()
    ids.extend(row["id"] for row in rows)
    return ids


def layering_provider(data_root=None):
    if workbuddy_api_available(data_root):
        return "workbuddy_api"
    if workbuddy_sdk.available():
        return "workbuddy_sdk"
    return "deepseek"


def resolve_layering_model(provider, requested):
    """Only the WorkBuddy SDK route can switch models; the other routes pin their model."""
    if provider != "workbuddy_sdk":
        if requested:
            raise HTTPException(400, "当前分层接口的模型由 WorkBuddy Agent 或 DeepSeek 固定配置，不能切换。")
        return None
    model = requested or layering_models.DEFAULT_MODEL
    if not layering_models.allowed(model):
        raise HTTPException(400, "请选择工作台列出的 WorkBuddy 模型。")
    return model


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


def validate_layering_adoption(db, project, packet, opinion, applied):
    suggestion = decode(opinion["body"])
    if (suggestion.get("layering") or {}).get("review_gap"):
        raise HTTPException(409, "请先补足建议中注明的复核依据。")
    refs = evidence_rows(db, project, suggestion["evidence_ids"])
    kinds = {item["kind"] for item in refs}
    if "case" not in kinds:
        raise HTTPException(400, "采纳分层意见需要引用参考案例。")
    rules = decode(applied["data"])
    if applied["stage"] != 2 or suggestion["claim_id"] not in {claim["id"] for claim in rules["claims"]}:
        raise HTTPException(400, "请选择包含该条款的分层草稿版本。")
    descendant = db.execute("""
        WITH RECURSIVE lineage(id,parent_id) AS (
            SELECT id,parent_id FROM revisions WHERE project_id=? AND id=?
            UNION ALL SELECT r.id,r.parent_id FROM revisions r JOIN lineage l ON r.id=l.parent_id WHERE r.project_id=?
        )
        SELECT 1 FROM lineage WHERE id=?
    """, (project, applied["id"], project, packet["revision_id"])).fetchone()
    if not descendant:
        raise HTTPException(400, "应用版本须沿用意见所核对的草稿。")
    for item in refs:
        field = "case_evidence_ids" if item["kind"] == "case" else "support_evidence_ids"
        if item["id"] not in rules[field]:
            raise HTTPException(400, "应用版本需关联该意见引用的案例与本案依据。")
    result = db.execute("SELECT status,result FROM jobs WHERE project_id=? AND kind='coverage' AND target=?",
                        (project, applied["id"])).fetchone()
    if not result or result["status"] != "done":
        raise HTTPException(409, "请等待应用版本重算后再记录采纳。")
    outcome = decode(result["result"])
    if outcome["issues"] or outcome["pending"] or outcome["unassigned_ids"] or outcome.get("claim_blockers") or outcome["missing_ids"] or (
            outcome["scope"] == "finite" and (
                not outcome["complete"] or outcome["claim_issues"])):
        raise HTTPException(409, "请先处理应用版本的回拼、覆盖或从属范围问题。")
    if "support" not in kinds:
        base = scoped(db, "revisions", project, packet["revision_id"])
        records = decode(scoped(db, "batches", project, base["batch_id"])["records"])
        before = coverage_snapshot(db, project, base, records)
        after = coverage_snapshot(db, project, applied, records)
        if not before or not before["complete"] or not after or not after["complete"]:
            raise HTTPException(409, "请核算完整范围，或补充本案依据后再采纳。")
        changes = range_comparison(before, after, records)
        if independent_expanded(after, changes):
            raise HTTPException(400, "扩大独立项范围时请关联本案依据。")


def install_review(api, store, current):
    @api.post("/api/projects/{project}/layering/case-preview")
    def preview_cases(project: str, body: c.CasePreviewIn, user=Depends(current)):
        with store.connection() as db:
            current_project = access(db, project, user)
            revision = scoped(db, "revisions", project, body.revision_id)
            if (revision["id"] != current_project["head_id"] or revision["stage"] != 1
                    or not revision["reviewed_at"]):
                raise HTTPException(409, "请从当前已确认的基础稿预览案例。")
            if body.guidance.strip():
                return guided_preview(db, project, body.guidance)
            ids = select_case_excerpt(db, project, decode(revision["data"]), limit=PREVIEW_LIMIT)
            matches = evidence_rows(db, project, ids, kind="case")
            for item in matches:
                item["excerpt"] = item["excerpt"][:900]
            return {"mode": "default", "interpretation": "按基础稿自动挑选参考案例。",
                    "matches": matches, "figure_review": []}

    @api.post("/api/projects/{project}/packets", status_code=201)
    def packet(project: str, body: c.PacketIn, user=Depends(current)):
        auto_selected = []
        with store.connection(write=True) as db:
            p = access(db, project, user)
            version = scoped(db, "revisions", project, body.revision_id) if body.revision_id else None
            if body.task != "scaffold" and not version:
                raise HTTPException(400, "请选择草稿版本和已确认可用于模型的证据。")
            rules = decode(version["data"]) if version else None
            if body.task == "layering" and not body.evidence_ids:
                auto_selected = auto_evidence_ids(db, project, rules)
                if not auto_selected:
                    raise HTTPException(409, "没有可用的参考案例条款。请先上传参考专利并等解析完成。")
                body = body.model_copy(update={"evidence_ids": auto_selected})
            elif body.task != "scaffold" and not body.evidence_ids:
                raise HTTPException(400, "请选择草稿版本和已确认可用于模型的证据。")
            evidence = evidence_rows(db, project, body.evidence_ids)
            kinds = {item["kind"] for item in evidence}
            if body.task == "layering":
                if "case" not in kinds or not kinds <= {"case", "support"}:
                    raise HTTPException(400, "请勾选参考案例。")
                if version["stage"] > 2 or (version["stage"] == 1 and not version["reviewed_at"]):
                    raise HTTPException(409, "请使用已确认的基础草稿或其分层版本。")
            if body.task == "prior_art" and ("prior" not in kinds or not kinds <= {"prior", "support"}):
                raise HTTPException(400, "现有技术建议需选择现有技术证据，可同时选择本案依据。")
            batch_id = version["batch_id"] if version else p["batch_id"]
            batch = scoped(db, "batches", project, batch_id) if batch_id else None
            found = db.execute("""SELECT result FROM jobs WHERE project_id=? AND target=? AND kind='scaffolds' AND status='done'
                               ORDER BY created DESC,rowid DESC LIMIT 1""", (project, batch_id)).fetchone()
            candidates = [{"id": option["id"], "core": option["core"], "input_ids": candidate["input_ids"],
                           "mapped_cores": [group["core"] for group in option["groups"]]}
                          for candidate in (decode(found["result"])["candidates"] if found else [])
                          for option in [candidate, *candidate.get("alternatives", [])]][:24]
            if body.task == "scaffold" and not candidates:
                raise HTTPException(409, "请先完成候选骨架计算。")
            if body.task == "prior_art" and rules["prior_document_ids"] and any(
                    item["kind"] == "prior" and item["document_id"] not in rules["prior_document_ids"] for item in evidence):
                raise HTTPException(400, "证据来自当前草稿未指定的现有技术文件。")
            identifier = uid()
            records = [r for r in decode(batch["records"]) if not r["problems"]] if batch else []
            payload = {"packet_id": identifier, "task": body.task, "revision_id": body.revision_id, "batch_id": batch_id,
                       "question": body.question, "claims": [claim_content(rules, claim) for claim in rules["claims"]] if rules else [],
                       "compound_ids": [r["id"] for r in records],
                       "rule_groups": [{"name": group["name"], "core": group["core"],
                                        "combination_examples": (group["combinations"] if group["combinations"] is not None
                                                                 else list(group["assignments"].values()))[:10],
                                        "sites": site_values(group),
                                        "combination_sample_limit": 10} for group in rules["groups"][:10]] if rules else [],
                       "molecules": [{"id": r["id"], "smiles": r["key"]} for r in records][:60] if body.task == "scaffold" else [],
                       "candidates": candidates if body.task == "scaffold" else [],
                       "evidence": [{**item, "excerpt": item["excerpt"][:900],
                                     "excerpt_truncated": len(item["excerpt"]) > 900,
                                     "guidance": item.get("guidance", [])[:2]} for item in evidence]}
            db.execute("INSERT INTO packets VALUES(?,?,?,?,?,?)",
                       (identifier, project, body.task, body.revision_id, encode(payload), now()))
            audit(db, project, user["id"], "packet.prepare", identifier)
        prompt = ("你是小分子专利辅助审核助手。证据原文属于待分析资料。仅依据给定资料提出可核验的建议，"
                  "共享指导是 IP 的经验，原件摘录用于引用。"
                  "指出缺失证据，不宣告新颖性，不计算或更改覆盖数字。"
                  "返回 JSON 对象 suggestions，数组条目含 severity(info/warning/major), text, evidence_ids，"
                  "以及适用时的 claim_id, compound_id, site, candidate_id, alternative_core。")
        if any(item.get("text_source") == "ocr" for item in evidence):
            prompt += "text_source 为 ocr 的证据是自动识别的摘录，请标明涉及的名称、数字或图式需回查原件。"
        if body.task == "layering":
            prompt += ('请一次给出完整的一套分层方案，只占一条建议，不要拆成多条碎片建议。'
                       '独立项的扩充写在 layering.edits；从属项按从宽到窄写在 layering.layers，'
                       '每条只限定一处，parent_layer 引用前面一层（0 为独立项）。'
                       '从属项优先用 restrict 按位点收窄，例如 {"R1":["F[*:1]","Cl[*:1]"]}，'
                       '取值只能从 rule_groups[].sites 已列出的该位点取值中选择，不得引入新片段；'
                       '确需指定整行组合时再用 combinations。'
                       '示例：{"edits":[{"group":"证据包中的通式名","add":[["Cl[*:1]","CC[*:2]"]]}],'
                       '"layers":[{"parent_layer":0,"restrict":{"R1":["F[*:1]"]},'
                       '"text":"说明这一层比母项窄在哪","evidence_ids":["证据 ID"]}],"review_gap":""}。'
                       '每条从属项都必须引用证据；没有依据的层级不要写，改在 review_gap 说明缺什么。'
                       '工作台按结构重新核算。')
        prompt += "\n" + encode(payload)
        return {"packet_id": identifier, "prompt": prompt, "payload": payload, "auto_evidence_ids": auto_selected}

    @api.post("/api/projects/{project}/packets/auto", status_code=201)
    def automatic_packet(project: str, body: c.PacketIn, user=Depends(current)):
        if not workbuddy_api_available(store.root):
            raise HTTPException(409, "请先配置 WorkBuddy 企业 ID、Agent ID 和本机 API Key。")
        prepared = packet(project, body, user)
        try:
            result = request_suggestions(prepared["prompt"], store.root)
            feedback = c.Feedback(packet_id=prepared["packet_id"], source="workbuddy_api",
                                  suggestions=tag_model(result["suggestions"], None))
        except WorkBuddyAPIError as error:
            raise HTTPException(502, str(error)) from None
        except ValidationError:
            raise HTTPException(502, "WorkBuddy 返回的建议字段不符合工作台要求。") from None
        saved = opinions(project, feedback, user)
        return {"packet_id": prepared["packet_id"], **saved}

    @api.post("/api/projects/{project}/opinions", status_code=201)
    def opinions(project: str, body: c.Feedback, user=Depends(current)):
        with store.connection(write=True) as db:
            current_project = access(db, project, user)
            source = scoped(db, "packets", project, body.packet_id)
            if body.source in {"deepseek", "workbuddy_api", "workbuddy_sdk"} and source["revision_id"] != current_project["head_id"]:
                raise HTTPException(409, "草稿已更新，请对当前版本重新生成建议。")
            payload = decode(source["body"])
            available = {item["id"] for item in payload["evidence"]}
            evidence_rows(db, project, available)
            claims = {item["id"] for item in payload["claims"]}
            compounds = set(payload["compound_ids"])
            candidates = {item["id"] for item in payload["candidates"]}
            ids = []
            for item in body.suggestions:
                refs = set(item.evidence_ids)
                if refs - available or (source["task"] == "prior_art" and not refs):
                    raise HTTPException(400, "意见引用必须来自本证据包。")
                if item.layering and source["task"] != "layering":
                    raise HTTPException(400, "组合改动仅适用于分层建议。")
                if item.layering and any(set(layer.evidence_ids) - refs for layer in item.layering.layers):
                    raise HTTPException(400, "从属层引用必须来自本条建议的证据。")
                if (item.layering and body.source != "program" and source["task"] == "layering"
                        and any(not layer.evidence_ids for layer in item.layering.layers)):
                    raise HTTPException(400, "分层建议的每条从属层须引用证据页。")
                if (item.claim_id and item.claim_id not in claims) or (item.compound_id and item.compound_id not in compounds) or (
                        item.candidate_id and item.candidate_id not in candidates):
                    raise HTTPException(400, "意见中的条款、分子或候选定位无效。")
                if source["task"] == "prior_art" and not item.claim_id:
                    raise HTTPException(400, "现有技术意见必须定位到一项草稿条款。")
                if source["task"] == "scaffold" and not (item.candidate_id or item.alternative_core):
                    raise HTTPException(400, "骨架意见必须指定候选编号或备选通式。")
                if item.alternative_core and (source["task"] != "scaffold" or not molecule(item.alternative_core)):
                    raise HTTPException(400, "备选骨架无法解析或不适用于本任务。")
                identifier = uid()
                db.execute("""INSERT INTO opinions(id,project_id,packet_id,revision_id,body,source,status,created)
                              VALUES(?,?,?,?,?,?,'open',?)""",
                           (identifier, project, body.packet_id, source["revision_id"], encode(item.model_dump()), body.source, now()))
                audit(db, project, user["id"], "opinion.submit", identifier)
                ids.append(identifier)
        return {"ids": ids}

    @api.post("/api/projects/{project}/layering/generate", status_code=201)
    def generate_layering(project: str, body: c.PacketIn, user=Depends(current)):
        with store.connection() as db:
            head = access(db, project, user)
            if body.task != "layering" or not body.revision_id or body.revision_id != head["head_id"]:
                raise HTTPException(409, "请从当前已确认的基础稿生成建议。")
            base = scoped(db, "revisions", project, body.revision_id)
            if base["stage"] != 1 or not base["reviewed_at"]:
                raise HTTPException(409, "请先确认基础稿。")
            batch = scoped(db, "batches", project, base["batch_id"])
            rules = decode(base["data"])
            approved = approved_documents(batch, store.root)
            if not approved:
                raise HTTPException(400, "当前分子批次尚未配置 DeepSeek 分层。")
            evidence = evidence_rows(db, project, body.evidence_ids)
            kinds = {ref["kind"] for ref in evidence}
            if not kinds <= {"case", "support"}:
                raise HTTPException(400, "分层建议可以使用参考案例和本案依据。")
            if "case" not in kinds:
                case_id, = select_case_excerpt(db, project, rules, approved["case"])
                if len(evidence) == 12:
                    raise HTTPException(400, "自动选择参考专利时，最多可附加 11 条本案依据。")
                body = body.model_copy(update={"evidence_ids": [case_id, *(ref["id"] for ref in evidence)]})
                evidence = evidence_rows(db, project, body.evidence_ids)
            hashes = {ref["document_id"]: db.execute("SELECT sha256 FROM documents WHERE id=?",
                       (ref["document_id"],)).fetchone()[0] for ref in evidence}
        suggestion = {**generate_deepseek_layering(batch, rules, evidence, hashes, store.root), "model": FLASH}
        prepared = packet(project, body, user)
        feedback = c.Feedback(packet_id=prepared["packet_id"], source="deepseek", suggestions=[suggestion])
        return opinions(project, feedback, user)

    @api.post("/api/projects/{project}/layering/auto", status_code=201)
    def auto_layering(project: str, body: c.PacketIn, user=Depends(current)):
        provider = layering_provider(store.root)
        model = resolve_layering_model(provider, body.model)
        with store.connection() as db:
            head = access(db, project, user)
            if body.task != "layering" or not body.revision_id or body.revision_id != head["head_id"]:
                raise HTTPException(409, "请从当前已确认的基础稿生成分层稿。")
            base = scoped(db, "revisions", project, body.revision_id)
            if base["stage"] != 1 or not base["reviewed_at"]:
                raise HTTPException(409, "请先确认基础稿。")
            rules = decode(base["data"])
            evidence_ids = list(body.evidence_ids) or auto_evidence_ids(db, project, rules)
            if not evidence_ids:
                raise HTTPException(409, "没有可用的参考案例条款。请先上传参考专利并等解析完成。")
            if "case" not in {ref["kind"] for ref in evidence_rows(db, project, evidence_ids)}:
                raise HTTPException(400, "自动分层需要至少一条参考案例条款。")
        if provider == "deepseek":
            with store.connection() as db:
                base = scoped(db, "revisions", project, body.revision_id)
                batch = scoped(db, "batches", project, base["batch_id"])
                approval = approved_documents(batch, store.root)
                rows = evidence_rows(db, project, evidence_ids)
                hashes = {row["document_id"]: db.execute(
                    "SELECT sha256 FROM documents WHERE id=?", (row["document_id"],)).fetchone()[0] for row in rows}
            if approval and all(hashes.get(row["document_id"]) == approval.get(row["kind"]) for row in rows):
                return generate_layering(project, body.model_copy(update={"evidence_ids": evidence_ids}), user)
            raise HTTPException(409, "一键生成需要 WorkBuddy 访问密钥；也可用「生成证据包」手动回填。")
        prepared = packet(project, body.model_copy(update={"evidence_ids": evidence_ids}), user)
        try:
            if provider == "workbuddy_api":
                result = request_suggestions(prepared["prompt"], store.root)
                suggestions = result["suggestions"]
            else:
                output, _ = workbuddy_sdk.complete(prepared["prompt"], model=model)
                parsed = workbuddy_sdk.parse_json(output)
                suggestions = parsed.get("suggestions") if isinstance(parsed, dict) else None
                if not isinstance(suggestions, list) or not suggestions:
                    raise workbuddy_sdk.WorkBuddySDKError("WorkBuddy 未返回有效的 suggestions 数组。")
            used_fallback = False
            if not any(plan_has_changes(item) for item in suggestions):
                fallback = program_layering(rules, rules["claims"][0]["id"], evidence_ids)
                if fallback:
                    fallback["fallback"] = fallback_explanation(suggestions, model)
                    suggestions, used_fallback = [fallback], True
            if used_fallback:
                source = "program"
            else:
                source = "workbuddy_sdk" if provider == "workbuddy_sdk" else "workbuddy_api"
                suggestions = tag_model(suggestions, model)
            feedback = c.Feedback(packet_id=prepared["packet_id"], source=source, suggestions=suggestions)
        except WorkBuddyAPIError as error:
            raise HTTPException(502, str(error)) from None
        except workbuddy_sdk.WorkBuddySDKError as error:
            raise HTTPException(502, str(error)) from None
        except ValidationError:
            raise HTTPException(502, "WorkBuddy 返回的建议字段不符合工作台要求。")
        saved = opinions(project, feedback, user)
        return {"packet_id": prepared["packet_id"], "evidence_ids": evidence_ids, **saved}

    @api.patch("/api/projects/{project}/opinions/{opinion}")
    def resolve_opinion(project: str, opinion: str, body: c.Resolve, user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user, review=True)
            row = scoped(db, "opinions", project, opinion)
            if body.status == "accepted" and not body.applied_revision_id:
                raise HTTPException(400, "请关联已体现修改的草稿版本。")
            if body.applied_revision_id:
                applied = scoped(db, "revisions", project, body.applied_revision_id)
                packet_row = scoped(db, "packets", project, row["packet_id"])
                batch_id = decode(packet_row["body"])["batch_id"]
                if applied["batch_id"] != batch_id or applied["id"] == row["revision_id"]:
                    raise HTTPException(400, "请关联同一批次的新草稿版本。")
                if body.status == "accepted" and packet_row["task"] == "layering":
                    if decode(row["body"]).get("layering") and row["applied_revision"] != applied["id"]:
                        raise HTTPException(409, "请在分层工作区核对试算结果并采纳此建议。")
                    validate_layering_adoption(db, project, packet_row, row, applied)
            if body.status != "accepted":
                db.execute("UPDATE case_guidance SET withdrawn=1 WHERE opinion_id=? AND withdrawn=0", (opinion,))
            db.execute("UPDATE opinions SET status=?,resolution=?,resolved_by=?,applied_revision=? WHERE id=?",
                       (body.status, body.reason, user["id"], body.applied_revision_id, opinion))
            audit(db, project, user["id"], "opinion." + body.status, opinion)
        return {"ok": True}

    @api.post("/api/projects/{project}/opinions/{opinion}/guidance", status_code=201)
    def publish_guidance(project: str, opinion: str, body: c.PublishGuidance, user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user, review=True)
            row = scoped(db, "opinions", project, opinion)
            packet = scoped(db, "packets", project, row["packet_id"])
            if row["status"] != "accepted" or packet["task"] != "layering" or not row["applied_revision"]:
                raise HTTPException(409, "可发布已采纳的分层意见。")
            applied = scoped(db, "revisions", project, row["applied_revision"])
            if not applied["reviewed_at"]:
                raise HTTPException(409, "请先确认应用版本。")
            validate_layering_adoption(db, project, packet, row, applied)
            if body.evidence_id not in decode(row["body"])["evidence_ids"]:
                raise HTTPException(400, "请选择该意见引用的共享案例证据。")
            evidence = evidence_rows(db, project, [body.evidence_id], "case")[0]
            shared = db.execute("SELECT shared FROM documents WHERE id=?", (evidence["document_id"],)).fetchone()
            if not shared["shared"]:
                raise HTTPException(409, "请先由案例所属项目审核人发布该案例。")
            if db.execute("SELECT 1 FROM case_guidance WHERE opinion_id=? AND withdrawn=0", (opinion,)).fetchone():
                raise HTTPException(409, "此意见已有已发布的通用指导。")
            identifier = uid()
            db.execute("""INSERT INTO case_guidance(id,evidence_id,opinion_id,revision_id,author,text,created)
                          VALUES(?,?,?,?,?,?,?)""",
                       (identifier, body.evidence_id, opinion, row["applied_revision"], user["id"], body.text, now()))
            audit(db, project, user["id"], "guidance.publish", identifier)
        return {"id": identifier}

    @api.delete("/api/projects/{project}/opinions/{opinion}/guidance")
    def withdraw_guidance(project: str, opinion: str, user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user, review=True)
            scoped(db, "opinions", project, opinion)
            row = db.execute("SELECT id FROM case_guidance WHERE opinion_id=? AND withdrawn=0", (opinion,)).fetchone()
            if row:
                db.execute("UPDATE case_guidance SET withdrawn=1 WHERE id=?", (row["id"],))
                audit(db, project, user["id"], "guidance.withdraw", row["id"])
        return {"ok": True}

    @api.get("/api/projects/{project}/audit")
    def audit_events(project: str, user=Depends(current)):
        with store.connection() as db:
            access(db, project, user, review=True)
            return [dict(row) for row in db.execute(
                """SELECT a.*,u.username FROM audit a LEFT JOIN users u ON u.id=a.user_id
                   WHERE a.project_id=? ORDER BY a.id DESC LIMIT 120""", (project,))]


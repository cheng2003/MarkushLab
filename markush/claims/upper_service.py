"""Upper draft use case. Model work runs between read and final write transactions."""

from dataclasses import dataclass
from time import monotonic

from markush.agents.layering import (
    FLASH,
    SDK_FAILURE,
    UPPER_FAILURES,
    UPPER_SDK_TIMEOUT,
    LayeringGateway,
    layering_models,
    resolve_layering_model,
)
from markush.agents.model_policy import delivery_scope
from markush.documents.pdf_quality import ocr_needs_vision_review
from markush.projects.access import action_access, evidence_rows, scoped
from markush.storage import audit, decode, encode, enqueue, now, uid
from .coverage import coverage_snapshot
from .dispatch import Dispatch
from .generalization import generalize_rules
from .generalization_rules import upper_opinion_basis
from .review_policy import ReviewConflict, upper_prompt, validate_patent_guidance
from .upper_layering import (
    case_claim_links,
    case_image_pages,
    case_images,
    complete_definitions,
    select_definitions,
    upper_candidates,
    upper_case_ids,
)


def auto_support_ids(db, project, limit, approved_hash=None):
    rows = db.execute(
        """SELECT e.id FROM evidence e JOIN documents d ON d.id=e.document_id
                         WHERE d.kind='support' AND d.status='ready' AND d.project_id=?
                           AND e.superseded=0 AND e.text_source IN ('pdf','ocr','llm_ocr')
                           AND (? IS NULL OR d.sha256=?)
                         ORDER BY (e.section<>'example'), e.page, e.rowid LIMIT ?""",
        (project, approved_hash, approved_hash, limit),
    ).fetchall()
    return [row["id"] for row in rows]


def validate_upper_request(models, store, project, revision_id, user, requested_model=None):
    with store.connection() as db:
        db.execute("BEGIN")
        head = action_access(db, project, user, "layer_draft")
        provider = models.layering_provider(store.root)
        base = scoped(db, "revisions", project, revision_id)
        if head["head_id"] != base["id"] or base["stage"] != 1 or not base["reviewed_at"]:
            raise ReviewConflict("请从当前已确认的基础稿生成分层稿。")
        batch = scoped(db, "batches", project, base["batch_id"])
        rules = decode(base["data"])
        records = decode(batch["records"])
        coverage = coverage_snapshot(db, project, base, records)
        if not coverage:
            raise ReviewConflict("请先等待基础稿完成结构核算。")
        from markush.revisions.validation import clean_stage1

        partial_base = not clean_stage1(coverage)
        approved = models.approved_documents(batch, store.root) if provider == "deepseek" else None
        if provider == "deepseek" and (
            not models.deepseek_available(batch, store.root, expected=approved) or not approved
        ):
            raise ReviewConflict("分层模型尚未配置，或当前批次未获准使用 DeepSeek。")
        approved_hash = approved["case"] if approved else None
        if requested_model:
            resolve_layering_model(provider, requested_model)
    return provider, dict(base), rules, partial_base, approved, approved_hash


def queue_upper_layering(store, project, body, user, *, models, job_kind):
    provider, base, rules, _, approved, approved_hash = validate_upper_request(
        models,
        store,
        project,
        body.revision_id,
        user,
        requested_model=body.model,
    )
    evidence, dispatch = _upper_evidence(
        store, project, upper_candidates(rules), provider, approved, approved_hash,
        base=base, user=user, models=models, before_send=None,
    )
    payload = {
        "model": _upper_model(provider, body.model, evidence.image_refs),
        "actor": user["id"], "batch_id": base["batch_id"], "allow_external": True,
        "provider": provider, "materials": dispatch.signature,
    }
    with store.connection(write=True) as db:
        dispatch.validate(db)
        key = "upper:" + base["id"]
        existing = db.execute(
            "SELECT id,status FROM jobs WHERE project_id=? AND request_key=?",
            (project, key),
        ).fetchone()
        if existing and existing["status"] in ("queued", "running"):
            return {"job_id": existing["id"], "status": existing["status"]}, False
        payload["execution_id"] = uid()
        job_id = enqueue(db, project, job_kind, base["id"], payload, key)
        db.execute(
            """UPDATE jobs SET status='queued',payload=?,result=NULL,error=NULL,timing=NULL,progress='排队中'
               WHERE id=? AND status IN ('done','failed')""",
            (encode(payload), job_id),
        )
    return {"job_id": job_id, "status": "queued"}, True


@dataclass(frozen=True)
class _UpperEvidence:
    refs: list
    claim_links: list
    image_refs: list
    paired_case_ids: set
    claim_reasons: dict
    image_sources: dict


def _upper_evidence(store, project, candidates, provider, approved, approved_hash, *, base, user, models, before_send):
    with store.connection() as db:
        db.execute("BEGIN")
        case_ids = upper_case_ids(db, project, approved_hash, candidates=candidates)
        if not case_ids:
            raise ReviewConflict("还没有可用的参考案例页。请上传参考专利并等解析完成。")
        refs = evidence_rows(db, project, case_ids, kind="case")
        claim_links = case_claim_links(db, refs) if candidates else []
        claim_pairs = [(link["parent_id"], link["child_id"]) for link in claim_links]
        linked_ids = list(dict.fromkeys(identifier for pair in claim_pairs for identifier in pair))
        linked_refs = evidence_rows(
            db, project, [identifier for identifier in linked_ids if identifier not in case_ids], kind="case"
        )
        image_priority = {
            ref["id"]
            for ref in refs + linked_refs
            if ref["id"] in linked_ids
            and ref["text_source"] in {"ocr", "llm_ocr", "embedded_ocr"}
            and ocr_needs_vision_review(ref["excerpt"])
        }
        image_refs = (
            case_image_pages(db, refs + linked_refs, priority_ids=image_priority)
            if provider == "workbuddy_sdk"
            else []
        )
        support_hash = approved.get("support") if approved else None
        if approved is None or support_hash:
            support_ids = auto_support_ids(db, project, 2, support_hash)
            refs.extend(evidence_rows(db, project, support_ids, kind="support"))
        prompt_refs = refs + linked_refs
        paired_documents = {ref["document_id"] for ref in prompt_refs if ref["id"] in linked_ids}
        paired_case_ids = {ref["id"] for ref in prompt_refs if ref["document_id"] in paired_documents}
        evidence_labels = {ref["id"]: ref["label"] for ref in prompt_refs}
        claim_reasons = {
            (
                parent,
                child,
            ): f"借鉴参考专利中{evidence_labels[child]}引用{evidence_labels[parent]}的从属写法。"
            for parent, child in claim_pairs
        }
        dispatch = Dispatch.capture(
            db, store, project, user, "upper_layering", base,
            scoped(db, "batches", project, base["batch_id"]), prompt_refs,
            approval=models.approved_documents if provider == "deepseek" else None,
            image_refs=image_refs, before_send=before_send,
        )
    return _UpperEvidence(prompt_refs, claim_links, image_refs, paired_case_ids, claim_reasons,
                          dict(dispatch.image_sources)), dispatch


def _upper_model(provider, model, image_refs):
    if not model and provider == "workbuddy_sdk":
        model = layering_models.configured_default(vision=bool(image_refs))
    return resolve_layering_model(provider, model)


def _upper_summary(
    store, rules, candidates, evidence, *, partial_base, provider, model, models, report, before_send, rule_config
):
    image_refs = evidence.image_refs
    chosen_model = _upper_model(provider, model, image_refs)
    source = provider
    images, definitions = [], []
    raw_guidance = None
    usable_case_ids = set()
    notice = ""
    with_case = 0
    model_request_failed = False
    pre_generalization = generalize_rules(rules, (), rule_config=rule_config)
    has_variables = any(grp.get("variables") for grp in pre_generalization.get("groups", ()))
    if candidates or has_variables:
        sdk_budget = {"deadline": monotonic() + UPPER_SDK_TIMEOUT} if provider == "workbuddy_sdk" else {}
        report("正在准备参考案例页图与提示词", completed=2, total=4)
        if chosen_model in layering_models.VISION_MODELS:
            images = case_images(store, image_refs, expected=evidence.image_sources)
            if any(image["case_id"] not in {ref["id"] for ref in image_refs} for image in images):
                raise ReviewConflict("案例页图与本次证据不一致，请重新确认。")
        on_wait = lambda ahead: report(f"排队等待 AI 通道（前方 {ahead} 个任务）", completed=2, total=4)
        report("正在调用模型归纳上位定义", completed=3, total=4)
        try:
            prompt, usable_ids, support_ids, original_ids = upper_prompt(
                candidates,
                evidence.refs,
                images,
                evidence.claim_links,
                generalization=pre_generalization,
                include_titles=provider in ("workbuddy_api", "workbuddy_sdk"),
            )
            usable_case_ids = usable_ids
            if usable_ids:
                choices, raw_guidance = models.upper_model_response(
                    provider,
                    prompt,
                    store,
                    chosen_model,
                    images,
                    on_wait=on_wait,
                    before_send=before_send,
                    **sdk_budget,
                )
                if candidates:
                    definitions = select_definitions(
                        candidates,
                        choices,
                        usable_ids,
                        support_ids,
                        original_ids=original_ids,
                        claim_reasons=evidence.claim_reasons,
                        paired_case_ids=evidence.paired_case_ids,
                    )
        except UPPER_FAILURES:
            model_request_failed = True
        if images and not definitions and not raw_guidance:
            images = []
            chosen_model = layering_models.DEFAULT_MODEL
            notice = "图文模型未形成可引用归纳，本次改用可检索的案例正文。"
            report("图文未命中，改用案例正文重试", completed=3, total=4)
            prompt, usable_ids, support_ids, original_ids = upper_prompt(
                candidates,
                evidence.refs,
                images,
                evidence.claim_links,
                generalization=pre_generalization,
                include_titles=provider in ("workbuddy_api", "workbuddy_sdk"),
            )
            usable_case_ids = usable_ids
            if usable_ids:
                try:
                    choices, raw_guidance = models.upper_model_response(
                        provider,
                        prompt,
                        store,
                        chosen_model,
                        images,
                        on_wait=on_wait,
                        before_send=before_send,
                        **sdk_budget,
                    )
                    if candidates:
                        definitions = select_definitions(
                            candidates,
                            choices,
                            usable_ids,
                            support_ids,
                            original_ids=original_ids,
                            claim_reasons=evidence.claim_reasons,
                            paired_case_ids=evidence.paired_case_ids,
                        )
                except SDK_FAILURE:
                    model_request_failed = True
        if candidates:
            with_case = len(definitions)
            definitions = complete_definitions(candidates, definitions, groups=rules["groups"])
            if with_case and len(definitions) > with_case:
                notice = (notice + " 无对应案例引用的并列定义按本案原图回拼生成。").strip()
        else:
            if not raw_guidance:
                source = "program"
                reason = "本次分层模型调用失败，" if model_request_failed else ""
                notice = (
                    notice + f" {reason}已按上位概括规则库与递归嵌套拆分生成分层草稿并保留具体结构。"
                ).strip()
    else:
        source = "program"
        definitions = []
        notice = "本批片段暂未形成可验证的上位定义，草稿保留基础稿的逐位点结构。"

    generalization = generalize_rules(rules, definitions, rule_config=rule_config)
    patent_guidance = validate_patent_guidance(raw_guidance, generalization, usable_case_ids)
    has_guidance = bool(patent_guidance["style_notes"] or patent_guidance["site_plans"])
    mixed_notice = ""
    if candidates and not with_case:
        if has_guidance:
            mixed_notice = "写作指引来自模型，上位候选由程序根据本案原图回拼生成。"
            notice = (notice + " " + mixed_notice).strip()
        else:
            source = "program"
            reason = "本次分层模型调用失败" if model_request_failed else "本次未形成可引用的模型归纳"
            notice = (notice + f" {reason}，以下上位候选根据本案原图回拼生成。").strip()
    elif not candidates and raw_guidance and not has_guidance:
        source = "program"
        notice = (notice + " 模型写作指引缺少有效依据，仅保留程序生成的分层草稿。").strip()

    if partial_base:
        notice = (
            notice
            + " 当前基础稿含待复核的覆盖差异，变量归属或成文范围尚未完整核验。以下上位定义仅基于已可识别的片段归纳。"
        ).strip()
    if image_refs and not images and not notice.startswith("图文模型未"):
        notice = (notice + " 该次模型未读取案例原图，图式可打开原件核对。").strip()
    evidence_ids = [ref["id"] for ref in evidence.refs]
    stored_model = chosen_model or (FLASH if provider == "deepseek" else None)
    has_content = definitions or generalization["summary"]["covered_fragments"]
    summary = {
        "severity": "info" if source != "program" else "warning",
        "text": mixed_notice or ("生成了按位点的上位取代基草稿。" if has_content else notice),
        "evidence_ids": evidence_ids,
        "model": stored_model if source != "program" else None,
        "upper_draft": {
            "definitions": definitions,
            "generalization": generalization,
            "patent_guidance": patent_guidance,
            "notice": notice,
            "case_claim_links": evidence.claim_links,
            "image_case_ids": [image["case_id"] for image in images],
        },
    }
    if mixed_notice:
        summary["upper_draft"]["definitions_source"] = "program"
    return summary, source


@dataclass(frozen=True)
class _UpperDraft:
    dispatch: Dispatch
    summary: dict
    source: str
    packet: dict

    def persist(self, db):
        self.dispatch.validate(db)
        project, base = self.dispatch.project, self.dispatch.revision
        identifier, packet_id = uid(), uid()
        db.execute(
            "INSERT INTO packets VALUES(?,?,?,?,?,?)",
            (packet_id, project, "upper_layering", base, encode(self.packet), now()),
        )
        db.execute(
            """INSERT INTO opinions(id,project_id,packet_id,revision_id,body,source,status,created)
                      VALUES(?,?,?,?,?,?,'open',?)""",
            (identifier, project, packet_id, base, encode(self.summary), self.source, now()),
        )
        audit(db, project, self.dispatch.actor, "upper_layering.generate", identifier)
        token, _ = upper_opinion_basis(db, self.summary)
        return {"ids": [identifier], "evidence_ids": self.summary["evidence_ids"], "opinion_token": token}


def prepare_upper_layering(
    store, project, revision_id, user, *, model=None, progress=None, before_send=None, models=None, queued=None
):
    models = models or LayeringGateway()
    report = progress or (lambda *args, **kwargs: None)
    report("正在校验基础稿与参考案例", completed=0, total=4)
    provider, base, rules, partial_base, approved, approved_hash = validate_upper_request(
        models,
        store,
        project,
        revision_id,
        user,
        requested_model=model,
    )
    report("正在提取本案上位候选骨架", completed=1, total=4)
    candidates = upper_candidates(rules)
    evidence, dispatch = _upper_evidence(
        store, project, candidates, provider, approved, approved_hash,
        base=base, user=user, models=models, before_send=before_send,
    )
    if queued is not None and (queued.get("provider") != provider or queued.get("materials") != dispatch.signature):
        raise ReviewConflict("排队期间模型或材料已更新，请重新确认。")
    with delivery_scope(dispatch.check):
        summary, source = _upper_summary(
            store,
            rules,
            candidates,
            evidence,
            partial_base=partial_base,
            provider=provider,
            model=model,
            models=models,
            report=report,
            before_send=before_send,
            rule_config=dispatch.rule_config,
        )
    packet = {
        "evidence": evidence.refs,
        "case_claim_links": evidence.claim_links,
        "candidate_ids": [item["id"] for item in candidates],
    }
    report("正在保存上位分层草稿", completed=4, total=4)
    dispatch.check()
    return _UpperDraft(dispatch, summary, source, packet)


def execute_upper_layering(store, project, revision_id, user, *, model=None, progress=None, before_send=None, models=None):
    draft = prepare_upper_layering(
        store, project, revision_id, user, model=model, progress=progress, before_send=before_send, models=models
    )
    with store.connection(write=True) as db:
        return draft.persist(db)

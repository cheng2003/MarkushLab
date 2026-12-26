"""Select evidence, prepare bounded packets, and submit suggestions for review."""

from pydantic import ValidationError

from markush import contracts as c
from markush.agents.layering import FLASH, SDK_FAILURE, WorkBuddyAPIError, resolve_layering_model
from markush.agents.model_policy import delivery_scope
from markush.case_retrieval import PREVIEW_LIMIT, guided_preview
from markush.projects.access import action_access, evidence_rows, scoped, stable_read
from markush.storage import audit, decode, encode, now, uid
from markush.substituents.notation import fragment_sites
from .dispatch import Dispatch, scaffold_snapshot
from .layering import program_layering
from .outline import claim_content
from .review_opinions import opinions
from .review_policy import (
    InvalidReview,
    ReviewConflict,
    ReviewUnavailable,
    fallback_explanation,
    packet_prompt,
    plan_has_changes,
    tag_model,
)
from .upper_service import auto_support_ids


def site_values(group, limit=60):
    """List the fragment values that already exist at each single-attachment site."""
    combos = (
        group["combinations"] if group["combinations"] is not None else list(group["assignments"].values())
    )
    seen = {}
    for combo in combos:
        for part in combo:
            sites = fragment_sites(part)
            if len(sites) == 1:
                values = seen.setdefault(f"R{sites[0]}", [])
                if part not in values:
                    values.append(part)
    return {site: values[:limit] for site, values in sorted(seen.items())}


def auto_evidence_ids(db, project, rules, case_limit=2, support_limit=2, *, models, approval=None):
    """Pick reference clauses and project support pages without user selection."""
    if approval is not None:
        case_ids = models.select_case_excerpt(
            db, project, rules, approval["case"], limit=case_limit, allow_empty=True
        )
        if not case_ids:
            return []
        support = approval.get("support")
        return list(case_ids) + (auto_support_ids(db, project, support_limit, support) if support else [])
    return list(models.select_case_excerpt(db, project, rules, limit=case_limit)) + auto_support_ids(
        db, project, support_limit
    )


def preview_cases(store, project, body, user, *, models):
    def read(db):
        current_project = action_access(db, project, user, "layer_preview")
        revision = scoped(db, "revisions", project, body.revision_id)
        if (
            revision["id"] != current_project["head_id"]
            or revision["stage"] != 1
            or not revision["reviewed_at"]
        ):
            raise ReviewConflict("请从当前已确认的基础稿预览案例。")
        if body.guidance.strip():
            return guided_preview(db, project, body.guidance)
        ids = models.select_case_excerpt(db, project, decode(revision["data"]), limit=PREVIEW_LIMIT)
        matches = evidence_rows(db, project, ids, kind="case")
        for item in matches:
            item["excerpt"] = item["excerpt"][:900]
        return {
            "mode": "default",
            "interpretation": "按基础稿自动挑选参考案例。",
            "matches": matches,
            "figure_review": [],
        }

    return stable_read(store, read)


def packet(store, project, body, user, *, models):
    prepared, _ = _prepare_packet(store, project, body, user, models=models)
    return prepared


def _prepare_packet(store, project, body, user, *, models, automatic=False, delivered=None, expected=None):
    auto_selected = []
    with store.connection(write=True) as db:
        if delivered is not None:
            delivered.validate(db)
        p = action_access(db, project, user, "layer_draft" if body.task == "layering" else "draft")
        version = scoped(db, "revisions", project, body.revision_id) if body.revision_id else None
        if expected is not None and dict(version) != dict(expected):
            raise ReviewConflict("基础稿已更新，请重新生成。")
        if body.task != "scaffold" and not version:
            raise InvalidReview("请选择草稿版本和已确认可用于模型的证据。")
        rules = decode(version["data"]) if version else None
        if body.task == "layering" and not body.evidence_ids:
            auto_selected = auto_evidence_ids(db, project, rules, models=models)
            if not auto_selected:
                raise ReviewConflict("没有可用的参考案例条款。请先上传参考专利并等解析完成。")
            body = body.model_copy(update={"evidence_ids": auto_selected})
        elif body.task != "scaffold" and not body.evidence_ids:
            raise InvalidReview("请选择草稿版本和已确认可用于模型的证据。")
        evidence = evidence_rows(db, project, body.evidence_ids)
        kinds = {item["kind"] for item in evidence}
        if body.task == "layering":
            if "case" not in kinds or not kinds <= {"case", "support"}:
                raise InvalidReview("请勾选参考案例。")
            if version["stage"] > 2 or (version["stage"] == 1 and not version["reviewed_at"]):
                raise ReviewConflict("请使用已确认的基础草稿或其分层版本。")
        if body.task == "prior_art" and ("prior" not in kinds or not kinds <= {"prior", "support"}):
            raise InvalidReview("现有技术建议需选择现有技术证据，可同时选择本案依据。")
        batch_id = version["batch_id"] if version else p["batch_id"]
        batch = scoped(db, "batches", project, batch_id) if batch_id else None
        found = db.execute(
            """SELECT result FROM jobs WHERE project_id=? AND target=? AND kind='scaffolds' AND status='done'
                           ORDER BY created DESC,rowid DESC LIMIT 1""",
            (project, batch_id),
        ).fetchone()
        candidates = [
            {
                "id": option["id"],
                "core": option["core"],
                "input_ids": candidate["input_ids"],
                "mapped_cores": [group["core"] for group in option["groups"]],
            }
            for candidate in (decode(found["result"])["candidates"] if found else [])
            for option in [candidate, *candidate.get("alternatives", [])]
        ][:24]
        if body.task == "scaffold" and not candidates:
            raise ReviewConflict("请先完成候选骨架计算。")
        if (
            body.task == "prior_art"
            and rules["prior_document_ids"]
            and any(
                item["kind"] == "prior" and item["document_id"] not in rules["prior_document_ids"]
                for item in evidence
            )
        ):
            raise InvalidReview("证据来自当前草稿未指定的现有技术文件。")
        identifier = uid()
        records = [r for r in decode(batch["records"]) if not r["problems"]] if batch else []
        payload = {
            "packet_id": identifier,
            "task": body.task,
            "revision_id": body.revision_id,
            "batch_id": batch_id,
            "question": body.question,
            "claims": [claim_content(rules, claim) for claim in rules["claims"]] if rules else [],
            "compound_ids": [r["id"] for r in records],
            "rule_groups": [
                {
                    "name": group["name"],
                    "core": group["core"],
                    "combination_examples": (
                        group["combinations"]
                        if group["combinations"] is not None
                        else list(group["assignments"].values())
                    )[:10],
                    "sites": site_values(group),
                    "combination_sample_limit": 10,
                }
                for group in rules["groups"][:10]
            ]
            if rules
            else [],
            "molecules": [{"id": r["id"], "smiles": r["key"]} for r in records][:60]
            if body.task == "scaffold"
            else [],
            "candidates": candidates if body.task == "scaffold" else [],
            "evidence": [
                {
                    **item,
                    "excerpt": item["excerpt"][:900],
                    "excerpt_truncated": len(item["excerpt"]) > 900,
                    "guidance": item.get("guidance", [])[:2],
                }
                for item in evidence
            ],
        }
        stored = payload
        if body.task == "scaffold":
            # Bind the actual head and complete candidate result without adding them to the prompt.
            stored = {**payload, "scaffold_snapshot": scaffold_snapshot(db, project, p)}
        db.execute(
            "INSERT INTO packets VALUES(?,?,?,?,?,?)",
            (identifier, project, body.task, body.revision_id, encode(stored), now()),
        )
        audit(db, project, user["id"], "packet.prepare", identifier)
        dispatch = None
        if automatic:
            # Unversioned scaffold prompts remain batch-only. Bind the actual
            # head for delivery and publication without sending draft contents.
            snapshot = version
            if body.task == "scaffold" and version is None and p["head_id"]:
                snapshot = scoped(db, "revisions", project, p["head_id"])
            dispatch = Dispatch.capture(
                db, store, project, user, body.task, snapshot, batch, evidence, packet=identifier
            )
    prompt = packet_prompt(body.task, evidence, payload)
    return {"packet_id": identifier, "prompt": prompt, "payload": payload, "auto_evidence_ids": auto_selected}, dispatch


def automatic_packet(store, project, body, user, *, models):
    if not models.workbuddy_api_available(store.root):
        raise ReviewConflict("请先配置 WorkBuddy 企业 ID、Agent ID 和本机 API Key。")
    prepared, dispatch = _prepare_packet(store, project, body, user, models=models, automatic=True)
    try:
        with delivery_scope(dispatch.check):
            result = models.request_suggestions(prepared["prompt"], store.root)
        feedback = c.Feedback(
            packet_id=prepared["packet_id"],
            source="workbuddy_api",
            suggestions=tag_model(result["suggestions"], None),
        )
    except WorkBuddyAPIError as error:
        raise ReviewUnavailable(str(error)) from None
    except ValidationError:
        raise ReviewUnavailable("WorkBuddy 返回的建议字段不符合工作台要求。") from None
    saved = opinions(store, project, feedback, user, dispatch=dispatch)
    return {"packet_id": prepared["packet_id"], **saved}


def _approved_hashes(db, evidence, approval):
    """Check the original selection before any later read can grant more pages."""
    hashes = {}
    for ref in evidence:
        document = ref["document_id"]
        expected = approval.get(ref["kind"])
        row = db.execute("SELECT sha256 FROM documents WHERE id=?", (document,)).fetchone()
        if not expected or not row or row[0] != expected:
            raise ReviewConflict("证据与本次获准的资料不符，请重新确认。")
        hashes[document] = row[0]
    return hashes


def generate_layering(store, project, body, user, *, models):
    with store.connection() as db:
        db.execute("BEGIN")
        head = action_access(db, project, user, "layer_draft")
        if body.task != "layering" or not body.revision_id or body.revision_id != head["head_id"]:
            raise ReviewConflict("请从当前已确认的基础稿生成建议。")
        base = scoped(db, "revisions", project, body.revision_id)
        if base["stage"] != 1 or not base["reviewed_at"]:
            raise ReviewConflict("请先确认基础稿。")
        batch = scoped(db, "batches", project, base["batch_id"])
        rules = decode(base["data"])
        approved = models.approved_documents(batch, store.root)
        if not approved:
            raise InvalidReview("当前分子批次尚未配置 DeepSeek 分层。")
        evidence = evidence_rows(db, project, body.evidence_ids)
        kinds = {ref["kind"] for ref in evidence}
        if not kinds <= {"case", "support"}:
            raise InvalidReview("分层建议可以使用参考案例和本案依据。")
        if "case" not in kinds:
            (case_id,) = models.select_case_excerpt(db, project, rules, approved["case"])
            if len(evidence) == 12:
                raise InvalidReview("自动选择参考专利时，最多可附加 11 条本案依据。")
            body = body.model_copy(update={"evidence_ids": [case_id, *(ref["id"] for ref in evidence)]})
            evidence = evidence_rows(db, project, body.evidence_ids)
        hashes = _approved_hashes(db, evidence, approved)
        dispatch = Dispatch.capture(
            db, store, project, user, body.task, base, batch, evidence, approval=models.approved_documents
        )
    with delivery_scope(dispatch.check):
        suggestion = {
            **models.generate_deepseek_layering(batch, rules, evidence, hashes, store.root),
            "model": FLASH,
        }
    prepared, _ = _prepare_packet(store, project, body, user, models=models, delivered=dispatch)
    feedback = c.Feedback(packet_id=prepared["packet_id"], source="deepseek", suggestions=[suggestion])
    return opinions(store, project, feedback, user, dispatch=dispatch)


def auto_layering(store, project, body, user, *, models):
    with store.connection() as db:
        db.execute("BEGIN")
        head = action_access(db, project, user, "layer_draft")
        provider = models.layering_provider(store.root)
        model = resolve_layering_model(provider, body.model)
        if body.task != "layering" or not body.revision_id or body.revision_id != head["head_id"]:
            raise ReviewConflict("请从当前已确认的基础稿生成分层稿。")
        base = scoped(db, "revisions", project, body.revision_id)
        if base["stage"] != 1 or not base["reviewed_at"]:
            raise ReviewConflict("请先确认基础稿。")
        rules = decode(base["data"])
        approval = None
        if provider == "deepseek":
            batch = scoped(db, "batches", project, base["batch_id"])
            approval = models.approved_documents(batch, store.root)
            if not approval:
                raise ReviewConflict("当前分子批次尚未配置 DeepSeek 分层。")
        evidence_ids = list(body.evidence_ids) or auto_evidence_ids(
            db, project, rules, models=models, approval=approval
        )
        if not evidence_ids:
            raise ReviewConflict("没有可用的参考案例条款。请先上传参考专利并等解析完成。")
        rows = evidence_rows(db, project, evidence_ids)
        if "case" not in {ref["kind"] for ref in rows}:
            raise InvalidReview("自动分层需要至少一条参考案例条款。")
        if provider == "deepseek":
            _approved_hashes(db, rows, approval)
    if provider == "deepseek":
        return generate_layering(
            store, project, body.model_copy(update={"evidence_ids": evidence_ids}), user, models=models
        )
    prepared, dispatch = _prepare_packet(
        store, project, body.model_copy(update={"evidence_ids": evidence_ids}), user, models=models, automatic=True, expected=base
    )
    try:
        with delivery_scope(dispatch.check):
            suggestions = models.suggest(provider, prepared["prompt"], store.root, model)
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
        raise ReviewUnavailable(str(error)) from None
    except SDK_FAILURE as error:
        raise ReviewUnavailable(str(error)) from None
    except ValidationError:
        raise ReviewUnavailable("WorkBuddy 返回的建议字段不符合工作台要求。")
    saved = opinions(store, project, feedback, user, dispatch=dispatch)
    return {"packet_id": prepared["packet_id"], "evidence_ids": evidence_ids, **saved}

"""Total formula candidates and switching between draft schemes."""
import hmac
import secrets
from collections import OrderedDict
from concurrent.futures import Future
from functools import lru_cache
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException

from markush import contracts as c
from markush.agents import scaffold_assist as stage1_assist
from markush.substituents.drawing import catalog as stage1_drawing
from markush.revisions import structure_locks
from markush.chemistry import coverage
from markush.claims.outline import structure_references
from markush.formulas.design import public_result
from markush.agents.layout_sampling import check_instruction
from markush.agents.model_design import refinement_context
from markush.revisions.assessments import assessment_identity
from markush.revisions.decisions import decisions_for
from markush.formulas.shared_layout import absorb_fixed_structures
from markush.revisions.validation import clean_stage1, consistent_reference, stage1_preview
from markush.storage import audit, decode, encode, enqueue, now, save_revision, uid
from markush.formulas.total_formula import ALIGNMENT_VERSION
from markush.claims.coverage import calculate
from markush.jobs.structures import enqueue_total_formula
from markush.projects.access import action_access, access, scoped, stable_read
from markush.revisions.queries import check_review_text, validation_summary, revision_scheme, stage1_scheme_tracks
from markush.exports.delivery import word_attachment


def editable_stage1_rules(db, project, revision, user):
    current_project = access(db, project, user)
    previous = scoped(db, "revisions", project, revision)
    if (previous["stage"] != 1 or current_project["head_id"] != revision
            or current_project["batch_id"] != previous["batch_id"]):
        raise HTTPException(409, "请从当前基础草稿修改结构。")
    job = db.execute("SELECT status FROM jobs WHERE project_id=? AND kind='coverage' AND target=?",
                     (project, revision)).fetchone()
    if not job or job["status"] != "done":
        raise HTTPException(409, "请等当前草稿完成核算。")
    batch = scoped(db, "batches", project, previous["batch_id"])
    rules = decode(previous["data"])
    rules.setdefault("scheme", revision_scheme(rules))
    return rules, decode(batch["records"])


def can_save_total_formula(rules):
    if rules["scope"] != "finite" or len(rules["claims"]) != 1:
        return False
    claim, = rules["claims"]
    return not claim.get("parent") and not claim.get("text") and not claim.get("combinations") and claim.get("groups") is None


@lru_cache(maxsize=16)
def complete_grouped_preview(serialized_rules, serialized_records):
    rules = decode(serialized_rules)
    if rules["stage"] != 1 or not can_save_total_formula(rules):
        return None
    records = decode(serialized_records)
    groups = absorb_fixed_structures(records, rules["groups"])
    if (groups is rules["groups"] or len(groups) < 2 or
            any(item["kind"] == "fixed" for item in structure_references(groups).values())):
        return None
    merged = {**rules, "groups": groups}
    outcome = calculate(records, merged, [], lambda _: None)
    if not outcome["exact"] or len(outcome["verified_ids"]) != len(records):
        return None
    draft = stage1_preview(merged)
    return (merged, draft, outcome) if draft["text_audit"]["ok"] else None


def total_formula_job(db, project, revision, assisted=False):
    kind = stage1_assist.JOB_KIND if assisted else "total_formula"
    return db.execute("""SELECT * FROM jobs WHERE project_id=? AND target=? AND kind=?
                         ORDER BY created DESC,rowid DESC LIMIT 1""", (project, revision, kind)).fetchone()


def total_formula_result(db, project, revision, expected_job=None, *, assisted=False):
    row = total_formula_job(db, project, revision, assisted)
    if expected_job is not None and (not row or row["id"] != expected_job):
        raise HTTPException(409, "单一通式结果已更新，请刷新后重新打开画布。")
    return decode(row["result"]) if row and row["status"] == "done" else None


def assisted_total_input(db, project, revision, user):
    rules, records = editable_stage1_rules(db, project, revision, user)
    base = db.execute("SELECT result FROM jobs WHERE project_id=? AND target=? AND kind='coverage'",
                      (project, revision)).fetchone()
    check = decode(base["result"])
    program_job = total_formula_job(db, project, revision)
    if not check.get("exact") or check["generated_count"] < 2:
        raise HTTPException(409, "请先核对本批的结构覆盖。")
    if not program_job or program_job["status"] not in {"done", "failed"}:
        raise HTTPException(409, "请等待本地生成单一通式。")
    return rules, records, decode(program_job["result"]) or {}


def require_model_available(revision, rules, records, local):
    if program_total_blocks_model(revision, rules, records, local):
        raise HTTPException(409, "本地单一通式已通过核对，无需再调用模型。")
    if not stage1_assist.available():
        raise HTTPException(409, "WorkBuddy 模型依赖或访问密钥尚未配置。")


def verified_total_rules(revision, original, records, candidate):
    if not candidate or candidate.get("status") != "verified":
        raise HTTPException(409, "请先生成并核验候选单一通式。")
    group = candidate["group"]
    check = coverage(records, [group])
    if not check["exact"] or len(check["verified_ids"]) != len(records):
        raise HTTPException(409, "单一通式未能还原全部分子。")
    alignment = candidate.get("alignment") or {"status": "unchecked", "message": "旧结果尚未核对参考位置，请重新生成单一通式。"}
    check["alignment"] = alignment
    origin = "WorkBuddy 建议骨架，由本地程序提取整组取值并核对。" if candidate.get("model_call") else ""
    reason = origin + "整批结构按一张通式及已观察到的整组取值限定。" + alignment.get("message", "")
    for field, label in (("review_ids", "参考对齐待复核编号"), ("unassessed_ids", "参考匹配不足编号")):
        ids = alignment.get(field, [])
        if ids:
            reason += label + "：" + "、".join(ids[:20]) + (f"等 {len(ids)} 条。" if len(ids) > 20 else "。")
    rule = c.Revision(batch_id=original["batch_id"], stage=1, parent_id=revision, title="单一通式草稿",
                      write_combination_limits=original.get("write_combination_limits", False),
                      groups=[group], reason=reason)
    return rule.model_dump(), check


def total_formula_review_reason(candidate, draft):
    if not consistent_reference(candidate.get("alignment")):
        return "position_review"
    if not draft["text_audit"]["ok"]:
        return "text_review"
    return None


def program_total_blocks_model(revision, rules, records, local):
    if not local or local.get("status") != "verified":
        return False
    try:
        candidate, _ = verified_total_rules(revision, rules, records, local)
    except HTTPException:
        return False
    return total_formula_review_reason(local, stage1_preview(candidate)) is None


def replacement_block(db, project, revision, rules):
    if not can_save_total_formula(rules) or any(g.get("partial_evidence") or g.get("sub_definitions")
                                                for g in rules["groups"]):
        return "当前稿已有自定义限定、片段或证据，请在原稿编辑。"
    if scoped(db, "revisions", project, revision)["reviewed_at"]:
        return "当前稿已审核，请先从可编辑版本开始。"
    if decisions_for(db, revision) or stage1_drawing.history_for(db, revision):
        return "当前稿已有人工拆分设置或手绘记录，请在原稿继续调整。"
    return ""


def total_formula_for_save(db, project, revision, rules, records, expected_job=None, *, assisted=False,
                           parent=None):
    if blocked := replacement_block(db, project, parent or revision, rules):
        raise HTTPException(409, blocked)
    candidate = total_formula_result(db, project, revision, expected_job, assisted=assisted)
    alternative, _ = verified_total_rules(revision, rules, records, candidate)
    locks = structure_locks.for_revision(db, parent or revision)
    if blocked := structure_locks.conflict(locks, alternative["groups"]):
        raise HTTPException(409, blocked)
    if assisted and candidate.get("designs") and not candidate["designs"][0]["summary"]["clean"]:
        raise HTTPException(409, "模型候选仍需核对，请先保留原稿。")
    alternative.update(case_evidence_ids=rules["case_evidence_ids"], support_evidence_ids=rules["support_evidence_ids"],
                       claims=rules["claims"], prior_document_ids=rules.get("prior_document_ids", []), scheme="unique")
    if candidate.get("algorithm_version", 1) != ALIGNMENT_VERSION:
        raise HTTPException(409, "旧方案的连接位置尚未按当前规则核对，请重新生成。")
    if total_formula_review_reason(candidate, stage1_preview(alternative)):
        raise HTTPException(409, "请先核对单一通式的连接位置和正文，再设为基础稿。")
    return alternative, candidate["alignment"]


def editable_figure_rules(db, project, revision, user, total_job, assisted=False):
    rules, records = editable_stage1_rules(db, project, revision, user)
    if total_job is not None:
        rules, _ = total_formula_for_save(db, project, revision, rules, records, total_job, assisted=assisted)
    return rules, records


def selected_design(db, project, revision, user, job_id, identifier):
    rules, records = editable_stage1_rules(db, project, revision, user)
    assisted = identifier.startswith("model-")
    result = total_formula_result(db, project, revision, job_id, assisted=assisted)
    if not result or result.get("algorithm_version") != ALIGNMENT_VERSION:
        raise HTTPException(409, "请在本版草稿重新计算候选。")
    if identifier == "primary" and result.get("group") and result.get("summary"):
        design = {"groups": [result["group"]], "summary": result["summary"], "alignment": result["alignment"]}
    else:
        design = next((d for d in result.get("designs", []) if d["id"] == identifier), None)
        if not design and assisted:
            measured = next((d for d in result.get("designs", [])
                             if d["summary"].get("observed_preview") == identifier), None)
            if measured:
                summary = measured["summary"]
                design = {**measured, "summary": {**summary, "observed_only": True,
                                                 "title": summary["title"] + " · 按实测组合限定"}}
    if not design or not design.get("groups"):
        raise HTTPException(409, "候选已更新，请刷新后重新比较。")
    locks = structure_locks.for_revision(db, revision)
    blocked = (structure_locks.conflict(locks, design["groups"])
               or replacement_block(db, project, revision, rules))
    scheme = "unique" if len(design["groups"]) == 1 else "grouped"
    alternative = c.Revision(
        batch_id=rules["batch_id"], parent_id=revision, stage=1, scheme=scheme,
        title=design["summary"]["title"], groups=design["groups"],
        write_combination_limits=bool(design["summary"].get("observed_only")
                                      or rules.get("write_combination_limits", False)),
        claims=rules["claims"] if can_save_total_formula(rules) else [c.Claim(id="C1")],
        case_evidence_ids=rules["case_evidence_ids"], support_evidence_ids=rules["support_evidence_ids"],
        prior_document_ids=rules.get("prior_document_ids", []),
        reason=("采用 WorkBuddy 建议并在本机逐条复算。" if assisted else "比较候选后选择。")
               + design["alignment"]["message"],
    ).model_dump()
    return records, alternative, design["alignment"], blocked


# A selection is a confirmation of this specific preview by this editor.
# Restarting the service invalidates an unsubmitted preview, never a saved draft.
_PREVIEW_SECRET = secrets.token_bytes(32)


def review_design(snapshot, job_id, identifier, project, actor):
    records, rules, alignment, blocked = snapshot
    outcome = calculate(records, rules, [], lambda *_: None, alignment=alignment)
    draft = stage1_preview(rules)
    if not blocked and (not clean_stage1(outcome) or not draft["text_audit"]["ok"]
                        or not consistent_reference(alignment)
                        or len(outcome["verified_ids"]) != len(records)):
        blocked = "位置、片段或权利要求覆盖范围仍待核对，请先保留原稿。"
    payload = encode([project, actor, job_id, identifier, rules, alignment,
                      outcome["validation"]["render_digest"], blocked]).encode()
    preview = hmac.digest(_PREVIEW_SECRET, payload, "sha256").hex()
    return outcome, draft, blocked, preview


class _FormulaPreviews:
    """Cache read-only draft checks per app. Never reuse an approval or a lock decision."""

    def __init__(self):
        self.lock = Lock()
        self.ready = OrderedDict()
        self.pending = {}

    def get(self, key, compute):
        with self.lock:
            if key in self.ready:
                self.ready.move_to_end(key)
                raw = self.ready[key]
            else:
                raw = None
                future = self.pending.get(key)
                owner = future is None
                if owner:
                    future = self.pending[key] = Future()
        if raw is not None:
            return decode(raw)
        if not owner:
            return decode(future.result())
        try:
            value = compute()
            raw = encode(value).encode("utf-8")
            with self.lock:
                if len(raw) <= 16_000_000:
                    self.ready[key] = raw
                    while len(self.ready) > 32 or sum(map(len, self.ready.values())) > 32_000_000:
                        self.ready.popitem(last=False)
            future.set_result(raw)
            return value
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.lock:
                del self.pending[key]


def _check_preview(base, records, candidate):
    inputs = decode(records)
    rules, _ = verified_total_rules(base["id"], decode(base["data"]), inputs, candidate)
    draft = stage1_preview(rules)
    checked = calculate(inputs, rules, [], lambda _: None,
                        alignment=candidate.get("alignment") or {"status": "unchecked"})
    return {"draft": draft, "draft_scope": checked["draft_scope"],
            "validation": validation_summary(checked), "clean": clean_stage1(checked)}


def _calculate_candidate(records, alternative, alignment, *, assisted, confirm=False):
    outcome = calculate(records, alternative, [], lambda _: None, alignment=alignment)
    if assisted and not clean_stage1(outcome):
        raise HTTPException(409, "模型候选仍需核对，请先保留原稿。")
    if confirm and not clean_stage1(outcome):
        raise HTTPException(409, "单一通式的变量分配或权利要求覆盖范围有差异，请先保存为待核对草稿。")
    return outcome


def _recheck_candidate(db, project, source_id, assisted, job):
    # The source of the job need not be the parent when switching schemes.
    latest = total_formula_job(db, project, source_id, assisted)
    if (not job or not latest or latest["id"] != job["id"] or latest["status"] != "done"
            or latest["result"] != job["result"]):
        raise HTTPException(409, "候选通式已更新，请重新预览。")


def _save_candidate(db, project, user, alternative, records, outcome):
    return save_revision(db, project, user["id"], alternative, records, [], "revision.total_formula",
                         outcome=outcome)


def formula_router(store, worker, current, assessments, checked_draft_docx=None):
    if checked_draft_docx is None:
        from markush.exports.delivery import system_word as checked_draft_docx
    api = APIRouter()
    previews = _FormulaPreviews()

    @api.post("/api/projects/{project}/revisions/{revision}/total-formula", status_code=202)
    def start_total_formula(project: str, revision: str, refresh: bool = False, deep: bool = False,
                            user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user)
            version = scoped(db, "revisions", project, revision)
            rules = decode(version["data"])
            if version["stage"] != 1:
                raise HTTPException(409, "只能在第一步为基础草稿生成单一通式。")
            base = db.execute("SELECT result FROM jobs WHERE project_id=? AND target=? AND kind='coverage' AND status='done'",
                              (project, revision)).fetchone()
            if not base or not decode(base["result"]).get("exact"):
                raise HTTPException(409, "请先完成当前基础草稿的精确覆盖核算。")
            if decode(base["result"])["generated_count"] < 2:
                raise HTTPException(409, "当前批次只有一种结构，无需生成单一通式。")
            batch = scoped(db, "batches", project, version["batch_id"])
            if deep:
                editable_stage1_rules(db, project, revision, user)
            job = enqueue_total_formula(db, project, revision, decode(batch["records"]), rules["groups"],
                                        refresh=refresh, deep=deep)
        worker.wake.set()
        return {"job_id": job}

    @api.post("/api/projects/{project}/revisions/{revision}/total-formula/assist", status_code=202)
    def start_assisted_total_formula(project: str, revision: str, body: c.FormulaRefinement | None = None,
                                     confirm_full_batch: bool = False,
                                     user=Depends(current)):
        with store.connection(write=True) as db:
            rules, records, local = assisted_total_input(db, project, revision, user)
            existing = total_formula_job(db, project, revision, assisted=True)
            request = {"actor": user["id"], "allow_external": True}
            key = f"{stage1_assist.JOB_KIND}:{revision}"
            if body is not None:
                if not body.confirmed:
                    raise HTTPException(409, "请先确认向 WorkBuddy 发送代表结构和调整要求。")
                if not stage1_assist.available():
                    raise HTTPException(409, "WorkBuddy 当前不可用，请检查纯本地模式或模型配置。")
                try:
                    instruction = check_instruction(body.instruction, [r["id"] for r in records])
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                request.update(refine=True, instruction=instruction, context=refinement_context(rules, local))
                if existing and existing["status"] in {"queued", "running"}:
                    old = decode(existing["payload"])
                    if all(old.get(k) == v for k, v in request.items()):
                        return {"job_id": existing["id"]}
                    raise HTTPException(409, "当前版本正在生成 AI 候选，请完成后再调整。")
                key += ":" + uid()
            else:
                require_model_available(revision, rules, records, local)
                if not confirm_full_batch:
                    raise HTTPException(409, "请先明确确认本次发送整批结构。")
                if existing and existing["status"] != "failed":
                    return {"job_id": existing["id"]}
                if existing:
                    key += ":" + uid()
            existing_formulas = list(rules["groups"]) if len(rules["groups"]) == 1 else []
            if local.get("status") == "verified":
                existing_formulas.append(local["group"])
            identifier = enqueue(db, project, stage1_assist.JOB_KIND, revision,
                                 {**request, "batch_id": rules["batch_id"], "records": records,
                                  "existing_formulas": existing_formulas}, key)
            audit(db, project, user["id"], "job.stage1_model", identifier)
        worker.assist_wake.set()
        return {"job_id": identifier}

    @api.get("/api/projects/{project}/revisions/{revision}/total-formula")
    def view_total_formula(project: str, revision: str, assisted: bool = False, user=Depends(current)):
        def read(db):
            access(db, project, user)
            base = scoped(db, "revisions", project, revision)
            job = total_formula_job(db, project, revision, assisted)
            raw = decode(job["result"]) if job and job["status"] == "done" else None
            locks = structure_locks.for_revision(db, revision)
            if locks and raw:
                for option in raw.get("designs", []):
                    if blocked := structure_locks.conflict(locks, option["groups"]):
                        option["summary"]["blocked"] = blocked
                if raw.get("group"):
                    if blocked := structure_locks.conflict(locks, [raw["group"]]):
                        raw["blocked"] = blocked
                        if raw.get("summary"):
                            raw["summary"]["blocked"] = blocked
            candidate = public_result(raw)
            if not candidate:
                raise HTTPException(409, "单一通式尚未生成。")
            if candidate["status"] != "verified":
                # A non-match is a final result too. Bind it to the exact search
                # so an older response cannot replace a new search on this draft.
                candidate = {**candidate, "job_id": job["id"]}
                layout = candidate.get("candidate_layout") if assisted else None
                if assisted and candidate.get("message") == "模型给出的骨架或连接位无法通过本地核对。":
                    candidate["message"] = "模型已返回骨架，但该次本地核对抛出异常。旧版未保留具体原因。"
                elif layout and candidate.get("diagnostic", {}).get("code") == "invalid_core":
                    error = stage1_assist.invalid_core_error(layout["core"])
                    candidate.update(stage1_assist.rejected(error.code, str(error)))
                if not assisted:
                    candidate["model_reason"] = "no_verified_formula"
                return base, job, None, candidate
            batch = scoped(db, "batches", project, base["batch_id"])
            return base, job, batch, candidate

        base, job, batch, candidate = stable_read(store, read)
        if batch is None:
            return candidate
        # Authorize and read the current job/locks on every GET. Key the expensive part
        # by the exact project, revision, job contents, inputs and chemistry policy.
        key = (job["kind"], ALIGNMENT_VERSION, assessment_identity(base, job, batch["records"])[2])
        preview = previews.get(key, lambda: _check_preview(base, batch["records"], candidate))
        needs_update = candidate.get("algorithm_version", 1) != ALIGNMENT_VERSION
        model_reason = total_formula_review_reason(candidate, preview["draft"])
        preferred = not candidate.get("blocked") and not needs_update and model_reason is None and preview["clean"]
        return {**candidate, "job_id": job["id"], "needs_update": needs_update,
                "preferred": preferred, "model_reason": model_reason,
                "draft": preview["draft"], "check": {**candidate["check"], "draft_scope": preview["draft_scope"],
                                                      "validation": preview["validation"]}}

    @api.get("/api/projects/{project}/revisions/{revision}/total-formula/designs/{identifier}")
    def preview_design(project: str, revision: str, identifier: str, job_id: str, user=Depends(current)):
        snapshot = stable_read(store, lambda db: selected_design(db, project, revision, user, job_id, identifier))
        outcome, draft, blocked, token = review_design(snapshot, job_id, identifier, project, user["id"])
        _, rules, alignment, _ = snapshot
        return {"preview": token, "blocked": blocked, "title": rules["title"], "scheme": rules["scheme"],
                "draft": draft, "alignment": alignment,
                "check": {"verified": len(outcome["verified_ids"]), "missing": len(outcome["missing_ids"]),
                          "extra": len(outcome["extras"]), "draft_scope": outcome["draft_scope"],
                          "validation": validation_summary(outcome)}}

    @api.post("/api/projects/{project}/revisions/{revision}/total-formula/designs/{identifier}")
    def apply_design(project: str, revision: str, identifier: str, body: c.DesignSelection, user=Depends(current)):
        snapshot = stable_read(store, lambda db: selected_design(db, project, revision, user, body.job_id, identifier))
        outcome, _, blocked, token = review_design(snapshot, body.job_id, identifier, project, user["id"])
        if blocked or not hmac.compare_digest(token, body.preview):
            raise HTTPException(409, blocked or "候选内容已变化，请重新预览。")
        records, rules, alignment, _ = snapshot
        with store.connection(write=True) as db:
            if selected_design(db, project, revision, user, body.job_id, identifier) != snapshot:
                raise HTTPException(409, "草稿或人工决定已更新，请重新比较。")
            saved = save_revision(db, project, user["id"], rules, records, [], "revision.select_design",
                                  outcome=outcome, alignment=alignment)
        return {**saved, "scheme": rules["scheme"], "created": True}

    @api.post("/api/projects/{project}/stage1-scheme/switch")
    def switch_stage1_scheme(project: str, body: c.SchemeSwitch, user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            current_project = access(db, project, user)
            batch_id = current_project["batch_id"]
            head_id = current_project["head_id"]
            if not batch_id or not head_id:
                raise HTTPException(409, "当前项目还没有可切换的基础草稿。")
            if body.expected_head is not None and body.expected_head != head_id:
                raise HTTPException(409, "预览后当前稿已更新，请刷新后重新比较。")
            head = scoped(db, "revisions", project, head_id)
            if head["stage"] != 1:
                raise HTTPException(409, "项目已进入后续阶段，不能直接切换第一阶段通式方案。")
            tracks = stage1_scheme_tracks(db, project, batch_id, head)
            target = tracks.get(body.scheme)
            switch_existing = target["revision_id"] if (target and not body.recreate) else None
            if body.expected_target is not None and body.expected_target != switch_existing:
                raise HTTPException(409, "目标方案已更新，请刷新后重新比较。")
            if body.expected_job is not None and switch_existing is not None:
                raise HTTPException(409, "已有新的独立草稿，请刷新后重新比较。")
            if switch_existing is None:
                if body.scheme != "unique":
                    raise HTTPException(409, "当前批次还没有分组通式草稿。")
                source_id = head_id
                job = total_formula_job(db, project, source_id, body.assisted)
                if (not job or job["status"] != "done") and tracks.get("grouped"):
                    alt_id = tracks["grouped"]["revision_id"]
                    alt_job = total_formula_job(db, project, alt_id, body.assisted)
                    if alt_job and alt_job["status"] == "done":
                        source_id, job = alt_id, alt_job
                if not job or job["status"] != "done":
                    raise HTTPException(409, "单一通式尚未生成，请先点击「尝试生成单一通式」。")
                if body.expected_job is not None and job["id"] != body.expected_job:
                    raise HTTPException(409, "候选通式已更新，请重新预览。")
                # A prior job can supply a candidate, never the parent or the
                # current version's evidence, restrictions or user decisions.
                if source_id != head_id and decisions_for(db, head_id) != decisions_for(db, source_id):
                    raise HTTPException(409, "人工拆分设置已更新，请在当前稿重新生成单一通式。")
                if source_id != head_id:
                    stage1_drawing.check_switch_history(db, head_id, source_id)
                records = decode(scoped(db, "batches", project, batch_id)["records"])
                alternative, alignment = total_formula_for_save(
                    db, project, source_id, decode(head["data"]), records, job["id"], assisted=body.assisted, parent=head_id)
                alternative["parent_id"] = head_id
        if switch_existing is not None:
            if switch_existing != head_id:
                with store.connection(write=True) as wdb:
                    latest_project = access(wdb, project, user)
                    if latest_project["batch_id"] != batch_id or latest_project["head_id"] != head_id:
                        raise HTTPException(409, "批次或当前版本已更新，请刷新后重试。")
                    latest_head = scoped(wdb, "revisions", project, latest_project["head_id"])
                    latest_target = stage1_scheme_tracks(wdb, project, batch_id, latest_head).get(body.scheme)
                    if not latest_target or latest_target["revision_id"] != switch_existing:
                        raise HTTPException(409, "目标方案已更新，请重新预览。")
                    if latest_head["stage"] != 1:
                        raise HTTPException(409, "项目已进入后续阶段，不能直接切换第一阶段通式方案。")
                    if decisions_for(wdb, head_id) != decisions_for(wdb, switch_existing):
                        raise HTTPException(409, "两个方案的人工拆分设置不同，请在取代基明细中核对锁定和历史设置。")
                    stage1_drawing.check_switch_history(wdb, head_id, switch_existing)
                    wdb.execute("UPDATE projects SET head_id=? WHERE id=?", (switch_existing, project))
                    audit(wdb, project, user["id"], "project.switch_scheme", switch_existing)
            return {"revision_id": switch_existing, "scheme": body.scheme, "created": False}
        outcome = _calculate_candidate(records, alternative, alignment, assisted=body.assisted)
        with store.connection(write=True) as db:
            latest_project = access(db, project, user)
            if latest_project["batch_id"] != batch_id or latest_project["head_id"] != head_id:
                raise HTTPException(409, "批次或当前版本已更新，请刷新后重试。")
            _recheck_candidate(db, project, source_id, body.assisted, job)
            latest_head = scoped(db, "revisions", project, latest_project["head_id"])
            if latest_head["stage"] != 1:
                raise HTTPException(409, "项目已进入后续阶段，不能直接切换第一阶段通式方案。")
            if blocked := replacement_block(db, project, head_id, decode(latest_head["data"])):
                raise HTTPException(409, blocked)
            if blocked := structure_locks.conflict(structure_locks.for_revision(db, head_id), alternative["groups"]):
                raise HTTPException(409, blocked)
            latest_tracks = stage1_scheme_tracks(db, project, batch_id, latest_head)
            if latest_tracks.get("unique") and not body.recreate:
                raise HTTPException(409, "已有新草稿，请重新预览。")
            saved = _save_candidate(db, project, user, alternative, records, outcome)
        return {"revision_id": saved["revision_id"], "scheme": "unique", "created": True}

    @api.post("/api/projects/{project}/revisions/{revision}/total-formula/save", status_code=202)
    def save_total_formula(project: str, revision: str, assisted: bool = False, confirm: bool = False,
                           total_job: str | None = None,
                           user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            if confirm:
                action_access(db, project, user, "review")
                check_review_text(db, project, scoped(db, "revisions", project, revision))
            rules, records = editable_stage1_rules(db, project, revision, user)
            job = total_formula_job(db, project, revision, assisted)
            expected_job = total_job or (job["id"] if job else None)
            alternative, alignment = total_formula_for_save(
                db, project, revision, rules, records, expected_job, assisted=assisted)
        outcome = _calculate_candidate(records, alternative, alignment, assisted=assisted, confirm=confirm)
        with store.connection(write=True) as db:
            if confirm:
                action_access(db, project, user, "review")
                check_review_text(db, project, scoped(db, "revisions", project, revision))
            rules, records = editable_stage1_rules(db, project, revision, user)
            _recheck_candidate(db, project, revision, assisted, job)
            latest = total_formula_for_save(db, project, revision, rules, records, expected_job, assisted=assisted)
            if latest != (alternative, alignment):
                raise HTTPException(409, "候选通式已更新，请重新预览。")
            saved = _save_candidate(db, project, user, alternative, records, outcome)
            if confirm:
                reviewed = scoped(db, "revisions", project, saved["revision_id"])
                job = scoped(db, "jobs", project, saved["job_id"])
                assessments.assess(reviewed, job, encode(records)).bind(db, reviewed, job, False)
                db.execute("UPDATE revisions SET reviewed_by=?,reviewed_at=? WHERE id=?",
                           (user["id"], now(), saved["revision_id"]))
                audit(db, project, user["id"], "revision.review", saved["revision_id"])
                saved["confirmed"] = True
        return saved

    @api.get("/api/projects/{project}/revisions/{revision}/total-formula/word")
    def total_formula_word(project: str, revision: str, assisted: bool = False, chemdraw: bool = False,
                           image_fallback: bool = False,
                           user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            p = dict(access(db, project, user))
            base = scoped(db, "revisions", project, revision)
            batch = scoped(db, "batches", project, base["batch_id"])
            candidate = total_formula_result(db, project, revision, assisted=assisted)
            records = decode(batch["records"])
            alternative, check = verified_total_rules(revision, decode(base["data"]), records, candidate)
        check = calculate(records, alternative, [], lambda _: None, alignment=check["alignment"])
        data, word_format = checked_draft_docx({**p, "name": p["name"] + " · 单一通式"},
                                               {"id": revision + " · 比较稿", "stage": 1}, alternative, check, [],
                                               chemdraw=chemdraw, image_fallback=image_fallback)
        suffix = "assisted-total-formula" if assisted else "total-formula"
        if chemdraw and not image_fallback:
            suffix += "-chemdraw"
        return word_attachment(data, f"markush-{revision[:12]}-{suffix}", word_format)

    return api

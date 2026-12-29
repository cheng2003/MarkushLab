"""Drawing jobs, private selections, comparisons and verified previews."""
from markush.errors import InvalidInput
from contextlib import contextmanager
from dataclasses import replace
from typing import Literal
from time import monotonic, perf_counter

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from markush import contracts as c
from markush.infrastructure import ai_preview
from markush.revisions import structure_locks
from markush.substituents.drawing import catalog as stage1_drawing
from markush.formulas.display import drawing_caption
from markush.agents.providers import workbuddy_sdk
from markush.chemistry import molecule, normalize_markush_smiles
from markush.chem.sites import checked_atom_sites
from markush.linked_r_batch import CHAIN_AI_SETTING
from markush.revisions.commit import Source, fingerprint
from markush.revisions.decisions import decisions_for
from markush.storage import decode, digest, encode, enqueue, now
from markush.agents.chain_advisor import compare_tools
from markush.agents.drawing_advisor import DrawingTools
from markush.substituents.drawing.scratch import job_key, job_payload
from markush.projects.access import access, live_user, scoped, stable_read
from markush.projects.preview_permission import grant
from markush.agents.model_policy import delivery_scope
from .previews import preview_user
from .selection import StructurePin


class NetworkRequest(c.Strict):
    expected_head: str | None
    job_id: str = Field(min_length=1, max_length=80)
    consent: bool = Field(strict=True)


class PreviewAdvice(c.DrawingAssist):
    use_model: bool = Field(False, strict=True)
    consent: bool = Field(False, strict=True)


class PinnedDrawing(c.Drawing):
    network_strategy: Literal["anchors", "rings"] | None = None
    network_focus: int | None = Field(default=None, ge=0, le=63, strict=True)
    pins: list[StructurePin] = Field(default_factory=list, max_length=16)


class StructureDecision(c.Strict):
    expected_head: str = Field(min_length=1, max_length=80)
    group: str | None = Field(None, min_length=1, max_length=100)
    pins: list[StructurePin] = Field(default_factory=list, max_length=16)
    release: str | None = Field(None, min_length=1, max_length=80)


def pin_trial(plan, trial):
    if not trial.get("pins"):
        return
    keys = sorted(plan["summary"].get("applied_ids", []))
    if not keys:
        raise HTTPException(409, "请先选择可按本图还原的分子，再保存锁定选区。")
    plan["structure_add"] = [dict(reference=pin, ids=keys) for pin in trial["pins"]]
    plan["summary"]["pinned_count"] = len(trial["pins"])


@contextmanager
def drawing_read(store, project, user, check_access, *, connection=None):
    """Keep the grant, source and drawing result on one SQLite snapshot."""
    if connection is not None:
        # stable_read owns the transaction and rechecks the data version.
        # Opening a second reader here can deadlock against a waiting writer.
        if not connection.in_transaction:
            raise RuntimeError("Drawing snapshot requires an active read transaction")
        yield connection, check_access(connection, project, user)
        return
    with store.connection() as db:
        db.execute("BEGIN")
        current = check_access(db, project, user)
        yield db, current
        db.commit()
        check_access(db, project, user)


def drawing_router(edits, worker, current, local_trials):
    api = APIRouter()
    store, commits = edits.store, edits.commits
    # Keep heavy, derived atom projections out of ordinary previews. A job's
    # immutable payload + result digest is checked again before every use.
    def fragment_book(project, source, payload, trial):
        from markush.substituents.fragments.choices import build_book
        return worker.fragment_books.read(project, source.drawing_digest, lambda: build_book(payload, trial))

    def drawing_source(project, batch, head, user, *, job_id=None, connection=None):
        with drawing_read(store, project, user, access, connection=connection) as (db, current_project):
            if current_project["head_id"] != head or current_project["batch_id"] != batch:
                raise HTTPException(409, "当前批次或基础稿已更新，请重新预览。")
            if head is None:
                records = decode(scoped(db,"batches",project,batch)["records"])
                source = Source("", None, fingerprint(encode(records)), "")
                previous, prior, history, decisions = None, None, {}, []
            else:
                history = stage1_drawing.history_for(db, head)
                decisions = decisions_for(db, head)
                source, previous, records, prior, _ = edits.snapshot(project, head, user, connection=db)
                if source.reviewed_at:
                    raise HTTPException(409, "已审核的基础稿不能直接整批重拆，请先建立新版本。")
            job = scoped(db, "jobs", project, job_id) if job_id is not None else None
        return source, previous, records, prior, history, decisions, job

    @api.post("/api/projects/{project}/batches/{batch}/drawing/sites")
    def attachment_sites(project: str, batch: str, body: c.Drawing, user=Depends(current)):
        from markush.formulas.variable_attachment import diagram
        with store.connection() as db:
            current_project = access(db,project,user)
            if current_project["batch_id"]!=batch or current_project["head_id"]!=body.expected_head:
                raise HTTPException(409,"当前批次或基础稿已更新，请重新打开。")
        return diagram(dict(core=normalize_markush_smiles(body.core),x_sites=len(body.atom_choices or {}) or None,
                            atom_choices=body.atom_choices))

    @api.post("/api/projects/{project}/batches/{batch}/drawing", status_code=202)
    def draw_batch(project: str, batch: str, body: PinnedDrawing, user=Depends(current)):
        core = normalize_markush_smiles(body.core)
        count = len(body.atom_choices or {})
        mol = molecule(core)
        checked_atom_sites(mol, body.atom_choices)
        formula = dict(core=core,x_sites=count or None,atom_choices=body.atom_choices)
        source, previous, records, _, history, decisions, _ = drawing_source(project,batch,body.expected_head,user)
        if body.positions:
            from markush.formulas.variable_attachment import validate_rule
            formula["positions"] = body.positions.model_dump()
            validate_rule(formula,formula["positions"])
        context = stage1_drawing.drawing_context(previous,decisions,history)
        pins = [structure_locks.validate(pin.model_dump(), formula) for pin in body.pins]
        payload = job_payload(formula, body.expected_head, body.check_cut_preference,
                              source.parent_digest, records, context, pins=pins, previous=previous)
        if body.network_strategy:
            if body.positions:
                raise HTTPException(409, "可变连接位点需按各自具体图复核。")
            payload["network_strategy"] = body.network_strategy
            if body.network_focus is not None:
                payload["network_focus"] = body.network_focus
        with store.connection(write=True) as db:
            current = access(db,project,user)
            if current["batch_id"] != batch or current["head_id"] != body.expected_head:
                raise HTTPException(409, "当前批次或基础稿已更新，请重新预览。")
            job = enqueue(db,project,"stage1_draw",batch,payload,job_key(batch,payload))
        worker.wake.set()
        return {"job_id":job, "ai_available":not body.positions and workbuddy_sdk.available()}

    @api.post("/api/projects/{project}/batches/{batch}/drawing/locks", status_code=202)
    def edit_locks(project: str, batch: str, body: StructureDecision, user=Depends(current)):
        head = body.expected_head
        source, previous, _, prior, _, _, _ = drawing_source(project, batch, head, user)
        if body.release:
            if body.group or body.pins:
                raise InvalidInput("请单独解除一处骨架锁。")
            change = {"structure_release": body.release}
            reason = "解除一处骨架锁"
            action = "structure.release"
        else:
            group = next((g for g in previous["groups"] if g["name"] == body.group), None)
            if not group or not body.pins:
                raise InvalidInput("请选择当前稿中的通式和要锁定的结构。")
            ids = sorted(group["assignments"])
            if not ids or not set(ids) <= set(prior["verified_ids"]):
                raise HTTPException(409, "该组有编号尚未完成还原。请先核对，或在批量拆分预览中锁定通过的编号。")
            pins = [structure_locks.validate(pin.model_dump(), group) for pin in body.pins]
            change = {"structure_add": [dict(reference=pin, ids=ids) for pin in pins]}
            reason = f"锁定 {len(pins)} 处骨架，保护 {len(ids)} 条分子"
            action = "structure.pin"
        draft = {**previous, "parent_id": head, "reason": reason}
        plan = {"rules": draft, "outcome": prior, "summary": {"requires_confirmation": False}, **change}
        return commits.submit(project, head, user, source, action, plan)

    def draw_owner(project, batch, head, user):
        return commits.owner(project,head,user,"drawing" if head else "drawing_first",batch)

    def drawing_snapshot(project,batch,body,user, *, fragments=False, connection=None):
        source, previous, records, prior, history, decisions, job = drawing_source(
            project, batch, body.expected_head, user, job_id=body.job_id, connection=connection)
        if job["kind"] != "stage1_draw" or job["target"] != batch or job["status"] != "done":
            raise HTTPException(409, "请等待本批次手绘拆分完成。")
        payload = decode(job["payload"])
        context = stage1_drawing.drawing_context(previous,decisions,history)
        if (payload.get("version") != stage1_drawing.catalog_version(payload["formula"]) or payload["records"] != records
                or payload["expected_head"] != body.expected_head or payload["rules_digest"] != source.parent_digest
                or any(payload[k] != value for k,value in context.items())):
            raise HTTPException(409, "拆分依据已更改，请重新预览。")
        source = replace(source, drawing_job=body.job_id, drawing_digest=fingerprint(job["payload"]+":"+job["result"]))
        trial = decode(job["result"])
        if fragments or getattr(body, "fragment_picks", None) or getattr(body, "fragment_redo", None):
            trial["_fragment_book"] = fragment_book(project, source, payload, trial)
        return source, previous, records, prior, history, decisions, trial

    @api.post("/api/projects/{project}/batches/{batch}/drawing/fragment-choices")
    def fragment_choices(project: str, batch: str, body: c.DrawingAssist, user=Depends(current)):
        from markush.substituents.fragments.choices import menu
        source, *_, trial = drawing_snapshot(project, batch, body, user, fragments=True)
        result = menu(trial["_fragment_book"], trial, body.instruction)
        if drawing_snapshot(project, batch, body, user)[0] != source:
            raise HTTPException(409, "核验期间基础稿已变化，请重新预览。")
        return result

    @api.get("/api/projects/{project}/batches/{batch}/drawing/draft")
    def read_drawing_draft(project: str, batch: str, candidate: str | None = Query(None, max_length=64),
                           mode: c.DesignMode = "provided", include_previous: bool = False,
                           user=Depends(current)):
        from markush.substituents.drawing.scratch import previous_formula, read
        with drawing_read(store, project, user, access) as (db, proj):
            if proj["batch_id"] != batch:
                raise HTTPException(409, "已切换批次，请重新加载。")
            saved = read(db, project, user["id"], batch, proj["head_id"], mode)
            if include_previous and proj["head_id"] and not saved["token"]:
                saved["previous"] = previous_formula(db, project, user["id"], batch, mode)
            if candidate:
                # Return metadata only. Resume still validates the full job and its source.
                row = db.execute("""SELECT id,created,status FROM jobs
                    WHERE id=? AND project_id=? AND target=? AND kind='stage1_draw'
                    AND json_extract(payload,'$.expected_head') IS ?
                    AND (status IN ('queued','running') OR (status='done' AND result IS NOT NULL))""",
                    (candidate, project, batch, proj["head_id"])).fetchone()
                saved["candidate"] = dict(row) if row else None
            return saved

    @api.post("/api/projects/{project}/batches/{batch}/drawing/draft")
    def save_drawing_draft(project: str, batch: str, body: c.DrawingScratch,
                           mode: c.DesignMode = "provided", user=Depends(current)):
        from markush.substituents.drawing.scratch import write
        source, *_, trial = drawing_snapshot(project,batch,body,user)
        with store.connection(write=True) as db:
            proj = access(db,project,user)
            if proj["batch_id"]!=batch or proj["head_id"]!=body.expected_head:
                raise HTTPException(409, "基础稿已更改，请重新加载。")
            if body.expected_head and scoped(db,"revisions",project,body.expected_head)["reviewed_at"]:
                raise HTTPException(409, "基础稿已审核，不能再暂存。")
            job = scoped(db,"jobs",project,body.job_id)
            if (job["status"]!="done" or not job["result"]
                    or fingerprint(job["payload"]+":"+job["result"])!=source.drawing_digest):
                raise HTTPException(409, "预览依据已更新，请重新核对。")
            return write(db,project,user["id"],batch,body,trial,source.drawing_digest,mode)

    @api.post("/api/projects/{project}/batches/{batch}/drawing/illustrate")
    def illustrate_drawing(project: str, batch: str, body: c.DrawingIllustration, user=Depends(current)):
        from markush.substituents.drawing.illustration import illustrate
        _, _, records, _, _, _, trial = drawing_snapshot(project,batch,body,user)
        return illustrate(trial,records,body)

    def approved_preview(user, project, batch):
        from markush.workspace_advice import can_advise

        if not can_advise("assignments"):
            return None

        def read(db):
            access(db, project, user)
            return grant(db, project, batch, user)

        return stable_read(store, read)

    def grant_tag(request, project, batch, body, approval):
        # Veto stale views, including a revocation followed by an immediate
        # re-approval. This tag is never sufficient to authorize a request.
        session = digest(request.cookies.get(request.app.state.session_cookie, "").encode())
        return digest(encode(["preview-grant-v1", session, project, batch, body.job_id,
                              body.expected_head, approval]).encode())

    def preview_guard(request, project, batch, body, user, source, *, model, approval=None):
        from markush.workspace_advice import can_advise

        if approval is not None and not request.headers.get("X-Markush-Preview-Session"):
            raise HTTPException(409, "登录状态已变化，请刷新页面。")
        if approval is not None:
            expected = [grant_tag(request, project, batch, body, approval)] if approval else []
            if request.headers.getlist("X-Markush-Preview-Grant") != expected:
                raise HTTPException(409, "自动预览权限已变化，请重新预览。")
        session = digest(request.cookies.get(request.app.state.session_cookie, "").encode())

        def read(db):
            snapshot = drawing_snapshot(project, batch, body, live_user(db, user["id"]), connection=db)[0]
            # A second login by the same actor does not renew this request.
            if not user.get("local_preview") and not db.execute(
                    "SELECT 1 FROM sessions WHERE token=? AND user_id=? AND expires>?",
                    (session, user["id"], now())).fetchone():
                raise HTTPException(401, "会话已过期，请重新登录。")
            if approval is not None and grant(db, project, batch, user) != approval:
                raise HTTPException(409, "自动预览权限已变化，请重新预览。")
            return snapshot

        def check():
            if ai_preview.stop_before_turn():
                raise ai_preview.PreviewCancelled()
            if stable_read(store, read) != source or (model and not can_advise("assignments")):
                raise HTTPException(409, "通式或授权已更新，请重新预览。")
            ai_preview.checkpoint()
            return True

        return check

    @api.post("/api/projects/{project}/batches/{batch}/drawing/agent")
    def advise_preview(request: Request, project: str, batch: str, body: PreviewAdvice,
                       user=Depends(preview_user(current))):
        from markush.agents.preview_agent import analyze

        approval = approved_preview(user, project, batch) if body.use_model else None
        if body.use_model and approval is None:
            raise HTTPException(403, "自动分析未获授权或已关闭。")
        source, *snapshot = drawing_snapshot(project, batch, body, user)
        fresh = preview_guard(request, project, batch, body, user, source,
                              model=body.use_model, approval=approval)
        spec = c.DrawingPreview(**body.model_dump(exclude={"use_model", "consent"}))
        with delivery_scope(fresh):
            result = analyze(batch, *snapshot, spec, model=body.use_model, fresh=fresh)
        fresh()
        return result

    @api.post("/api/projects/{project}/batches/{batch}/drawing/network")
    def check_network(request: Request, project: str, batch: str, body: NetworkRequest, user=Depends(preview_user(current))):
        from markush.agents.network_advice import advise_network
        from markush.workspace_advice import can_advise
        if not body.consent or not can_advise("assignments"):
            raise HTTPException(403, "未授权本次连接分析。")
        source, _, records, _, _, _, trial = drawing_snapshot(project,batch,body,user)

        fresh = preview_guard(request, project, batch, body, user, source, model=True)
        with delivery_scope(fresh):
            result = advise_network(trial, records, fresh)
        fresh()
        return result

    @api.post("/api/projects/{project}/batches/{batch}/drawing/assist")
    def assist_drawing(request: Request, project: str, batch: str, body: c.DrawingAssist, user=Depends(current)):
        from markush.agents.drawing_assist import assist

        source, previous, records, prior, history, decisions, trial = drawing_snapshot(project,batch,body,user)
        if trial.get("positions"):
            # A cut on the template alone cannot establish a landing.
            return dict(selections=[],questions=[],comparisons=[],shared=[],alternatives=[],preflight={},
                        follow_up=None,attempts=0,question_count=0,refinements=[])
        if trial.get("network", {}).get("blocked"):
            from markush.workspace_advice import can_advise
            return dict(selections=[], comparisons=[], questions=[], shared=[], alternatives=[], preflight={},
                        follow_up=None, attempts=0, question_count=0, refinements=[], network_ai=can_advise("assignments"))
        def compare(request):
            return drawing_comparison(project,batch,user,source,previous,records,prior,history,decisions,trial,request)
        report = assist(batch,previous,records,prior,history,decisions,trial,body,compare)
        approval = approved_preview(user, project, batch)
        if approval is not None:
            report["preview_ai"] = True
            if approval:
                report["preview_grant"] = grant_tag(request, project, batch, body, approval)
        if trial.get("pending") or trial.get("families"):
            from markush.substituents.drawing.recovery_advice import recovery_advice

            proposals = ([report["missing_site"]] if report.get("missing_site")
                         else report.get("refinements", [])[:1])
            report["review"] = recovery_advice(
                batch, trial, records, proposals=proposals,
                eligible=(previous is None and body.expected_head is None and not history
                          and not decisions and not body.instruction.strip() and not getattr(body, "pins", None)),
            )
        if trial["families"] and (trial.get("cut_ids") or trial.get("reviewed_cut_ids")):
            from markush.workspace_advice import can_advise
            report["lesson_ai"] = can_advise("assignments")
        if trial.get("network"):
            from markush.workspace_advice import can_advise
            report["network_ai"] = can_advise("assignments")
        if drawing_snapshot(project,batch,body,user)[0] != source:
            raise HTTPException(409, "批量拆分预览依据已更新，请重新核对。")
        if plan := report.pop("ready_plan"):
            owner = draw_owner(project,batch,body.expected_head,user)
            pin_trial(plan, trial)
            saved = commits.put(owner,source,"revision.batch_drawing",{"strict":plan})
            if reasons := saved["strict"].get("blocked_reasons"):
                commits.discard(project, user["id"], saved["preview_id"])
                report["preflight"]["blocked_reasons"] = reasons
            else:
                report["preview_id"] = saved["preview_id"]
        return report

    def drawing_comparison(project,batch,user,source,previous,records,prior,history,decisions,trial,body):
        if trial.get("positions"):
            raise HTTPException(409, "请逐个核对具体落点，不能用主图的单一切口代替。")
        if body.scope_option:
            raise HTTPException(409, "范围备选请单独检查，不能与拆分方式比较混用。")
        if body.interpret and body.use_model and not (store.root / CHAIN_AI_SETTING).is_file():
            raise HTTPException(409, "自动建议已关闭，请继续使用本机核对。")
        began = monotonic()
        tools = DrawingTools(batch,previous,records,prior,history,decisions,trial,body)
        if body.propagate:
            if body.use_model or body.interpret or body.include_structures:
                raise HTTPException(400, "按拆分示例复验只使用本机结构。")
            return dict(trials=[], transfer=tools.transfer(), timing={})
        state = body.model_dump(exclude={"use_model","instruction","model_mode","include_structures","interpret"})
        if "excluded_ids" not in body.model_fields_set:
            state["excluded_ids"] = [k for k in trial["excluded_ids"] if k not in body.undo_ids]
        key = ("drawing",project,batch,user["id"],source,digest(encode(state).encode()))
        tools.cancelled = ai_preview.cancelled

        def current_source(db):
            actor = live_user(db, user["id"])
            current = drawing_snapshot(project,batch,body,actor,connection=db)[0]
            if body.interpret and body.use_model and not (store.root / CHAIN_AI_SETTING).is_file():
                raise HTTPException(409, "自动建议已关闭，请继续使用本机核对。")
            return current

        def check():
            if stable_read(store, current_source) != source:
                raise HTTPException(409, "批量拆分预览依据已更新，请重新比较。")

        if body.use_model:
            with delivery_scope(check):
                report = compare_tools(tools,body,began,fixed=True,cache=local_trials,snapshot=key)
            check()
        else:
            report = compare_tools(tools,body,began,fixed=True,cache=local_trials,snapshot=key)
        if (body.interpret and report["model_status"] == "interpreted"
                and not report.get("combined") and not tools.cancelled()):
            from markush.agents.drawing_advisor import combined_interpretation
            report["combined"] = combined_interpretation(tools,report,began)
        return report

    @api.post("/api/projects/{project}/batches/{batch}/drawing/guide")
    def guide_drawing(request: Request, project: str, batch: str, body: c.DrawingLesson, user=Depends(preview_user(current))):
        from markush.substituents.drawing.guide import guide
        if body.refine or body.use_model or body.consent or body.coach:
            raise HTTPException(400, "挑选示范只在本机进行。")
        source, *snapshot = drawing_snapshot(project, batch, body, user)
        result = guide(batch, *snapshot, body)
        preview_guard(request, project, batch, body, user, source, model=False)()
        return result

    @api.post("/api/projects/{project}/batches/{batch}/drawing/learn")
    def learn_drawing(request: Request, project: str, batch: str, body: c.DrawingLesson, user=Depends(preview_user(current))):
        from markush.substituents.drawing.lesson import learn
        from markush.workspace_advice import can_advise
        automatic = body.use_model and not body.consent
        approval = approved_preview(user, project, batch) if automatic else None
        if automatic:
            if (not body.refine or body.instruction != "归纳示范" or len(set(body.example_ids)) < 2
                    or not set(body.example_ids).issubset(body.manual_ids)
                    or approval is None):
                raise HTTPException(403, "本次未获准自动归纳。")
        elif (body.use_model or body.refine) and not (body.use_model and body.consent and can_advise("assignments")):
            raise HTTPException(403, "未授权本次 AI 分析，请使用本机核对。")
        source, *snapshot = drawing_snapshot(project,batch,body,user)
        fresh = preview_guard(request, project, batch, body, user, source, model=body.use_model, approval=approval)
        if body.use_model:
            with delivery_scope(fresh):
                result = learn(batch, *snapshot, body, fresh, approved=automatic)
        else:
            result = learn(batch, *snapshot, body, fresh, scope=(project, user["id"]))
        fresh()
        return result

    @api.post("/api/projects/{project}/batches/{batch}/drawing/compare")
    def compare_drawing(project: str, batch: str, body: c.DrawingComparison, user=Depends(preview_user(current))):
        started = perf_counter()
        source, previous, records, prior, history, decisions, trial = drawing_snapshot(project,batch,body,user)
        report = drawing_comparison(project,batch,user,source,previous,records,prior,history,decisions,trial,body)
        if drawing_snapshot(project,batch,body,user)[0] != source:
            raise HTTPException(409, "批量拆分预览依据已更新，请重新比较。")
        for entry in report["trials"]:
            if entry["proposal"]:
                entry["proposal"] = {k:entry["proposal"][k] for k in ("choice","picks","repair_preview")}
        report["timing"]["request_ms"] = round(1000*(perf_counter()-started))
        return report

    @api.post("/api/projects/{project}/batches/{batch}/drawing/preview")
    def preview_drawing(project: str, batch: str, body: c.DrawingPreview, user=Depends(current)):
        source, previous, records, prior, history, decisions, trial = drawing_snapshot(project,batch,body,user)
        plans = stage1_drawing.preview_plans(batch, previous, records, prior, history, decisions, trial, body)
        for plan in plans.values():
            pin_trial(plan, trial)
        owner = draw_owner(project, batch, body.expected_head, user)
        captions = {key: drawing_caption(previous, plan) for key, plan in plans.items()}
        response = commits.put(owner,source,"revision.batch_drawing",plans)
        # Keep presentation metadata outside the saved plan and the commit token.
        return {**response, **{key: {**response[key], "formula_view": caption}
                               for key, caption in captions.items()}}

    @api.post("/api/projects/{project}/batches/{batch}/drawing/apply",status_code=202)
    def apply_drawing(project: str, batch: str, body: c.DrawingApply, user=Depends(current)):
        return commits.commit(draw_owner(project,batch,body.expected_head,user),user,body.preview_id,body.choice,body.confirmed)

    return api

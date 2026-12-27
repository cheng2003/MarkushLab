"""HTTP access, draft constraints and freshness checks for representative design."""
from contextlib import nullcontext

from fastapi import Depends, HTTPException, Request
from rdkit import rdBase

from markush.formulas.designs.representatives import (
    AlignmentInput, TrialInput, align, recommend, valid_rows as valid_rows,
    # Legacy callers share the same bounded alignment cache and RDKit hook.
    Atom as Atom, Line as Line, COLORS as COLORS, rdFMCS as rdFMCS, _matches as _matches,
)
from markush.infrastructure.serialization import decode
from .formulas.previews import preview_user


class Selection(AlignmentInput):
    # Preserve the published OpenAPI component name after the module move.
    __module__ = "markush.workspace_compare"


# Keep isinstance(body, Selection) for HTTP callers without teaching jobs about routes.
class Experiment(Selection, TrialInput):
    pass


def install_compare(api, store, current, access, scoped):
    from markush.workspace_advice import can_advise
    from markush.formulas.designs.proposals import experiment
    base = "/api/projects/{project}/batches/{batch}/representatives"

    def source(project, batch, user, body=None, *, constraints=None, connection=None):
        with (store.connection() if connection is None else nullcontext(connection)) as db:
            if connection is None:
                db.execute("BEGIN")
            state = access(db, project, user)
            if state["batch_id"] != batch or (body and body.expected_head != state["head_id"]):
                raise HTTPException(409, "批次或当前版本已更新，请重新对齐。")
            if constraints is not None and body.expected_head:
                from markush.substituents.drawing import catalog as stage1_drawing
                from markush.revisions import structure_locks
                from markush.revisions.changes import Stage1Conflict
                from markush.revisions.decisions import decisions_for
                revision = scoped(db, "revisions", project, body.expected_head)
                if revision["batch_id"]!=batch:
                    raise HTTPException(409, "当前稿与输入批次不一致，请重新对齐。")
                history = stage1_drawing.history_for(db, body.expected_head)
                decisions = decisions_for(db, body.expected_head)
                constraints.update(protected=[d["id"] for d in decisions], history=history,
                                   locks=structure_locks.for_revision(db,body.expected_head))
                # Comparing the original inputs remains available even when the draft cannot be regrouped.
                if revision["stage"]!=1:
                    constraints["read_only"] = "当前稿已进入后续阶段，只能对照原始输入。"
                else:
                    rules = decode(revision["data"])
                    if revision["reviewed_at"]:
                        constraints["read_only"] = "当前稿已审核。如需采用，请先建立修订稿。"
                    try:
                        constraints.update(stage1_drawing.drawing_context(rules, decisions, history), previous=rules)
                    except Stage1Conflict as exc:
                        constraints["read_only"] = str(exc)
            return decode(scoped(db, "batches", project, batch)["records"])

    @api.get(base)
    def representatives(project: str, batch: str, count: int = 6, user=Depends(current)):
        if not 1 <= count <= 10:
            raise ValueError("推荐数量为 1 到 10。")
        rows = source(project, batch, user)
        return {"points": recommend(rows, count), "agent": can_advise("representatives")}

    @api.post(base+"/align")
    def compare(project: str, batch: str, body: Selection, user=Depends(current)):
        rows = source(project, batch, user, body)
        with rdBase.BlockLogs():
            return align(rows, body)[0]

    @api.post(base+"/try")
    def preview(request: Request, project: str, batch: str, body: Experiment, user=Depends(preview_user(current))):
        from markush.agents import ai_preview
        from markush.agents.model_policy import delivery_scope
        from markush.formulas.designs import proposals
        from markush.projects.access import live_user, stable_read
        from markush.storage import digest, now

        session = digest(request.cookies.get(request.app.state.session_cookie, "").encode())
        authorized = body.use_model and proposals.can_advise("representatives")

        def read(db):
            if not user.get("local_preview") and not db.execute(
                "SELECT 1 FROM sessions WHERE token=? AND user_id=? AND expires>?",
                (session, user["id"], now()),
            ).fetchone():
                raise HTTPException(401, "会话已过期，请重新登录。")
            state = {}
            current_rows = source(project, batch, live_user(db, user["id"]), body, constraints=state, connection=db)
            return current_rows, state

        rows, constraints = stable_read(store, read)

        def fresh(*, model=True):
            if ai_preview.stop_before_turn():
                raise ai_preview.PreviewCancelled()
            if stable_read(store, read) != (rows, constraints):
                raise HTTPException(409, "试算依据已更新，请重新对齐。")
            if model and not (authorized and proposals.can_advise("representatives")):
                raise HTTPException(409, "代表分子评议授权已更新，请重新试算。")
            ai_preview.checkpoint()
            return True

        with rdBase.BlockLogs():
            view, mols, maps = align(rows, body, False)
            if body.basis != view["basis"]:
                raise HTTPException(409, "选区依据已改变，请重新对齐后再试算。")
            with (delivery_scope(fresh) if authorized else nullcontext()):
                result = experiment(rows, body, view, mols, maps, fresh, constraints=constraints)
                fresh(model=authorized)
                return result

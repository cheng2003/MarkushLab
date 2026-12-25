"""HTTP access, draft constraints and freshness checks for representative design."""
from fastapi import Depends, HTTPException
from rdkit import rdBase

from markush.formulas.designs.representatives import (
    AlignmentInput, TrialInput, align, recommend, valid_rows as valid_rows,
    # Legacy callers share the same bounded alignment cache and RDKit hook.
    Atom as Atom, Line as Line, COLORS as COLORS, rdFMCS as rdFMCS, _matches as _matches,
)
from markush.infrastructure.serialization import decode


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

    def source(project, batch, user, body=None, *, constraints=None):
        with store.connection() as db:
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
    def preview(project: str, batch: str, body: Experiment, user=Depends(current)):
        constraints = {}
        rows = source(project, batch, user, body, constraints=constraints)
        with rdBase.BlockLogs():
            view, mols, maps = align(rows, body, False)
            if body.basis != view["basis"]:
                raise HTTPException(409, "选区依据已改变，请重新对齐后再试算。")
            result = experiment(rows, body, view, mols, maps, lambda: bool(source(project, batch, user, body)),
                                constraints=constraints)
            source(project, batch, user, body)
            return result

"""Model jobs recheck authorization at dispatch and immediately before provider calls."""
from markush.agents import scaffold_assist as stage1_assist
from markush.chemistry import molecule
from .consent import authorized_user
from markush.linked_r_batch import CHAIN_AI_SETTING, classify_chain_cuts, linked_r_chain
from markush.formulas.total_formula import same_formula
from markush.storage import decode


def active_chain_draft(db, task):
    return db.execute("""SELECT r.author,r.batch_id,r.data FROM projects p JOIN revisions r ON r.id=p.head_id
                         WHERE p.id=? AND r.id=? AND r.batch_id=p.batch_id AND p.deleted_at IS NULL
                           AND r.stage=1 AND r.reviewed_at IS NULL""", (task["project_id"], task["target"])).fetchone()


UPPER_LAYERING_JOB = "upper_layering"


def prepare_chain_proposal(store, task, payload, progress):
    if not authorized_user(store, task):
        raise ValueError("未授权本次外部模型归属或授权已失效。")
    if not (store.root / CHAIN_AI_SETTING).is_file():
        raise ValueError("自动归属已关闭。")
    with store.connection() as db:
        source = active_chain_draft(db, task)
        if not source:
            return {"status": "stale", "assigned": 0}
        batch = db.execute("SELECT records FROM batches WHERE id=?", (source["batch_id"],)).fetchone()
        records = decode(batch["records"])
    rules = decode(source["data"])
    group = next(item for item in rules["groups"] if item["name"] == payload["group"])
    plan = classify_chain_cuts(group, records, linked_r_chain(molecule(group["core"])),
                               progress=progress, background=True,
                               before_send=lambda: bool(authorized_user(store, task)))
    return {**plan, "group": group["name"], "assigned": len(plan["assignments"]),
            "status": "ready" if plan["assignments"] else "unresolved"}


def assisted_formula(payload, progress, authorized):
    if authorized():
        if payload.get("refine"):
            result = stage1_assist.refine(payload["records"], progress, instruction=payload["instruction"],
                                          context={**payload.get("context", {}),
                                                   "existing": payload["existing_formulas"]},
                                          before_send=authorized)
        else:
            result = stage1_assist.suggest(payload["records"], progress, before_send=authorized)
        if not authorized():
            result = {"status": "stale", "message": "当前基础稿已更新，请从当前版本发起。"}
        elif result["status"] == "verified" and not result.get("designs") and any(
            same_formula(group, result["group"]) for group in payload["existing_formulas"]
        ):
            result = {"status": "equivalent", "message": "模型给出的通式与已有方案等价。",
                      "model_call": result.get("model_call")}
    else:
        result = {"status": "stale", "message": "当前基础稿已更新，请从当前版本发起。"}
    return result


def upper_layering(store, row, payload, progress, authorized, *, gateway=None):
    from markush.claims.upper_service import prepare_upper_layering
    from markush.projects.access import task_access_errors

    actor = authorized_user(store, row)
    if not actor:
        raise ValueError("分层授权已失效，请重新确认。")
    with task_access_errors():
        return prepare_upper_layering(
            store, row["project_id"], row["target"], actor, before_send=authorized,
            model=payload.get("model"), progress=progress, queued=payload, models=gateway() if gateway else None,
        )


def publish_upper_layering(db, draft):
    from markush.projects.access import task_access_errors

    with task_access_errors():
        return draft.persist(db)

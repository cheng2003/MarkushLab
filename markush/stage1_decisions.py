"""Explicit, immutable row decisions. Automatic reconstruction never creates a lock."""
from collections import defaultdict

from .stage1_changes import Stage1Conflict
from markush.formulas.names import naming_issues
from markush.substituents.review.partial_evidence import read_partial_evidence
from .storage import decode


def decisions_for(db, revision):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage1_assignment_decisions'").fetchone():
        return []  # Inspection of a pre-migration, read-only store.
    return [dict(row) for row in db.execute("""
        SELECT input_id AS id,line,kind,source_revision FROM stage1_assignment_decisions
        WHERE revision_id=? ORDER BY line""", (revision,))]


def _owners(groups):
    owners = defaultdict(list)
    for group in groups:
        for key in group["assignments"]:
            owners[key].append(group)
    return {key: items[0] for key, items in owners.items() if len(items) == 1}


def decision_options(records, rules, result, decisions):
    owners = _owners(rules["groups"])
    verified = set(result.get("verified_ids", ()))
    active = {d["id"] for d in decisions}
    options = []
    for row in records:
        key = row["id"]
        if row["problems"] or not key:
            continue
        if key in active:
            action = "clear"
        elif key not in owners:
            continue
        elif key in verified:
            action = "lock"
        elif read_partial_evidence(owners[key], key):
            action = "reject_history"
        else:
            continue
        options.append({"id": key, "line": row["line"], "action": action})
    return options


def _same_owner(a, b, key):
    return (all(a.get(field) == b.get(field) for field in ("name","core","x1","x_sites","atom_choices"))
            and a["assignments"][key] == b["assignments"][key])


def _conflicts(previous, draft, outcome, decisions, proof):
    old, new = _owners(previous["groups"]), _owners(draft["groups"])
    verified = set(outcome["verified_ids"]) if outcome is not None else None
    for decision in decisions:
        key = decision["id"]
        if decision["kind"] != "lock":
            continue
        if (key not in old or key not in new or (verified is not None and key not in verified)
                or (not _same_owner(old[key],new[key],key) and key not in proof)):
            yield key


def lock_error(keys):
    names = "、".join(keys[:8])
    return f"修改会改变已锁定的归属（{names}，共 {len(keys)} 条）。请保留原切分，或先在分子追溯中解除锁定。"


def _equivalent_locks(previous, draft, decisions, *, restore_records=None):
    """Recheck both products on restore, where there is no fresh coverage result yet."""
    from .chemistry import atom_variable_count, rebuild
    from markush.substituents.matching.site_mapping import remap_terms, site_map
    from .stage1_mutations import combo_key

    old, new = _owners(previous["groups"]), _owners(draft["groups"])
    products = ({r["id"]:r["key"] for r in restore_records if not r["problems"]}
                if restore_records is not None else None)
    proof, maps = set(), {}
    for decision in decisions:
        key = decision["id"]
        if decision["kind"] != "lock" or key not in old or key not in new:
            continue
        a, b = old[key], new[key]
        if (a["name"] != b["name"] or _same_owner(a,b,key)
                or any(key in g.get("partial_evidence", {}) for g in (a,b))):
            continue
        parts = a["assignments"][key]
        if a["core"] != b["core"]:
            if a["name"] not in maps:
                maps[a["name"]] = site_map(a,b,allow_linked=True)
            mapping = maps[a["name"]]
            parts = remap_terms(parts, mapping) if mapping is not None else None
        elif any(a.get(k) != b.get(k) for k in ("x1","x_sites","atom_choices")):
            continue
        if parts is not None and combo_key(parts) == combo_key(b["assignments"][key]):
            if products is not None:
                try:
                    if any(rebuild(g["core"], g["assignments"][key], x_sites=atom_variable_count(g),
                                   atom_choices=g.get("atom_choices"), input_key=products.get(key)) != products.get(key) for g in (a,b)):
                        continue
                except (ValueError, RuntimeError, OverflowError):
                    continue
            proof.add(key)
    return proof


def check_plan_constraints(previous, plan, decisions):
    """Apply the same lock and naming policy to trials and server-side previews."""
    reasons = [item["reason"] for item in naming_issues(plan["rules"])]
    if decisions:
        proof = _equivalent_locks(previous, plan["rules"], decisions)
        plan["lock_proof"] = proof
        conflicts = list(_conflicts(previous, plan["rules"], plan["outcome"], decisions, proof))
        if conflicts:
            reasons.insert(0, lock_error(conflicts))
    if reasons:
        summary = plan["summary"]
        summary["blocked_reasons"] = list(dict.fromkeys([*summary.get("blocked_reasons", ()), *reasons]))
        summary["requires_confirmation"] = True


def inherit_decisions(db, project, revision, rules, records, outcome, change, proof, *, restoring=False):
    """A new version inherits the current branch's decisions, never the restored copy's."""
    parent = db.execute("""SELECT id,parent_id,stage,data FROM revisions
                           WHERE project_id=? AND batch_id=? AND id=?""",
                        (project, rules["batch_id"], rules["parent_id"])).fetchone()
    # Restoring a Stage 1 draft from a later stage must also respect the last Stage 1 locks.
    while parent and parent["stage"] != 1:
        parent = db.execute("""SELECT id,parent_id,stage,data FROM revisions
                               WHERE project_id=? AND batch_id=? AND id=?""",
                            (project, rules["batch_id"], parent["parent_id"])).fetchone()
    decisions = decisions_for(db, parent["id"]) if parent else []
    if decisions:
        previous = decode(parent["data"])
        if restoring:
            proof = _equivalent_locks(previous, rules, decisions, restore_records=records)
        conflicts = list(_conflicts(previous, rules, outcome, decisions, proof or set()))
        if conflicts:
            raise Stage1Conflict(lock_error(conflicts))
        if restoring:
            old, new = _owners(previous["groups"]), _owners(rules["groups"])
            for decision in decisions:
                key = decision["id"]
                if decision["kind"] == "reject_history" and (
                        key not in old or key not in new or not _same_owner(old[key], new[key], key)):
                    raise Stage1Conflict(f"{key} 已选择不复用历史归属，请先在分子追溯中撤销该决定。")
    if change:
        options = {o["line"]:o for o in decision_options(records, rules, outcome, decisions)}
        selected = set(change.lines)
        if len(selected) != len(change.lines) or any(
                options.get(line, {}).get("action") != change.action for line in selected):
            raise Stage1Conflict("所选分子或归属状态已变化，请重新核对。")
        decisions = [item for item in decisions if item["line"] not in selected]
        if change.action != "clear":
            decisions.extend({"id":options[line]["id"], "line":line, "kind":change.action,
                              "source_revision":revision} for line in selected)
    if decisions:
        db.executemany("""INSERT INTO stage1_assignment_decisions
                          (revision_id,input_id,line,kind,source_revision) VALUES(?,?,?,?,?)""",
                       [(revision,d["id"],d["line"],d["kind"],d["source_revision"]) for d in decisions])
    return parent  # Teaching and exceptions must start at this same branch and batch.

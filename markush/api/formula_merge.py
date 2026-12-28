"""Re-use the hierarchy search, while preserving all groups outside the selected frontier."""
from markush.errors import InvalidInput
from collections import Counter
from time import monotonic

from pydantic import StrictBool
from fastapi import Depends, HTTPException

from markush.revisions import structure_locks
from markush.contracts import Revision, Strict
from markush.formulas.hierarchy import plan_hierarchy
from markush.revisions.changes import Stage1Conflict, normalize_evidence, summarize_change
from markush.revisions.decisions import decisions_for
from markush.substituents.drawing.catalog import _eligible, history_for
from markush.revisions.validation import consistent_reference
from markush.storage import encode, fingerprint
from markush.work import calculate
from markush.workspace_advice import can_advise
from markush.agents.design_advice import advise, guard


class Merge(Strict):
    use_model: StrictBool = False


def _frontier(rules, records, prior, protected):
    counts = Counter(k for g in rules["groups"] for k in g["assignments"])
    verified = set(prior["verified_ids"])
    eligible, skipped = [], []
    if (rules["scope"] != "finite" or len(rules["claims"]) != 1 or
            any(c.get("text") or c.get("groups") is not None or c.get("combinations") for c in rules["claims"])):
        raise InvalidInput("本稿含单独的条款限定，请在高级设置中逐条核对。")
    for g in rules["groups"]:
        keys = set(g["assignments"])
        if keys & protected:
            reason = "保留母核锁定、人工示教或已确认结果"
        elif not _eligible(g) or g.get("partial_evidence"):
            reason = "保留显式组合、嵌套定义或部分归属"
        elif not keys or keys - verified or any(counts[k] != 1 for k in keys):
            reason = "存在未还原或重复归属的编号"
        else:
            eligible.append(g)
            continue
        skipped.append(dict(name=g["name"], reason=reason, ids=sorted(keys)))
    members = {k for g in eligible for k in g["assignments"]}
    rows = [r for r in records if r["id"] in members and not r["problems"]]
    return eligible, rows, skipped


def _draft(rules, revision, option):
    # Keep unrelated groups byte-for-byte, including their names and definitions.
    original = rules["groups"]
    names = {g["name"] for g in original}
    replacements, replaced = {}, set()
    for proposed in option["groups"]:
        ids = set(proposed["assignments"])
        parents = [g for g in original if ids.intersection(g["assignments"])]
        if (not parents or {k for g in parents for k in g["assignments"]} != ids
                or replaced.intersection(g["name"] for g in parents)):
            raise ValueError("候选没有保留原系列中的完整编号。")
        if len(parents) < 2:
            continue
        label = next(f"合并通式 {i}" for i in range(1, len(names)+2) if f"合并通式 {i}" not in names)
        names.add(label)
        replacements[parents[0]["name"]] = dict(proposed, name=label)
        replaced.update(g["name"] for g in parents)
    if not replacements:
        raise InvalidInput("没有可合并的系列。")
    groups = [replacements.get(g["name"], g) for g in original
              if g["name"] not in replaced or g["name"] in replacements]
    draft = Revision.model_validate(dict(rules, groups=groups, parent_id=revision,
                                         scheme="unique" if len(groups) == 1 else "grouped",
                                         reason=f"合并 {len(replaced)} 组相似骨架，保留其余系列")).model_dump()
    normalize_evidence(draft)
    return draft, replaced, list(replacements.values())


def install_merge(api, edits, current):
    @api.post("/api/projects/{project}/revisions/{revision}/workspace/merge")
    def merge(project: str, revision: str, body: Merge, user=Depends(current)):
        source, rules, records, prior, _ = edits.snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "请先建立修订稿。")
        with edits.store.connection() as db:
            protected = {d["id"] for d in decisions_for(db, revision)}
            protected.update(k for k, item in history_for(db, revision).items() if item.get("chosen"))
            protected.update(k for lock in structure_locks.for_revision(db, revision) for k in lock["ids"])
        eligible, rows, skipped = _frontier(rules, records, prior, protected)
        trace, suggestions, candidates, rejected = {}, [], [], []
        options = plan_hierarchy(rows, eligible, monotonic()+15, False,
                                 rules.get("write_combination_limits", False), trace)
        owner = edits.commits.owner(project, revision, user, "changes")
        for option in options[:3]:
            stats = option["summary"]
            if not consistent_reference(option["alignment"]) or stats["flagged_ids"] or stats["stereo_warnings"]:
                rejected.append("变量位置或立体信息尚未核实")
                continue
            try:
                draft, replaced, added = _draft(rules, revision, option)
                result = calculate(records, draft, [], lambda _: None, alignment=option["alignment"])
                summary = summarize_change(rules, draft, prior, result, len(records), force=True, records=records)
                ids = sorted(k for g in added for k in g["assignments"])
                if (summary["lost"] or summary["scope_lost"] or set(ids)-set(result["verified_ids"])
                        or any(issue.get("id") in ids for issue in result["validation"]["issues"])):
                    rejected.append("整稿复核未通过，保留现有通式")
                    continue
                plan = dict(rules=draft, outcome=result, summary=summary)
                ticket = edits.commits.put(owner, source, "revision.workspace_merge", {"strict":plan})
            except (ValueError, Stage1Conflict) as exc:
                rejected.append(str(exc))
                continue
            key = fingerprint(encode([revision, option["id"]]))
            suggestions.append(dict(**ticket, id=key, before=sorted(replaced), ids=ids,
                                    after=[dict(name=g["name"], core=g["core"], x_sites=g.get("x_sites"),
                                                ids=list(g["assignments"])) for g in added],
                                    remaining=len(draft["groups"]), extra=summary["extra_count"]))
            facts = dict(before=len(replaced), after=len(added), fixed=min(stats["fixed_atoms"]),
                         sites=stats["variables"], ringsize=stats["largest_ring"], extra=summary["extra_count"])
            candidates.append(dict(id=key, facts=facts, scopes={"one":len(ids)}))
        advice = None
        if body.use_model and suggestions:
            advice = advise(candidates, guard(edits, project, revision, user, source), feature="merge",
                            task="在已核验可合并的骨架方案中选择一个。before、after 是合并前后组数，fixed 是最少保留重原子数，"
                                 "sites 是变量个数，ringsize 是最大环大小，extra 是额外组合数。one 表示仅该方案。"
                                 "兼顾骨架保留和减少分组，不以扩大范围为目标。")
        if not guard(edits, project, revision, user, source)():
            raise HTTPException(409, "版本已更新，请重新比较。")
        return dict(choices=suggestions, skipped=skipped, rejected=list(dict.fromkeys(rejected)), advice=advice,
                    limited=bool(trace.get("merge_limited") or trace.get("merge_failed") or len(options)>3),
                    eligible=len(eligible), agent=can_advise("merge"))

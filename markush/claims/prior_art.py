from fastapi import Depends, HTTPException

from markush import contracts as c
from markush.chemistry import atom_variable_count, rebuild
from .outline import stage1_draft
from markush.projects.access import action_access, evidence_rows, scoped, stable_read
from markush.storage import decode, digest, encode, save_revision
from markush.work import calculate, compare_prior, coverage_snapshot, groups_for_claim, range_comparison


def prior_documents(db, project, ids):
    documents = []
    for identifier in dict.fromkeys(ids):
        row = scoped(db, "documents", project, identifier)
        if row["kind"] != "prior" or row["status"] != "ready":
            raise HTTPException(400, "请选择本项目已解析的现有技术材料。")
        task = db.execute(
            "SELECT result FROM jobs WHERE project_id=? AND target=? AND kind='pdf' AND status='done'",
            (project, identifier),
        ).fetchone()
        parsed = decode(task["result"]) if task else {}
        evidence = [dict(item) for item in db.execute(
            "SELECT * FROM evidence WHERE document_id=? ORDER BY page,id", (identifier,),
        )]
        document = {field: row[field] for field in ("id", "title", "publication", "published", "sha256", "pages")}
        documents.append({**document, "pages_without_text": parsed.get("pages_without_text", []), "evidence": evidence})
    return documents


def token_for(project, actor, plan, documents):
    return digest(encode([project, actor, plan.model_dump(), documents]).encode())


def evidence_signature(documents):
    return digest(encode(documents).encode())


def scope_blocked(result):
    return bool(result["issues"] or result["pending"] or result["unassigned_ids"] or result.get("claim_blockers") or
                (result["scope"] == "finite" and (not result["complete"] or result["claim_issues"])))


def prepared_rules(base, plan):
    source = decode(base["data"])
    source.pop("layering_application", None)
    source.pop("prior_review", None)
    source.update(stage=3, parent_id=base["id"], title="现有技术对照修订稿",
                  prior_document_ids=list(dict.fromkeys(plan.document_ids)))
    return source


def apply_scope_choices(rules, plan, before, matched):
    excluded = set(plan.excluded_structures)
    if excluded - matched:
        raise HTTPException(400, "请选择本次材料明确命中的结构。")
    ranges = {item["claim_id"]: item for item in before["claim_ranges"]}
    claims = {item["id"]: item for item in rules["claims"]}
    for claim_id, retained in plan.dependent_structures.items():
        if claim_id not in claims or not claims[claim_id]["parent"]:
            raise HTTPException(400, "所选限定须对应本版从属项。")
        if set(retained) - set(ranges[claim_id]["structures"]) or set(retained) & excluded:
            raise HTTPException(400, "从属项仅可选择其改前覆盖且未排除的结构。")

    def allowed(group):
        return group["assignments"].values() if group["combinations"] is None else group["combinations"]

    products = {}

    def select(group, combinations, keep=None):
        selected = []
        for combo in combinations:
            x_sites = atom_variable_count(group)
            key = (group["core"], x_sites, tuple(sorted(combo)))
            if key not in products:
                try:
                    products[key] = rebuild(group["core"], combo, x_sites=x_sites, atom_choices=group.get("atom_choices"))
                except ValueError as error:
                    raise HTTPException(409, "当前草稿组合无法回拼。请在结构与草稿中核对规则。") from error
            if products[key] not in excluded and (keep is None or products[key] in keep):
                selected.append(combo)
        return selected

    groups = {group["name"]: group for group in rules["groups"]}
    if excluded:
        for group in groups.values():
            original = list(allowed(group))
            retained = select(group, original)
            if retained != original:
                group["combinations"] = retained
        for claim in claims.values():
            claim["combinations"] = {name: select(groups[name], combos)
                                     for name, combos in claim["combinations"].items()}
    for claim in claims.values():
        if claim["id"] in plan.dependent_structures:
            keep = set(plan.dependent_structures[claim["id"]])
            claim["combinations"] = {group["name"]: select(group, allowed(group), keep)
                                     for group in groups_for_claim(rules, claim)}
    return c.Revision.model_validate(rules).model_dump()


def exclusion_failed(result, excluded, records):
    """A bare combination may rebuild to multiple numbered stereoisomers."""
    targets = set(excluded)
    if not targets:
        return False
    covered = set(result.get("covered_ids", ()))
    return (
        not result.get("complete")
        or not result.get("claim_ranges")
        or not targets.isdisjoint(result["generated_smiles"])
        or any(not row["complete"] or not targets.isdisjoint(row["structures"])
               for row in result["claim_ranges"])
        or any(hit["smiles"] in targets for row in result["prior_comparison"] for hit in row["matches"])
        or any(row["id"] in covered for row in records if row.get("key") in targets)
    )


def require_saved_exclusions(rules, result, records):
    excluded = rules.get("prior_review", {}).get("excluded_structures", ())
    if exclusion_failed(result, excluded, records):
        raise HTTPException(409, "不能确认指定结构已从所有条款排除，请从原稿重新对照。")


def _scope_mismatch(before, after, records, plan):
    excluded = set(plan.excluded_structures)
    if not excluded:
        return False
    retained = set(before["generated_smiles"]) - excluded
    expected_ids = {r["id"] for r in records if not r["problems"] and r["key"] in retained}
    if (exclusion_failed(after, excluded, records) or set(after["generated_smiles"]) != retained
            or set(after["covered_ids"]) != expected_ids):
        return True
    previous = {row["claim_id"]: set(row["structures"]) for row in before["claim_ranges"]}
    narrowed = set()
    for row in after["claim_ranges"]:
        key = row["claim_id"]
        actual = set(row["structures"])
        allowed = previous.pop(key) - excluded
        if key in plan.dependent_structures:
            allowed = set(plan.dependent_structures[key])
            narrowed.add(key)
        elif row["parent"] in narrowed:
            # Inherited restrictions may narrow descendants beyond the exclusion.
            narrowed.add(key)
            if not actual <= allowed:
                return True
            continue
        if actual != allowed:
            return True
    return bool(previous)


def preview_revision(base, records, before, documents, plan):
    rules = prepared_rules(base, plan)
    old_comparison = compare_prior(before, documents)
    matched = {hit["smiles"] for row in old_comparison for hit in row["matches"]}
    revised = apply_scope_choices(rules, plan, before, matched)
    after = calculate(records, revised, documents, lambda _: None)
    report = {"before": old_comparison, "after": after["prior_comparison"],
              "before_ranges": before["claim_ranges"], "ranges": after["claim_ranges"],
              "comparison": range_comparison(before, after, records),
              "excluded_input_ids": sorted(set(before["covered_ids"]) - set(after["covered_ids"])),
              "draft": stage1_draft(revised), "blocked": scope_blocked(after),
              "findings": after["claim_blockers"] + after["claim_issues"],
              "scope": after["scope"]}
    if after["issues"] or after["pending"] or after["unassigned_ids"] or after["truncated"]:
        report["findings"].append({"reason": "存在回拼、输入或枚举问题，请在结构与草稿中核对。"})
    if _scope_mismatch(before, after, records, plan):
        report["blocked"] = True
        report["findings"].append({"reason": "当前组合无法准确排除指定结构或构型，请核对各条款与原始编号。"})
    return revised, after, report


def install_prior_art(api, store, current):
    def current_base(db, project, plan, user, review=False):
        head = action_access(db, project, user, "prior_save" if review else "prior_preview")
        if head["head_id"] != plan.base_revision_id:
            raise HTTPException(409, "当前版本已更新，请打开最新草稿重新对照。")
        row = scoped(db, "revisions", project, plan.base_revision_id)
        if row["stage"] in (1, 2) and not row["reviewed_at"]:
            raise HTTPException(409, "请先确认当前基础稿或分层稿，再开始现有技术对照。")
        return row

    def context(db, project, plan, user, review=False):
        row = current_base(db, project, plan, user, review)
        records = decode(scoped(db, "batches", project, row["batch_id"])["records"])
        before = coverage_snapshot(db, project, row, records)
        if not before:
            raise HTTPException(409, "请等待当前草稿核算完成。")
        return row, records, before, prior_documents(db, project, plan.document_ids)

    @api.post("/api/projects/{project}/prior-art/preview")
    def preview(project: str, plan: c.PriorPreview, user=Depends(current)):
        base, records, before, documents = stable_read(store, lambda db: context(db, project, plan, user))
        _, _, report = preview_revision(base, records, before, documents, plan)
        report["preview_token"] = token_for(project, user["id"], plan, documents)
        return report

    @api.post("/api/projects/{project}/prior-art/revisions", status_code=201)
    def save(project: str, body: c.SavePrior, user=Depends(current)):
        plan = body.plan
        base, records, before, documents = stable_read(store, lambda db: context(db, project, plan, user, review=True))
        if token_for(project, user["id"], plan, documents) != body.preview_token:
            raise HTTPException(409, "本次试算与当前账号、材料或修改方案不符，请重新试算。")
        rules, result, report = preview_revision(base, records, before, documents, plan)
        if report["blocked"]:
            raise HTTPException(409, "请先处理试算结果中的范围问题。")
        rules["reason"] = body.reason
        rules["prior_review"] = {"before": report["before"], "excluded_input_ids": report["excluded_input_ids"],
                                 "excluded_structures": list(dict.fromkeys(plan.excluded_structures)),
                                 "evidence_signature": evidence_signature(documents)}
        with store.connection(write=True) as db:
            current_base(db, project, plan, user, review=True)
            current_documents = prior_documents(db, project, plan.document_ids)
            if token_for(project, user["id"], plan, current_documents) != body.preview_token:
                raise HTTPException(409, "对比材料已更新，请重新试算。")
            evidence_rows(db, project, rules["case_evidence_ids"], "case")
            evidence_rows(db, project, rules["support_evidence_ids"], "support")
            return save_revision(db, project, user["id"], rules, records, documents, outcome=result)

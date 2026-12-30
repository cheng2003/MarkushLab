"""Stage 1 review policy. A finite product-set match alone is not a release decision."""
from markush.errors import InvalidInput
from collections import defaultdict

from rdkit import rdBase

from markush.substituents.review.assignment_trace import input_assignment_trace
from markush.chemistry import chain_length_sites, identity, molecule, validate_chain_terms, ChainDomainError
from markush.claims.outline import stage1_draft
from markush.claims.body import stage1_claim_body
from markush.substituents.fragments.split import sub_definition_status
from .mutations import combo_key, term_key
from markush.formulas.names import naming_issues
from markush.claims.scope_audit import audit_stage1_scope
from markush.claims.text_audit import rendered_digest
from markush.claims.upper_layering import option_values

VERSION = 6  # Require final hydrogen counts and explicit accounting for unknown products.
RENDER_VERSION = 6  # Recheck visible skeletal labels and cut-bond figures on older drafts.
CHECKS = {"inputs", "variables", "reconstruction", "assignments", "fragments", "scope"}


def stage1_preview(rules, *, inherit=False):
    draft = stage1_draft(rules)
    content = stage1_claim_body(rules, draft, inherit=inherit)
    draft.update({key: content[key] for key in ("body", "fragments", "sub_definitions", "text_audit")})
    if rules["stage"] == 1:
        draft["structure_review"] = {
            "groups": [(draft["structures"][group["name"]]["label"], "、".join(group["assignments"]) or "无", group["core"])
                       for group in rules["groups"]],
            "inputs": content["inputs"],
            "mappings": content["mappings"],
        }
        from markush.claims.draft_review import audit_draft

        draft["local_review"] = audit_draft(rules, draft)
        from markush.substituents.skeletal import display_terms
        for group in rules["groups"]:
            rows = list(group["assignments"].values()) + list(group.get("combinations") or ())
            if display := display_terms(rows, molecule(group["core"])):
                draft["structures"][group["name"]]["display_text"] = display
    return draft


def limit_paragraphs(draft):
    return [{"group": block["fragment_edit"]["group"], "text": block["text"]}
            for block in draft["body"] if block.get("fragment_edit", {}).get("read_only")
            and block.get("text")]


def current_validation(result):
    report = result.get("validation") or {}
    claims = (result.get("draft_scope") or {}).get("claim_checks") or []
    return (result.get("engine") == f"RDKit {rdBase.rdkitVersion}"
            and report.get("version") == VERSION and report.get("render_version") == RENDER_VERSION
            and bool(report.get("render_digest")) and bool(claims)
            and [c.get("claim_id") for c in claims] == [r.get("claim_id") for r in result.get("claim_ranges", ())]
            and CHECKS <= (report.get("checks") or {}).keys()
            and all(key in report for key in ("status", "issues", "fragments", "rows", "equivalent_ids")))


def consistent_reference(alignment):
    return bool(alignment and alignment.get("status") == "consistent"
                and not alignment.get("review_ids") and not alignment.get("unassessed_ids"))


def clean_stage1(result):
    if not current_validation(result):
        return False
    report = result["validation"]
    scope = result["draft_scope"]
    return (report["status"] == "verified" and result.get("exact") is True
            and ("alignment" not in result or consistent_reference(result["alignment"]))
            and all(report["checks"].values()) and not report["issues"]
            and all(item.get("complete") and not item.get("extra_count") and not item.get("review")
                    and not item.get("failed_combinations")
                    and item.get("matched_count") == item.get("expected_count") == reference["structure_count"]
                    for item, reference in zip(scope["claim_checks"], result["claim_ranges"], strict=True))
            and scope.get("complete") is True and not scope.get("extra_count")
            and not any(scope.get(key) for key in ("missing_ids", "unverified_ids", "input_issue_count",
                                                    "extra_examples", "review", "failed_combinations", "work_limited", "examples_limited")))


def _equivalent_sites(terms, group):
    """Only collapse permutations of identical singly attached substituents.

    Each projected position must be occupied by one of the interchangeable
    terms. A possible swap with the core or a different value stays ambiguous.
    """
    if group.get("sub_definitions") or chain_length_sites(molecule(group["core"])):
        return set()
    classes = defaultdict(list)
    for term in terms:
        if (term.get("alignment") != "ambiguous" or len(term["slots"]) != 1
                or term.get("mapping_count", 0) > 3 or term["kind"] != "fragment"):
            continue
        value = molecule(term["value"])
        if not value or sum(not atom.GetAtomicNum() for atom in value.GetAtoms()) != 1:
            continue
        views = tuple((v["atom_indices"], v["bond_indices"], v["attachment_atoms"])
                      for v in term["mapping_examples"])
        classes[identity(value), views].append(term["term"])
    return {name for (_, views), names in classes.items() if len(names) == len(views) for name in names}


def _definition_issues(group, lines):
    """Recover the source IDs from the live assignments at each nesting level."""
    definitions = group.get("sub_definitions", ())
    if not definitions:
        return
    parents = defaultdict(lambda: defaultdict(set))
    for identifier, parts in group["assignments"].items():
        for term in parts:
            parents[None][term_key(term)].add(identifier)
    for definition in definitions:
        parent = definition.get("parent_id")
        sources = parents[(parent, definition["parent_index"]) if parent else None]
        for option in definition["options"]:
            owners = set()
            for fragment in option["fragments"]:
                smiles = fragment["smiles"]
                ids = sources.get(term_key(smiles), set())
                status = sub_definition_status(definition, option, smiles)
                if not ids or status == "unresolved":
                    code, reason = "invalid_sub_definition", "子变量无法还原当前父片段或来源已变更。"
                elif status == "ambiguous":
                    code, reason = "mapping_sub_definition", "无法唯一确定子变量的取代位置，请核对拆分模板。"
                else:
                    owners.update(ids)
                    continue
                for identifier in sorted(ids) or [None]:
                    yield {"code": code, "group": group["name"], "sites": definition["variables"],
                           "id": identifier, "line": lines.get(identifier), "reason": reason}
            for index, value in enumerate(option_values(option)):
                if value:
                    parents[definition["id"], index][term_key(value)].update(owners)


def validate_stage1(records, rules, result, independent_products):
    content = stage1_claim_body(rules, stage1_draft(rules), include_scope=True)
    scope = audit_stage1_scope(records, rules, independent_products, content=content, claim_ranges=result["claim_ranges"],
                              input_chirality=result.get("input_chirality"))
    result["draft_scope"] = scope
    emitted, listed = defaultdict(set), defaultdict(set)
    written_children = defaultdict(set)
    for definition in content["scope_definitions"]:
        if definition["parent"]:
            continue
        emitted[definition["name"]].update(term_key(t) for t in definition["terms"])
        for child in definition.get("children", ()):
            for option in child["options"]:
                for index, value in enumerate(option_values(option)):
                    key = term_key(value) if value else value
                    written_children[definition["name"]].add((child["id"], index, key))
        listed[definition["name"]].update(combo_key(parts) for parts in definition["witness_candidates"])
    groups = {g["name"]: g for g in rules["groups"]}
    allowed = {name: {combo_key(c) for c in g["combinations"]}
               for name, g in groups.items() if g.get("combinations") is not None}
    lines = {r["id"]: r.get("line") for r in records if not r["problems"]}
    name_issues = naming_issues(rules)
    issues = list(name_issues)
    issues.extend(item for group in groups.values() for item in _definition_issues(group, lines))
    invalid_sources = {(item["group"], item["id"]) for item in issues}
    fragments = {}
    rows = []
    equivalent_ids = []
    constrained = {name: core for name, g in groups.items()
                   if (core := molecule(g["core"])) and chain_length_sites(core)}
    for record in records:
        trace = input_assignment_trace(record, rules)
        identifier = record["id"]
        line = record.get("line")
        row = {"line": line, "id": identifier, "status": trace["status"], "assignments": trace["assignments"]}
        rows.append(row)
        for evidence in trace.get("partial_evidence", ()):
            issues.append({"code": "mapping_pending", "group": evidence["group"], "id": identifier,
                           "line": line, "reason": evidence["reason"], "sites": []})
            invalid_sources.add((evidence["group"], identifier))
        for assignment in trace["assignments"]:
            name = assignment["group"]
            group = groups[name]
            parts = group["assignments"][identifier]
            terms = assignment["terms"]
            local = []

            def flag(code, reason, sites=()):
                local.append({"id": identifier, "line": line, "group": name, "code": code,
                              "sites": list(sites), "reason": reason})

            if assignment["missing_sites"]:
                flag("missing_sites", "缺少变量取值：" + "、".join(assignment["missing_sites"]), assignment["missing_sites"])
            for child in assignment.get("sub_definitions", ()):
                if child["status"] != "verified" and (name, identifier) not in invalid_sources:
                    flag("mapping_sub_definition", "子变量存在多套取值，请核对拆分模板。",
                         [entry["name"] for entry in child["values"]])
                for index, value in enumerate(child["values"]):
                    key = term_key(value["value"]) if value["value"] else None
                    if child["status"] == "verified" and (child["id"], index, key) not in written_children[name]:
                        flag("not_emitted", "该分子的子变量取值未列入本通式正文。", [value["name"]])
                for position in child.get("positions", ()):
                    if position["alignment"] != "unique":
                        reason = {"ambiguous": "子变量在原分子中的原子归属有歧义。",
                                  "limit": "子变量原子映射搜索达到上限。"}.get(
                                      position["alignment"], "未能在父片段内定位子变量。")
                        flag("mapping_sub_position", reason, [position["name"]])
            if ((name in allowed and combo_key(parts) not in allowed[name])
                    or (assignment["status"] == "rebuilt" and combo_key(parts) not in listed[name])):
                flag("assignment_not_allowed", "逐分子取值与允许组合不一致，请核对切割边界或组合限定。")
            if name in constrained:
                try:
                    validate_chain_terms(constrained[name], parts)
                except ChainDomainError as exc:
                    flag("chain_domain", str(exc))
            equivalent = _equivalent_sites(terms, group) if any(t.get("alignment") == "ambiguous" for t in terms) else set()
            if equivalent or any(term.get("alignment") == "equivalent" for term in terms):
                equivalent_ids.append(identifier)
            for term in terms:
                key = term_key(term["term"])
                if key not in emitted[name]:
                    flag("not_emitted", "该分子的具体取值未列入本通式正文。", term["sites"])
                if term["term"] in equivalent:
                    term["alignment"] = "equivalent"
                elif term.get("alignment") in ("ambiguous", "limit", "unavailable") and term["kind"] != "absent":
                    reason = {"limit": "原子映射搜索达到上限。", "ambiguous": "存在不同的原子归属，请核对变量位置。",
                              "unavailable": "未能定位原分子中的片段。"}[term["alignment"]]
                    flag("mapping_" + term["alignment"], reason, term["sites"])
            issues.extend(local)
            pending = bool(local) or trace["status"] != "rebuilt" or (name, identifier) in invalid_sources
            for term in terms:
                key = term_key(term["term"])
                entry = fragments.setdefault((name, key), {
                    "group": name, "term": term["term"], "sites": term["sites"], "slots": term["slots"],
                    "kind": term["kind"], "emitted": key in emitted[name], "input_ids": [], "pending_ids": [],
                })
                entry["input_ids"].append(identifier)
                if pending:
                    entry["pending_ids"].append(identifier)
            for child in assignment.get("sub_definitions", ()):
                for index, value in enumerate(child["values"]):
                    kind = value["kind"]
                    term = value["value"] or ("H" if kind == "hydrogen" else "待核对")
                    key = term_key(value["value"]) if value["value"] else None
                    slot = (child["id"], index, key)
                    entry = fragments.setdefault((name, slot, kind), {
                        "group": name, "term": term, "sites": [value["name"]],
                        "slots": [f"{child['id']}/{index}"], "kind": kind, "parent": child["variable"],
                        "emitted": kind != "unresolved" and slot in written_children[name],
                        "input_ids": [], "pending_ids": [],
                    })
                    entry["input_ids"].append(identifier)
                    if pending or kind == "unresolved":
                        entry["pending_ids"].append(identifier)
    text_ok = content["text_audit"]["ok"]
    checks = {
        "inputs": not (result["pending"] or result["unassigned_ids"]) and len(rows) == len(records),
        "variables": not name_issues and not any(
            i["code"] in ("missing_sites", "chain_domain", "invalid_sub_definition") for i in issues),
        "reconstruction": len(result["verified_ids"]) == len(records) and not result["issues"],
        "assignments": not any(i["code"].startswith("mapping_") or i["code"] == "assignment_not_allowed" for i in issues),
        "fragments": text_ok and all(item["emitted"] for item in fragments.values()),
    }
    if "alignment" in result:
        checks["reference"] = consistent_reference(result["alignment"])
    status = scope_status(result, checks, issues, text_ok)
    result["validation"] = {"version": VERSION, "render_version": RENDER_VERSION,
                            "render_digest": rendered_digest(content),
                            "status": status, "checks": checks, "issues": issues,
                            "fragments": list(fragments.values()), "equivalent_ids": equivalent_ids, "rows": rows}


def scope_status(result, checks, issues, text_ok):
    """Same verdict for both the initial pass and a later, more complete scope audit."""
    scope = result["draft_scope"]
    checks["scope"] = scope["complete"] and not (scope["missing_ids"] or scope["extra_count"] or scope["input_issue_count"])
    if (issues or not text_ok or not checks.get("reference", True)
            or result["issues"] or result["pending"] or result["unassigned_ids"]
            or scope["missing_ids"] or (result["missing_ids"] and not result["truncated"])):
        status = "needs_correction"
    elif not scope["complete"] or result["truncated"]:
        status = "partial"
    elif scope["extra_count"] or result["extras"]:
        status = "expanded"
    elif result["exact"] and all(checks.values()):
        status = "verified"
    else:
        status = "needs_correction"
    return status


def repair_issue_details(issues, limit=3):
    """Combine positions from the same input without hiding the other failed IDs."""
    rows = defaultdict(list)
    for issue in issues:
        key = (issue.get("id"), issue.get("line"), issue.get("reason") or issue["code"])
        rows[key].extend(issue.get("sites", ()))
    lines = []
    for (identifier, line, reason), sites in list(rows.items())[:limit]:
        where = f"编号 {identifier}" if identifier is not None else f"第 {line} 行" if line else "整批"
        positions = "、".join(dict.fromkeys(sites))
        lines.append(f"{where}{f'（{positions}）' if positions else ''}：{reason}")
    if len(rows) > limit:
        lines.append(f"另有 {len(rows) - limit} 项待核对。")
    return " ".join(lines)


def failed_assignments(outcome, identifiers):
    """Row evidence shared by first drawing and repair, independent of whole-draft policy."""
    ids = set(identifiers)
    failed = ids.difference(outcome["verified_ids"])
    failed.update(ids.intersection(outcome["draft_scope"]["missing_ids"]))
    failed.update(ids.intersection(i.get("id") for i in outcome["validation"]["issues"]))
    return failed


def verified_cut_plan(plan, ids):
    """A comparison may never promote a blocked or incomplete selection."""
    summary, outcome = plan["summary"], plan["outcome"]
    return (bool(ids) and set(ids).issubset(summary["applied_ids"])
            and not (summary.get("blocked_reasons") or summary["lost"] or summary["scope_lost"]
                     or outcome["claim_issues"] or not summary["checks"]["fragments"]
                     or failed_assignments(outcome, ids)))


def trial_summary(outcome, total, can_apply, withheld=()):
    scope = outcome["draft_scope"]
    count = len(outcome["verified_ids"])
    return dict(can_apply=can_apply, after=count, total=total, remaining=total-count,
                scope_complete=scope["complete"], extra_count=scope["extra_count"],
                withheld_ids=list(withheld))


def check_repair(before, after, identifiers):
    """Accept a partial repair only if it preserves all prior successful assignments."""
    verified = set(before["verified_ids"])
    changed = set(identifiers)
    if not changed or verified & changed:
        raise InvalidInput("建议包含已回拼的编号或未选中待修正编号，请刷新后核对。")
    if not (verified | changed).issubset(after["verified_ids"]):
        failed = sorted((verified | changed).difference(after["verified_ids"]))
        raise InvalidInput("建议无法保持原有正确结果或未能修复所选编号。请核对编号 " + "、".join(failed[:8]) + "。")

    def key(item):
        return (item.get("id"), item.get("line"), item["group"], item["code"], tuple(item["sites"]))

    prior = {key(item) for item in before["validation"]["issues"]}
    blocking = [item for item in after["validation"]["issues"]
                if item.get("id") in changed or key(item) not in prior]
    if blocking:
        raise InvalidInput("建议仍有变量分配或片段完整性问题。" + repair_issue_details(blocking))
    if any(issue not in before["claim_issues"] for issue in after["claim_issues"]):
        raise InvalidInput("建议引入新的条款范围问题，请核对组合限定。")
    old_scope, new_scope = before["draft_scope"], after["draft_scope"]
    if (set(old_scope["covered_ids"]) - set(new_scope["covered_ids"])
            or changed.intersection(new_scope["missing_ids"])):
        raise InvalidInput("建议导致成文范围漏掉原有或本次修复的化合物，请核对关联限定。")

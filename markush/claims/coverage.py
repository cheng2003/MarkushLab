"""Evaluate reconstructed structures against claim ranges and existing records."""
from rdkit import Chem, rdBase
from markush.chemistry import coverage, identity, molecule
from markush.storage import decode


def groups_for_claim(rules, claim):
    groups = rules["groups"]
    if claim.get("parent"):
        parent = next(item for item in rules["claims"] if item["id"] == claim["parent"])
        groups = groups_for_claim(rules, parent)
    restrictions = claim.get("combinations", {})
    return [{**group, "combinations": restrictions[group["name"]]} if group["name"] in restrictions else group
            for group in groups if claim.get("groups") is None or group["name"] in claim["groups"]]


def structure_delta(before, after):
    return {"added": sorted(after - before), "retained": sorted(after & before), "removed": sorted(before - after)}


def independent_expanded(result, changes):
    independent_ids = {claim["claim_id"] for claim in result["claim_ranges"] if not claim.get("parent")}
    return any(row["added"] for row in changes["claims"] if row["claim_id"] in independent_ids)


def range_comparison(before, after, records):
    before_total = set(before["generated_smiles"])
    after_total = set(after["generated_smiles"])
    previous = {item["claim_id"]: item for item in before["claim_ranges"]}
    current = {item["claim_id"]: item for item in after["claim_ranges"]}
    claims = []
    for item in after["claim_ranges"]:
        base = previous.get(item["claim_id"]) or previous.get(item["parent"]) or current.get(item["parent"])
        if "structures" not in item or (base and "structures" not in base):
            continue
        claims.append({"claim_id": item["claim_id"], "before_claim_id": base["claim_id"] if base else None,
                       "complete": item["complete"] and (not base or base["complete"]),
                       **structure_delta(set(base["structures"]) if base else set(), set(item["structures"]))})
    ids = {}
    for record in records:
        if not record["problems"]:
            ids.setdefault(record["key"], []).append(record["id"])
    return {"complete": before["complete"] and after["complete"], "input_ids": ids, "claims": claims,
            **structure_delta(before_total, after_total)}


def coverage_snapshot(db, project, revision, records):
    row = db.execute(
        "SELECT result FROM jobs WHERE project_id=? AND kind='coverage' AND target=? AND status='done'",
        (project, revision["id"]),
    ).fetchone()
    result = decode(row["result"]) if row else None
    from markush.revisions.validation import current_validation
    if result and ((revision["stage"] == 1 and not current_validation(result))
                   or any("structures" not in claim for claim in result["claim_ranges"])):
        return calculate(records, decode(revision["data"]), [], lambda _: None, alignment=result.get("alignment"))
    return result


def compare_prior(result, documents):
    if not documents:
        return []
    signatures = {}

    def stereo(smiles):
        if smiles not in signatures:
            mol = molecule(smiles)
            unspecified = any(site.specified == Chem.StereoSpecified.Unspecified for site in Chem.FindPotentialStereo(mol))
            Chem.RemoveStereochemistry(mol)
            signatures[smiles] = identity(mol), unspecified
        return signatures[smiles]

    comparisons = []
    for claim in result["claim_ranges"]:
        products = set(claim["structures"])
        connectivity = {}
        if any(item["smiles"] for document in documents for item in document["evidence"]):
            for key in sorted(products):
                graph, unspecified = stereo(key)
                connectivity.setdefault(graph, []).append((key, unspecified))
        for document in documents:
            confirmed = [item for item in document["evidence"] if item["smiles"]]
            matches, stereo_review = [], []
            for item in confirmed:
                smiles = item["smiles"]
                graph, unspecified = stereo(smiles)
                hit = {"evidence_id": item["id"], "page": item["page"], "label": item["label"], "smiles": smiles}
                if smiles in products and not unspecified:
                    matches.append(hit)
                ambiguous = [key for key, pending in connectivity.get(graph, []) if pending or unspecified]
                if ambiguous:
                    stereo_review.append({**hit, "possible_structures": ambiguous})
            reasons = []
            if not confirmed:
                reasons.append("尚无人工确认的具体结构。请核对原件并补录图式。")
            if any(not item["smiles"] for item in document["evidence"]):
                reasons.append("原件中的文字、通式及未录入结构仍需人工核查。")
            if document.get("pages_without_text"):
                reasons.append("部分原件页缺少文字，请按页核对图式。")
            if not claim["complete"]:
                reasons.append("该条款只完成部分结构核算。")
            if stereo_review:
                reasons.append("有连接相同且立体信息未指定的结构，需核对实际构型。")
            if confirmed and not products:
                reasons.append("该条款没有已枚举的结构。")
            status = ("structure_hit" if matches else "manual_required" if reasons
                      else "no_hit_in_confirmed_structures")
            comparisons.append({"claim_id": claim["claim_id"], "document_id": document["id"],
                                "title": document["title"], "publication": document.get("publication", ""),
                                "published": document.get("published", ""), "status": status,
                                "confirmed_structure_count": len({item["smiles"] for item in confirmed}),
                                "evidence_ids": [item["id"] for item in document["evidence"]],
                                "matches": matches, "stereo_review": stereo_review, "review_reasons": reasons})
    return comparisons


def calculate(records, rules, prior, progress, *, alignment=None):
    progress("逐编号回拼并核算范围")
    result = coverage(records, rules["groups"], rules["scope"])
    result["engine"] = f"RDKit {rdBase.rdkitVersion}"
    claim_results = {}
    claim_problems = []
    claim_blockers = []
    claim_ranges = []
    stage_one = rules.get("stage") == 1
    independent_products = set()
    for claim in rules["claims"]:
        groups = groups_for_claim(rules, claim)
        if groups == rules["groups"]:
            result_for_claim = result
        else:
            group_ids = {number for group in groups for number in group["assignments"]}
            inputs = [row for row in records if row["id"] in group_ids]
            result_for_claim = coverage(inputs, groups, rules["scope"])
        products = set(result_for_claim["generated_smiles"])
        claim_results[claim["id"]] = (products, result_for_claim["complete"])
        parent = claim.get("parent")
        complete = result_for_claim["complete"]
        relation = "independent" if not parent else "partial"
        outside = set()
        if stage_one:
            if not parent:
                independent_products.update(products)
            if not products or result_for_claim["issues"] or result_for_claim["truncated"]:
                claim_problems.append({"claim_id": claim["id"], "reason": "条款没有完整、可回拼的有限结构。"})
        if not parent and rules.get("stage") == 3 and not products:
            claim_blockers.append({"claim_id": claim["id"], "reason": "独立项没有有效的有限结构。"})
        if parent:
            parent_products, parent_complete = claim_results[parent]
            outside = products - parent_products
            if rules.get("stage") in (2, 3):
                if result_for_claim["issues"] or result_for_claim["truncated"]:
                    claim_blockers.append({"claim_id": claim["id"], "reason": "从属项的组合无法完整回拼。"})
                elif not products or outside:
                    claim_blockers.append({"claim_id": claim["id"], "reason":
                                           "从属项包含母项以外的结构。" if outside else "从属项的有限范围为空。"})
            if parent_complete and complete:
                if outside:
                    relation = "outside_parent"
                elif not products:
                    relation = "empty"
                elif products == parent_products:
                    relation = "equal"
                else:
                    relation = "subset"
            reasons = {
                "outside_parent": "从属项包含母项以外的结构。",
                "empty": "从属项的有限范围为空。",
                "equal": "从属项与母项范围相同，需补充限定。",
                "partial": "从属项与母项的范围关系待人工复核。",
            }
            if relation in reasons and (relation not in {"empty", "equal"} or rules.get("stage") in (2, 3)):
                claim_problems.append({"claim_id": claim["id"], "reason": reasons[relation]})
        claim_ranges.append({"claim_id": claim["id"], "parent": parent, "structure_count": len(products),
                             "listing_truncated": result_for_claim["truncated"],
                             "complete": complete, "relation": relation, "structures": sorted(products),
                             "outside_parent_smiles": sorted(outside),
                             "parent_excluded_smiles": sorted(parent_products - products) if parent else []})
    if stage_one and independent_products != set(result["generated_smiles"]):
        claim_problems.append({"claim_id": None, "reason": "独立项合计覆盖的结构与基础通式的结构集合不同。"})
    result["claim_ranges"] = claim_ranges
    result["claim_issues"] = claim_problems
    result["claim_blockers"] = claim_blockers
    if claim_problems:
        result["exact"] = False
    if stage_one:
        from markush.revisions.validation import validate_stage1

        progress("逐分子核对变量、片段来源与成文范围")
        if alignment is not None:
            result["alignment"] = alignment
        validate_stage1(records, rules, result, independent_products)
    result["prior_comparison"] = compare_prior(result, prior)
    return result

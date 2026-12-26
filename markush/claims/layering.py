import re

from fastapi import Body, Depends, HTTPException, Request
from fastapi.responses import Response

from markush import contracts as c
from markush.exports.chemdraw import EditableFigures, word_available
from .outline import stage1_draft
from markush.exports.drafts import upper_draft_docx
from .body import stage1_claim_body
from markush.substituents.notation import fragment_sites
from .generalization import generalize_rules
from .generalization_rules import (
    RULE_PUBLICATION, default_rule_config, read_rule_state, upper_opinion_basis, validate_rule_config, write_rule_state,
)
from markush.projects.access import action_access, evidence_rows, scoped, stable_read, word_access
from markush.exports.delivery import render_word, word_attachment
from markush.storage import audit, decode, encode, fingerprint, now, save_revision
from markush.work import calculate, coverage_snapshot, groups_for_claim, independent_expanded, range_comparison


def read_layering_context(db, project, head, opinion):
    if head["head_id"] != opinion["revision_id"]:
        raise HTTPException(409, "建议针对较早的版本。请在当前草稿重新准备建议。")
    packet = scoped(db, "packets", project, opinion["packet_id"])
    base = scoped(db, "revisions", project, opinion["revision_id"])
    if packet["task"] != "layering" or base["stage"] not in (1, 2) or (base["stage"] == 1 and not base["reviewed_at"]):
        raise HTTPException(409, "请从已确认的基础稿或当前分层稿准备建议。")
    records = decode(scoped(db, "batches", project, base["batch_id"])["records"])
    before = coverage_snapshot(db, project, base, records)
    if not before:
        raise HTTPException(409, "请等待当前草稿完成核算。")
    suggestion = decode(opinion["body"])
    refs = evidence_rows(db, project, suggestion["evidence_ids"], allow_withdrawn=True)
    return base, records, before, suggestion, refs


def make_preview(base, records, before, suggestion, refs):
    plan = suggestion.get("layering")
    dependent = plan.get("dependent_combinations", {}) if plan else {}
    layers = plan.get("layers", []) if plan else []
    can_preview = plan and (plan["edits"] or plan["observed_dependent"] or dependent or layers)
    kinds = {ref.get("kind") for ref in refs}
    gaps = []
    if "case" not in kinds:
        gaps.append("缺参考案例页。请到材料区选取能说明写法或分层思路的证据。")
    if None in kinds:
        gaps.append("有证据已撤回。请回材料区重新选择。")
    if not can_preview:
        gaps.append("缺可核算的结构或组合修改。请补充建议，或使用手动规则。")
    if plan and plan["review_gap"]:
        gaps.append(plan["review_gap"])
    if not can_preview:
        return {"gaps": gaps, "references": refs}

    rules = decode(base["data"])
    rules.pop("layering_application", None)
    target = next((claim for claim in rules["claims"] if claim["id"] == suggestion["claim_id"]), None)
    if not target or target["parent"]:
        return {"gaps": gaps + ["可直接试算的建议须定位到独立项。"], "references": refs}
    groups = {group["name"]: group for group in rules["groups"]}
    for edit in plan["edits"]:
        group = groups.get(edit["group"])
        if not group or (target["groups"] is not None and edit["group"] not in target["groups"]):
            return {"gaps": gaps + ["建议中的通式不在所选独立项内。"], "references": refs}
        if any(claim is not target and not claim["parent"] and
               (claim["groups"] is None or edit["group"] in claim["groups"]) for claim in rules["claims"]):
            return {"gaps": gaps + ["该通式同时用于其他独立项。请在手动规则中核对相关条款。"], "references": refs}
        allowed = group["combinations"] if group["combinations"] is not None else group["assignments"].values()
        combos = {tuple(sorted(combo)): combo for combo in allowed}
        for combo in edit["remove"]:
            if combos.pop(tuple(sorted(combo)), None) is None:
                gaps.append("建议移除的组合在当前通式中找不到。")
        for combo in edit["add"]:
            combos[tuple(sorted(combo))] = combo
        group["combinations"] = list(combos.values())
    if plan["observed_dependent"] or dependent:
        names = groups if target["groups"] is None else target["groups"]
        observed = {name: list(groups[name]["assignments"].values()) for name in names}
        for name, combinations in dependent.items():
            allowed = {tuple(sorted(parts)) for parts in observed.get(name, [])}
            if not combinations or any(tuple(sorted(parts)) not in allowed for parts in combinations):
                return {"gaps": gaps + ["建议的从属项包含未经核对的输入组合。"], "references": refs}
        combinations = dependent or observed
        claim_groups = list(dependent) if dependent else target["groups"]
        add_dependent(rules, target, claim_groups, combinations)
    try:
        layer_notes = add_layers(rules, target, layers, refs)
    except ValueError as error:
        return {"gaps": gaps + [str(error)], "references": refs}
    rules.update(stage=2, parent_id=base["id"], title="分层权利要求草稿", prior_document_ids=[],
                 case_evidence_ids=[ref["id"] for ref in refs if ref.get("kind") == "case"],
                 support_evidence_ids=[ref["id"] for ref in refs if ref.get("kind") == "support"])
    try:
        rules = c.Revision.model_validate(rules).model_dump()
    except ValueError:
        return {"gaps": gaps + ["建议超出当前规则支持的条款或组合格式，请调整后重试。"], "references": refs}
    result = calculate(records, rules, [], lambda _: None)
    delta = range_comparison(before, result, records)
    findings = result["issues"] + result["claim_issues"]
    if "support" not in kinds and independent_expanded(result, delta):
        gaps.append("缺本案支持页。请选取支持新增结构的本案依据后再采纳。")
    if not result["complete"]:
        gaps.append("有限规则尚未完整核算。请查看核算问题或通过手动规则复核开放限定。")
    if result["missing_ids"]:
        gaps.append("独立项漏覆盖基础编号 " + "、".join(result["missing_ids"]) + "。")
    if findings:
        gaps.extend(dict.fromkeys(item["reason"] for item in findings))
    proposed_ids = {note["claim_id"] for note in layer_notes}
    if any(row["claim_id"] in proposed_ids and row["relation"] != "subset" for row in result["claim_ranges"]):
        gaps.append("分层建议中的每条从属权利要求须比直接母项范围更窄。")
    previous_claim_ids = {claim["claim_id"] for claim in before["claim_ranges"]}
    if not any(row["added"] or row["removed"] or row["claim_id"] not in previous_claim_ids
               for row in delta["claims"]):
        gaps.append("该建议未改变结构范围或从属层级。")
    draft = stage1_draft(rules)
    try:
        rendered = stage1_claim_body(rules, draft, inherit=True)
        draft = {**draft, **{key: rendered[key] for key in ("body", "fragments", "text_audit")}}
    except (ValueError, KeyError, TypeError):
        pass
    return {"gaps": gaps, "references": refs, "rules": rules, "result": result,
            "comparison": delta, "draft": draft, "layer_notes": layer_notes}


def add_dependent(rules, parent, groups, combinations):
    for claim in rules["claims"]:
        if (claim["parent"] == parent["id"] and claim["groups"] == groups
                and claim["combinations"] == combinations and not claim["text"]):
            return claim
    ids = {claim["id"] for claim in rules["claims"]}
    number = next(index for index in range(1, len(ids) + 2) if f"C{index}" not in ids)
    claim = c.Claim(id=f"C{number}", parent=parent["id"], groups=groups, combinations=combinations).model_dump()
    rules["claims"].append(claim)
    return claim


def layer_sites(restrict):
    sites = {}
    for label, values in restrict.items():
        digits = re.sub(r"\D", "", str(label))
        if not digits:
            raise ValueError("位点名称请写成 R1、X1 或数字。")
        sites[int(digits)] = list(values)
    return sites


def restricted_combinations(group, restrict):
    """Keep the parent's own combinations whose listed sites take the chosen values."""
    wanted = layer_sites(restrict)
    inherited = group["combinations"] if group["combinations"] is not None else list(group["assignments"].values())
    selected = []
    for combo in inherited:
        by_site, shared = {}, set()
        for part in combo:
            sites = fragment_sites(part)
            if len(sites) == 1:
                by_site[sites[0]] = part
            else:
                shared.update(sites)
        if set(wanted) & shared:
            raise ValueError("该位点由双价片段连接，暂不支持按位点限定。")
        if all(site in by_site and by_site[site] in set(values) for site, values in wanted.items()):
            selected.append(list(combo))
    return selected


def split_values(combos, site):
    counts = {}
    for combo in combos:
        found = [part for part in combo if fragment_sites(part) == (site,)]
        if len(found) != 1:
            return None
        counts[found[0]] = counts.get(found[0], 0) + 1
    return counts


def best_split(combos):
    sites = set()
    for combo in combos:
        for part in combo:
            sites.update(fragment_sites(part))
    best = None
    for site in sorted(sites):
        counts = split_values(combos, site)
        if not counts or len(counts) < 2:
            continue
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        chosen, running = [], 0
        for part, count in ordered:
            chosen.append(part)
            running += count
            if running >= len(combos) * 0.5 and len(chosen) < len(ordered):
                break
        if len(chosen) >= len(ordered):
            continue
        score = abs(0.5 - running / len(combos))
        if best is None or score < best[0]:
            best = (score, site, chosen, running / len(combos))
    return best


def program_layering(rules, claim_id, evidence_ids):
    """Deterministic baseline used when the model proposes no computable change."""
    root = next((claim for claim in rules["claims"] if claim["id"] == claim_id), None)
    if root is None or root.get("parent") or not evidence_ids:
        return None
    groups = groups_for_claim(rules, root)
    if len(groups) != 1:
        return None
    group = groups[0]
    combos = [list(combo) for combo in (group["combinations"] if group["combinations"] is not None
                                        else group["assignments"].values())]
    if len(combos) < 3:
        return None
    layers, current, parent_layer = [], combos, 0
    for _ in range(2):
        best = best_split(current)
        if not best:
            break
        _, site, chosen, ratio = best
        layers.append({"parent_layer": parent_layer, "restrict": {f"R{site}": chosen},
                       "text": f"程序按基础稿位点取值收窄 R{site}，保留 {len(chosen)} 个已出现取值"
                               f"（约 {round(ratio * 100)}% 的结构）；请核对取舍依据。",
                       "evidence_ids": []})
        current = [combo for combo in current
                   if next((part for part in combo if fragment_sites(part) == (site,)), None) in chosen]
        parent_layer = len(layers)
    if not layers:
        return None
    return {"severity": "warning",
            "text": "模型回复缺少可用于分层的结构化改动。工作台按基础稿位点取值生成初始分层，请核对。",
            "claim_id": claim_id, "evidence_ids": evidence_ids[:2], "layering": {"layers": layers}}


def add_layers(rules, root, layers, refs):
    claims = [root]
    notes = []
    evidence = {ref["id"]: ref for ref in refs}
    for layer in layers:
        citations = layer["evidence_ids"]
        if any(identifier not in evidence for identifier in citations):
            raise ValueError("从属建议须引用本次选中的证据。")
        if not 0 <= layer["parent_layer"] < len(claims):
            raise ValueError("从属层须引用独立项或前面的一层。")
        parent = claims[layer["parent_layer"]]
        groups = {group["name"]: group for group in groups_for_claim(rules, parent)}
        if layer.get("restrict"):
            if len(groups) != 1:
                raise ValueError("按位点限定需在单一通式的条款上使用。")
            name, group = next(iter(groups.items()))
            inherited = group["combinations"] if group["combinations"] is not None else list(group["assignments"].values())
            allowed = {tuple(sorted(combo)) for combo in inherited}
            selected = restricted_combinations(group, layer["restrict"])
            if not selected:
                wanted = layer_sites(layer["restrict"])
                available = {}
                for combo in inherited:
                    for part in combo:
                        sites = fragment_sites(part)
                        if len(sites) == 1:
                            values = available.setdefault(sites[0], [])
                            if part not in values:
                                values.append(part)
                detail = "；".join(
                    f"R{site} 现有 {len(available.get(site, []))} 个取值"
                    f"（例如 {'、'.join(available.get(site, [])[:3]) or '无'}）"
                    for site in sorted(wanted))
                raise ValueError(f"位点限定的取值不在直接母项中：{detail}。")
            if {tuple(sorted(combo)) for combo in selected} == allowed:
                raise ValueError("位点限定没有排除任何结构。")
            combinations = {name: selected}
        else:
            combinations = layer["combinations"]
            for name, choices in combinations.items():
                group = groups.get(name)
                if not group:
                    raise ValueError("从属建议只能选择直接母项中的通式。")
                inherited = group["combinations"] if group["combinations"] is not None else group["assignments"].values()
                allowed = {tuple(sorted(combo)) for combo in inherited}
                if not choices or any(tuple(sorted(combo)) not in allowed for combo in choices):
                    raise ValueError("从属建议包含超出直接母项的组合。")
        claim = add_dependent(rules, parent, list(combinations), combinations)
        if any(note["claim_id"] == claim["id"] for note in notes):
            raise ValueError("分层建议重复限定了同一条款。")
        claims.append(claim)
        notes.append({"claim_id": claim["id"], "text": layer["text"], "evidence_ids": citations})
    return notes


def install_layering(api, store, current):
    def authorized_rules(project, user):
        def read(db):
            action_access(db, project, user, "layer_preview")
            state = read_rule_state(db)
            # The process switch may also change without a database commit.
            action_access(db, project, user, "layer_preview")
            return state

        return stable_read(store, read)

    def upper_source(db, project, opinion, user):
        head = action_access(db, project, user, "layer_preview")
        row = scoped(db, "opinions", project, opinion)
        packet = scoped(db, "packets", project, row["packet_id"])
        if packet["task"] != "upper_layering" or packet["revision_id"] != row["revision_id"]:
            raise HTTPException(404, "上位分层稿不存在。")
        base = dict(scoped(db, "revisions", project, row["revision_id"]))
        suggestion = decode(row["body"])
        upper = {**suggestion["upper_draft"], "model": suggestion.get("model"), "source": row["source"]}
        refs = evidence_rows(db, project, suggestion["evidence_ids"], allow_withdrawn=True)
        upper["opinion_token"], config = upper_opinion_basis(db, suggestion)
        action_access(db, project, user, "layer_preview")
        return head, base, upper, refs, config

    def requires_token(draft):
        # A bare URL can identify only an unedited, materialized opinion.
        return draft.get("generalization") is None or "rule_config" in draft

    def read_upper(project, opinion, user, *, tokens=None):
        snapshot = stable_read(store, lambda db: upper_source(db, project, opinion, user))
        head, base, upper, refs, config = snapshot
        if tokens is not None and (tokens or requires_token(upper)):
            if tokens != [upper["opinion_token"]]:
                raise HTTPException(409, "上位意见或概括规则已更新，请刷新预览后重新下载。")
        return head, base, render_upper(base, upper, config), upper, refs

    def render_upper(base, upper, config):
        rules = decode(base["data"])
        generalization = upper.get("generalization")
        if generalization is None:
            generalization = generalize_rules(rules, upper["definitions"], rule_config=config)
            upper["generalization"] = generalization
        draft = stage1_draft(rules)
        content = stage1_claim_body(
            rules, draft, upper=upper["definitions"],
            generalization=generalization,
            patent_guidance=upper.get("patent_guidance"),
        )
        if content["text_audit"].get("name_conflicts"):
            raise HTTPException(409, "上位稿变量重名，请重新生成并核对分层定义。")
        if any("片段插图或顺序与文字不一致" in issue for issue in content["text_audit"]["issues"]):
            raise HTTPException(409, "分层稿正文尚未通过结构图核对。")
        return {**draft, **content}

    @api.get("/api/projects/{project}/layering/rules")
    def get_generalization_rules(project: str, user=Depends(current)):
        config, token = authorized_rules(project, user)
        return {"rules": config, "default_rules": default_rule_config(), "rules_token": token}

    @api.put("/api/projects/{project}/layering/rules")
    def update_generalization_rules(project: str, payload: dict = Body(...), user=Depends(current)):
        # The version check, publication and audit share this write transaction.
        with store.connection(write=True) as db:
            action_access(db, project, user, "layer_rules")
            _, token = read_rule_state(db)
            if payload.get("rules_token") != token:
                raise HTTPException(409, "请重新读取当前全局规则，再确认发布。")
            reset = payload.get("reset") is True
            try:
                config = default_rule_config() if reset else validate_rule_config(payload.get("rules"))
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                raise HTTPException(400, str(exc)) from exc
            publication = audit(db, project, user["id"], RULE_PUBLICATION, "default" if reset else "custom")
            token = write_rule_state(db, config, publication)
        return {"rules": config, "rules_token": token}

    def current_upper(db, project, opinion, user, apply, use_default):
        head = action_access(db, project, user, "layer_apply" if apply else "layer_preview")
        row = scoped(db, "opinions", project, opinion)
        packet = scoped(db, "packets", project, row["packet_id"])
        if packet["task"] != "upper_layering" or packet["revision_id"] != row["revision_id"]:
            raise HTTPException(404, "上位分层稿不存在。")
        base = scoped(db, "revisions", project, row["revision_id"])
        if (row["status"] != "open" or head["head_id"] != base["id"] or head["batch_id"] != base["batch_id"]
                or base["stage"] != 1 or not base["reviewed_at"]):
            raise HTTPException(409, "建议或基础稿已更新，请重新准备建议。")
        suggestion = decode(row["body"])
        refs = evidence_rows(db, project, suggestion["evidence_ids"])
        token, config = upper_opinion_basis(db, suggestion)
        if config is None and use_default:
            config, _ = read_rule_state(db)
        action_access(db, project, user, "layer_apply" if apply else "layer_preview")
        return row, base, refs, token, config

    @api.post("/api/projects/{project}/layering/upper/{opinion}/regeneralize")
    def regeneralize_upper(project: str, opinion: str, payload: dict = Body(default={}), user=Depends(current)):
        # The legacy explicit save flag only applies the result to this opinion.
        apply = payload.get("apply", payload.get("save_rules")) is True
        use_default = payload.get("rules") is None
        snapshot = stable_read(store, lambda db: current_upper(db, project, opinion, user, apply, use_default))
        row, base, refs, token, default_config = snapshot
        suggestion = decode(row["body"])
        draft = suggestion["upper_draft"]
        if ("opinion_token" in payload or requires_token(draft)) and payload.get("opinion_token") != token:
            raise HTTPException(409, "建议或概括规则已更新，请刷新后重试。")
        splits = payload.get("split_variables", (draft.get("generalization") or {}).get("split_variables", []))
        if not isinstance(splits, list) or not all(isinstance(key, str) for key in splits):
            raise HTTPException(400, "分句选项格式无效。")
        try:
            config = default_config if use_default else validate_rule_config(payload["rules"])
            draft["generalization"] = generalize_rules(decode(base["data"]), draft["definitions"],
                                                       rule_config=config, split_variables=splits)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        # Keep subsequent split edits on the same local rules, even if global rules change.
        draft["rule_config"] = config
        upper = {**draft, "model": suggestion.get("model"), "source": row["source"],
                 "opinion_token": fingerprint(encode(suggestion))}
        content = render_upper(base, upper, config)
        if apply:
            with store.connection(write=True) as db:
                if current_upper(db, project, opinion, user, True, use_default) != snapshot:
                    raise HTTPException(409, "建议已更新，请刷新后重试。")
                db.execute("UPDATE opinions SET body=? WHERE id=?", (encode(suggestion), opinion))
                audit(db, project, user["id"], "upper_layering.regeneralize", opinion)
        return {"draft": content, "upper": upper, "references": refs, "revision_id": base["id"],
                "applied": apply, "published": False}

    @api.get("/api/projects/{project}/layering/upper/{opinion}")
    def preview_upper(project: str, opinion: str, user=Depends(current)):
        _, base, draft, upper, refs = read_upper(project, opinion, user)
        return {"draft": draft, "upper": upper, "references": refs, "revision_id": base["id"]}

    @api.get("/api/projects/{project}/layering/upper/{opinion}/word")
    def export_upper(project: str, opinion: str, request: Request, chemdraw: bool = False,
                     image_fallback: bool = False, user=Depends(current)):
        head, base, draft, upper, refs = read_upper(
            project, opinion, user, tokens=request.query_params.getlist("opinion_token")
        )
        used_refs = []
        data, word_format = render_word(upper_draft_docx, head, base, draft, upper, refs, used_refs=used_refs,
                                        chemdraw=chemdraw, image_fallback=image_fallback,
                                        available=word_available, figure_factory=EditableFigures)
        response = word_attachment(data, f"markush-upper-{opinion[:12]}", word_format)
        with store.connection(write=True) as db:
            latest_head, latest_base, latest, latest_refs, _ = upper_source(db, project, opinion, user)
            word_access(db, project, user["id"], base["id"], used_refs, upper_opinion=opinion)
            current_refs = {ref["id"]: ref for ref in latest_refs}
            if (latest_base != base or latest["opinion_token"] != upper["opinion_token"]
                    or latest_head["name"] != head["name"]
                    or any(current_refs.get(ref["id"]) != ref for ref in used_refs)):
                raise HTTPException(409, "导出期间上位稿或共享依据已更新，请刷新后重试。")
            audit(db, project, user["id"], "upper_layering.export", opinion)
        return response

    def adoption_source(db, project, opinion, user, apply):
        head = action_access(db, project, user, "layer_apply" if apply else "layer_preview")
        row = scoped(db, "opinions", project, opinion)
        context = read_layering_context(db, project, head, row)
        base, records, before, suggestion, refs = context
        token = fingerprint(encode([project, user["id"], head["batch_id"], dict(row), dict(base),
                                    records, before, suggestion, refs]))
        return context, token

    def preview(project, opinion, user, *, apply=False):
        context, token = stable_read(store, lambda db: adoption_source(db, project, opinion, user, apply))
        draft = make_preview(*context)
        draft["preview_token"] = token
        return draft, context[1]

    @api.get("/api/projects/{project}/layering/{opinion}/preview")
    def preview_layering(project: str, opinion: str, user=Depends(current)):
        draft, _ = preview(project, opinion, user)
        return {key: value for key, value in draft.items() if key != "rules"}

    @api.post("/api/projects/{project}/layering/{opinion}/apply", status_code=201)
    def apply_layering(project: str, opinion: str, body: c.ApplyLayering, request: Request, user=Depends(current)):
        draft, records = preview(project, opinion, user, apply=True)
        if draft["gaps"]:
            raise HTTPException(409, " ".join(draft["gaps"]))
        rules = draft["rules"]
        with store.connection(write=True) as db:
            head = action_access(db, project, user, "layer_apply")
            row = scoped(db, "opinions", project, opinion)
            if row["status"] != "open" or head["head_id"] != rules["parent_id"]:
                raise HTTPException(409, "建议或草稿已更新。请回到当前草稿重新核对。")
            evidence_rows(db, project, rules["case_evidence_ids"], "case")
            evidence_rows(db, project, rules["support_evidence_ids"], "support")
            if any(ref.get("superseded") for ref in draft["references"]):
                raise HTTPException(409, "引用页已被替换，请重新核对后保存新版本。")
            # Require the displayed preview even for callers without workspace headers.
            _, current_token = adoption_source(db, project, opinion, user, True)
            if (request.headers.getlist("X-Markush-Preview") != [draft["preview_token"]]
                    or current_token != draft["preview_token"]):
                raise HTTPException(409, "分层建议或依据已变化，请重新预览并填写采纳理由。")
            suggestion = decode(row["body"])
            rules["reason"] = body.reason
            rules["layering_application"] = {"opinion_id": opinion, "text": suggestion["text"],
                                             "claim_id": suggestion["claim_id"], "site": suggestion.get("site"),
                                             "source": row["source"], "model": suggestion.get("model"),
                                             "layers": draft["layer_notes"]}
            saved = save_revision(db, project, user["id"], rules, records, [], outcome=draft["result"])
            db.execute("UPDATE opinions SET status='accepted',resolution=?,resolved_by=?,applied_revision=? WHERE id=?",
                       (body.reason, user["id"], saved["revision_id"], opinion))
            audit(db, project, user["id"], "opinion.accepted", opinion)
        return saved

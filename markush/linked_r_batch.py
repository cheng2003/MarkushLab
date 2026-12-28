"""Public linked R API, model budgets, proposals and batch orchestration."""
from markush.errors import InvalidInput
from markush.substituents.matching import linked_solver
import json
from collections import Counter, defaultdict
from contextlib import contextmanager
from functools import lru_cache
from time import monotonic
from typing import NamedTuple
from rdkit import Chem, rdBase
from markush.agents.model_policy import check_delivery, deepseek_key
from markush.infrastructure.ai_preview import checkpoint, set_stage
from markush.revisions.mutations import apply_linked_edit, combo_key
from markush.chem.term_semantics import CandidateSearchLimit, ChemicalExclusion, ReconstructionUncertain
from .chemistry import (
    atom_variable_count, core_site_labels, linked_r_layout, molecule, rebuild, ring_atom_systems,
    serialize_draft_mol, split_linked_r_values,
)
from markush.substituents.matching.linked_topology import (
    SplitConnection, LinkedRGraph, LinkedRForest, UnsupportedLinkedTopology,
    linked_r_components as _linked_r_components, orient_component as _orient_component, is_chain as _is_chain,
    linked_r_chain, linked_r_graph, split_connection, cut_bond_pair as _cut_bond_pair, hydrogen_cut_pairs,
    isotope_hydrogen as _isotope_hydrogen, split_fragments,
)
from markush.substituents.matching.linked_positions import (
    acyclic_functional_groups as _acyclic_functional_groups, segment_fragment_units,
    choose_cut_for_strategy as _choose_cut_for_strategy, prepare_unsplit_context as _prepare_unsplit_context,
    cut_terms as _cut_terms, verify_cut_assignment as _verify_cut_assignment,
    ring_hydrogen_cuts as _ring_hydrogen_cuts, group_pending_cuts as _group_pending_cuts, apply_review_cut,
    evaluate_position_strategies as _evaluate_position_strategies, position_choices, apply_position_split,
    remerge_linked_r_assignments,
)
from markush.substituents.matching.linked_solver import (
    chain_sites, skip_linker, chain_candidates, terminal_hydrogen_paths, pending_terminal_hydrogen_paths,
    number_terminal_atoms, execute_terminal_hydrogen_rule, matches_before_chain_extension,
    chain_value as _chain_value, chain_pattern, reference_matcher as _reference_matcher, cut_review,
    verified_cut,
)
from markush.substituents.matching.linked_review import (
    chain_review_summary, chain_cut_end, cut_environments, describe_cut_environments,
    summarize_applied_chain_cuts, chain_cut_families, pending_ring_exceptions, verify_reviewed_cut,
    fragment_with_port_signature, exceptional_cut_matches, preview_similar_chain_cuts,
)


CHAIN_AI_JOB = "linked_chain_ai"
CHAIN_AI_SETTING = "auto-linked-chain-ai"
MAX_AI_GROUPS = 80
MAX_AI_CHARACTERS = 24000
# Total model budget, including the queue and any correction round. Local
# verification of returned selections always runs to completion unless cancelled.
INTERACTIVE_MODEL_SECONDS = 120
BACKGROUND_MODEL_SECONDS = 300


def _advice_sdk():
    from markush.agents.providers import workbuddy_sdk
    return globals().get("workbuddy_sdk", workbuddy_sdk)


def _http_client():
    import httpx
    return globals().get("httpx", httpx)


def __getattr__(name):
    """Keep legacy transport attributes available without loading them for local cuts."""
    if name == "workbuddy_sdk":
        return _advice_sdk()
    if name == "httpx":
        return _http_client()
    raise AttributeError(name)


def chain_advice_enabled(root):
    """Expose the single-use opt-in only when the installation can honor it."""
    return (root / CHAIN_AI_SETTING).is_file() and _advice_sdk().available()


def chain_split_plan(group, records, edges, *, review_cut=None, terminal_rule=None, independent=False):
    """Apply only uniquely verified cuts, or one explicitly selected cut for a review group."""
    return linked_solver.chain_split_plan(group, records, edges, review_cut=review_cut,
                                          terminal_rule=terminal_rule, independent=independent, join=rebuild)


def _direct_deepseek_key():
    # A missing SDK dependency or an unsuccessful request must never redirect
    # the user's input to a different provider.
    return "" if _advice_sdk().api_keys() else deepseek_key()


def _ai_model_available():
    return _advice_sdk().available() or bool(_direct_deepseek_key())


def _call_ai_for_multi_unit_cuts(unique_multi, near_label, far_label, instruction):
    """Ask WorkBuddy or DeepSeek to select verified cut index (1..m) for each 3+ unit fragment."""
    lines = []
    for key, info in unique_multi.items():
        opts = "; ".join(
            f"{cut['index']}: {near_label}={cut['near']} | {far_label}={cut['far']}"
            for cut in info["cuts"]
        )
        lines.append(f"{key} (count={info['count']}, units={'-'.join(info['unit_kinds'])}): {opts}")

    user_pref = f"\nUser preference: {instruction.strip()}" if instruction.strip() else ""
    prompt = (
        f"You are a medicinal chemistry patent drafting expert. Two linked Markush variables {near_label} (closer to scaffold) "
        f"and {far_label} (outer substituent) are connected. For each 3+ unit substituent below, choose ONE cut index so that "
        f"all molecules in the series align consistently by structural position (e.g. grouping homologous rings/linkers into "
        f"{near_label} and distal caps/rings into {far_label}).{user_pref}\n\n"
        + "\n".join(lines)
        + '\n\nReturn JSON only: {"choices": {"F1": 1, ...}, "summary": "一句中文总结拆分逻辑"}'
    )

    checkpoint()
    workbuddy_sdk = _advice_sdk()
    if workbuddy_sdk.available():
        try:
            check_delivery()
            text, _ = workbuddy_sdk.complete(
                prompt, profile="standard", priority=workbuddy_sdk.PRIORITY_INTERACTIVE, retries=0,
                timeout=INTERACTIVE_MODEL_SECONDS, deadline=monotonic() + INTERACTIVE_MODEL_SECONDS,
            )
            parsed = workbuddy_sdk.parse_json(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("choices"), dict):
                return parsed["choices"], str(parsed.get("summary") or ""), "workbuddy"
        except workbuddy_sdk.WorkBuddySDKError:
            checkpoint()
        return {}, "WorkBuddy 未返回有效选择，已保留原片段，请人工核对。", "model_error"

    deepseek_key = _direct_deepseek_key()
    if deepseek_key:
        httpx = _http_client()
        set_stage("waiting_external")
        try:
            checkpoint()
            check_delivery()
            if _direct_deepseek_key() != deepseek_key:
                return {}, "模型授权已更新，请重新核对。", "model_error"
            checkpoint()
            resp = httpx.post(
                "https://api.deepseek.com/chat/completions",
                headers={"Authorization": f"Bearer {deepseek_key}", "Content-Type": "application/json"},
                json={
                    "model": "deepseek-chat",
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": "Return one concise JSON object only."},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.1,
                },
                timeout=45.0,
            )
            if resp.is_success:
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = workbuddy_sdk.parse_json(content)
                if isinstance(parsed, dict) and isinstance(parsed.get("choices"), dict):
                    return parsed["choices"], str(parsed.get("summary") or ""), "deepseek"
        except (httpx.HTTPError, ValueError, KeyError, IndexError, workbuddy_sdk.WorkBuddySDKError):
            pass
        finally:
            set_stage("verifying")

    if _ai_model_available():
        return {}, "模型未返回有效的选择，请核对保留的原片段。", "model_error"
    return None, "", "local_heuristic"


def _local_consensus_strategy(instruction, unique_multi):
    text = (instruction or "").strip()
    if any(word in text for word in ("末端", "最后", "外环", "端基", "terminal", "last")):
        return "before_last_unit", "已按你的要求优先切在末端基团/末端环前。"
    if any(word in text for word in ("第一段", "第1段", "连接基", "接头", "linker")):
        return "after_unit_1", "已按你的要求优先切在骨架侧第 1 个连接段后。"
    has_ring = any(any(c["after_ring"] for c in info["cuts"]) for info in unique_multi.values())
    if has_ring:
        return "after_first_ring", "已按化学结构一致性将「连接基+第 1 个环系」归入近端变量、环外基团归入远端变量。"
    return "after_unit_1", "已按化学结构一致性将第 1 个基团段归入近端变量、其余外侧基团归入远端变量。"


def ai_split_linked_r(group, records, instruction=""):
    """Deterministically assign 2-unit fragments and use AI (or chemical consensus fallback) for 3+ unit fragments."""
    set_stage("local")
    ctx = _prepare_unsplit_context(group, records)
    assignments = {}
    pending = dict(ctx["pending"])
    near_set, far_set = set(), set()
    two_unit_auto = 0
    multi_unit_count = 0
    model_count = local_count = 0

    # Group unsplit originals into 2-unit (deterministic) vs 3+ unit (needs boundary choice).
    multi_groups = {}  # original_smiles -> {"key": "F1", "cuts": ..., "unit_kinds": ..., "members": [(id, ordinary)]}
    for identifier, (ordinary, original) in ctx["originals"].items():
        seg = ctx["segments"][original]
        if seg.get("ambiguous_axis"):
            pending[identifier] = "存在等重但切口不同的分支，请选择实际切口。"
            continue
        if not seg["cuts"]:
            pending[identifier] = "该分子原片段只有 1 个不可再分单元。"
            continue
        if len(seg["cuts"]) == 1:
            cut = seg["cuts"][0]
            parts, err = _verify_cut_assignment(group, ctx, identifier, ordinary, cut["near"], cut["far"])
            if err is not None:
                pending[identifier] = err
                continue
            assignments[identifier] = parts
            near_set.add(cut["near"])
            far_set.add(cut["far"])
            two_unit_auto += 1
        else:
            entry = multi_groups.setdefault(original, {
                "key": f"F{len(multi_groups) + 1}",
                "cuts": seg["cuts"],
                "unit_kinds": seg["unit_kinds"],
                "members": [],
            })
            entry["members"].append((identifier, ordinary))

    ai_source = "deterministic_2unit"
    summary = f"全部 {two_unit_auto} 条 2 段片段已按位置直接对应。"
    if multi_groups:
        unique_multi = {
            info["key"]: {
                "original": original,
                "count": len(info["members"]),
                "cuts": info["cuts"],
                "unit_kinds": info["unit_kinds"],
            }
            for original, info in multi_groups.items()
        }
        # Bound interactive requests. A response may only select options it actually saw.
        submitted = dict(list(unique_multi.items())[:MAX_AI_GROUPS])
        choices, ai_summary, ai_source = _call_ai_for_multi_unit_cuts(
            submitted, ctx["near_label"], ctx["far_label"], instruction,
        )
        local = ai_source == "local_heuristic"
        if local:
            fallback_strategy, summary = _local_consensus_strategy(instruction, unique_multi)
        else:
            summary = ai_summary

        for original, info in multi_groups.items():
            checkpoint()
            key = info["key"]
            seg = ctx["segments"][original]
            if local:
                chosen_cut = _choose_cut_for_strategy(seg, fallback_strategy)
            else:
                index = (choices or {}).get(key) if key in submitted else None
                chosen_cut = next((c for c in info["cuts"] if type(index) is int and c["index"] == index), None)
            if chosen_cut is None:
                for identifier, _ in info["members"]:
                    pending[identifier] = ("超出本次模型处理上限，原片段已保留。" if key not in submitted
                                           else "未获得有效的切法编号，原片段已保留，请核对候选。")
                continue

            for identifier, ordinary in info["members"]:
                parts, err = _verify_cut_assignment(group, ctx, identifier, ordinary, chosen_cut["near"], chosen_cut["far"])
                if err is not None:
                    pending[identifier] = err
                    continue
                assignments[identifier] = parts
                near_set.add(chosen_cut["near"])
                far_set.add(chosen_cut["far"])
                multi_unit_count += 1
                if local:
                    local_count += 1
                else:
                    model_count += 1

    return {
        "assignments": assignments,
        "preserved": len(ctx["preserved"]),
        "pending": [{"id": identifier, "reason": reason} for identifier, reason in pending.items()],
        "ai_source": ai_source,
        "summary": summary,
        "stats": {
            "two_unit": two_unit_auto,
            "multi_unit": multi_unit_count,
            "model": model_count,
            "local": local_count,
            "unique_near": len(near_set),
            "unique_far": len(far_set),
        },
    }


def batch_split(group, records, retained_fragment=None):
    """List position & exact-fragment cuts in existing assignments, or verify one chosen exact cut."""
    core_mol = molecule(group["core"])
    connection = split_connection(core_mol)
    site_names = core_site_labels(core_mol)
    near_label = site_names.get(int(connection.near_site[1:]), connection.near_site)
    far_label = site_names.get(int(connection.far_site[1:]), connection.far_site)
    valid = {item["id"]: item["key"] for item in records if not item["problems"]}
    originals, pending, options, preserved = {}, {}, {}, []
    molecules, cuts = {}, {}
    hydrogen = f"[H][*:{connection.join}]"
    for identifier, parts in group["assignments"].items():
        if identifier not in valid:
            pending[identifier] = "该编号的输入仍待确认。"
            continue
        try:
            values, ordinary = split_linked_r_values(parts)
        except ValueError as exc:
            pending[identifier] = str(exc)
            continue
        if values:
            preserved.append(identifier)
            continue
        attached = []
        for index, text in enumerate(ordinary):
            if text not in molecules:
                molecules[text] = molecule(text)
            fragment = molecules[text]
            if fragment is not None and any(not atom.GetAtomicNum() and atom.GetAtomMapNum() == connection.anchor
                                            for atom in fragment.GetAtoms()):
                attached.append(index)
        if len(attached) != 1:
            pending[identifier] = f"找不到唯一的原 {near_label} 片段。"
            continue
        index, = attached
        original = ordinary[index]
        if original not in cuts:
            cuts[original] = split_fragments(molecules[original], connection)
        candidates = cuts[original]
        if not candidates:
            pending[identifier] = "原片段上没有能按该键型拆开的连接。"
            continue
        originals[identifier] = (ordinary[:index] + ordinary[index + 1:], candidates)
        outer_sites = {f"R{atom.GetAtomMapNum()}" for atom in molecules[original].GetAtoms()
                       if not atom.GetAtomicNum() and atom.GetAtomMapNum() != connection.anchor}
        for near, possible in candidates.items():
            if len(possible) != 1:
                continue
            far, = possible
            option = options.setdefault(near, {"retained_fragment": near, "original": original, "far_fragment": far,
                                               "matching": 0, "hydrogen": 0, "bridged": 0, "other_sites": set()})
            option["matching"] += 1
            option["hydrogen"] += int(far == hydrogen)
            option["bridged"] += int(bool(outer_sites))
            option["other_sites"].update(outer_sites)
            if option["far_fragment"] == hydrogen and far != hydrogen:
                option.update(original=original, far_fragment=far)

    if retained_fragment is None:
        ordered = sorted(options.values(), key=lambda item: (-item["matching"], len(item["retained_fragment"]), item["retained_fragment"]))
        total = len(group["assignments"])
        remaining = total - len(preserved)
        preview_group = group
        if remaining == 0 and total > 0:
            preview_group = {**group, "assignments": remerge_linked_r_assignments(group)}
        ctx = _prepare_unsplit_context(preview_group, records)
        position_strategies, unit_stats = _evaluate_position_strategies(preview_group, ctx)
        pending_review = dict(ctx["pending"])
        if remaining and (preserved or not position_strategies):
            pending_review.update({identifier: "该片段还未拆分。" for identifier in ctx["originals"]})
        return {
            "near_site": connection.near_site,
            "far_site": connection.far_site,
            "near_label": near_label,
            "far_label": far_label,
            "position_strategies": position_strategies,
            "unit_stats": unit_stats,
            "ai_available": _ai_model_available(),
            "exception_ai_available": _advice_sdk().available(),
            "options": [{**item, "other_sites": sorted(item["other_sites"])} for item in ordered],
            "preserved": len(preserved),
            "total": total,
            "remaining": remaining,
            "pending_groups": _group_pending_cuts(ctx, pending_review) if remaining else [],
        }

    if retained_fragment not in options:
        raise InvalidInput("当前草稿没有这个拆法，请重新查找。")
    assignments = {}
    for identifier, (ordinary, candidates) in originals.items():
        possible = candidates.get(retained_fragment, ())
        if len(possible) != 1:
            pending[identifier] = "找到多种可行拆分。" if possible else "没有找到所选的保留片段。"
            continue
        far, = possible
        parts = [*ordinary, f"{connection.near_site}={retained_fragment}", f"{connection.far_site}={far}"]
        if len(parts) > 100 or any(len(part) > 4000 for part in parts):
            pending[identifier] = "拆分后的片段或组合超出草稿支持长度。"
            continue
        try:
            rebuilt = rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                          atom_choices=group.get("atom_choices"), input_key=valid[identifier])
        except ValueError as exc:
            pending[identifier] = str(exc)
            continue
        if rebuilt != valid[identifier]:
            pending[identifier] = "拆分后未能拼回原分子。"
            continue
        assignments[identifier] = parts
    return {"assignments": assignments, "preserved": len(preserved),
            "pending": [{"id": identifier, "reason": reason} for identifier, reason in pending.items()]}


def classify_chain_cuts(group, records, edges, instruction="", *, progress=None, background=False, before_send=None):
    set_stage("local")
    workbuddy_sdk = _advice_sdk()
    use_model = workbuddy_sdk.available()
    if progress:
        progress("正在整理候选切法")
    plan = chain_split_plan(group, records, edges)
    pending = plan["pending_groups"]
    families_to_check = chain_cut_families(pending, edges)
    pending_codes = {row["ids"][0]: index for index, row in enumerate(pending, 1)}
    names = core_site_labels(molecule(group["core"]))
    submitted, lines, size, proposals = {}, [], 0, []
    for index, ((sites, environments), members) in enumerate(families_to_check, 1):
        code = f"P{index}"
        if not use_model:
            submitted[code] = members
            boundary, reason = describe_cut_environments(environments)
            proposals.append({"families": [code], "label": boundary, "reason": reason})
            continue
        line = json.dumps({
            "family": code, "sites": [names.get(int(site[1:]), site) for site in sites],
            "boundary": environments, "count": sum(len(member["ids"]) for member in members),
            "examples": [[member["original"], member["cut"]] for member in members[:2]],
            "members": [pending_codes[member["ids"][0]] for member in members],
        }, ensure_ascii=False, separators=(",", ":"))
        if size + len(line) + 1 > MAX_AI_CHARACTERS:
            continue
        submitted[code] = members
        lines.append(line)
        size += len(line) + 1
    if submitted and use_model:
        prompt = (
            "为马库什通式的串联变量按化学位置归类，变量由母核向外排列。"
            "family 是程序按有向切口两端环境归集的候选类，每个切法均已回拼。"
            "boundary 各对由内向外列出元素、环环境与杂化类型；内侧末项是到该切口保留的原子数。"
            "examples 展示原结构与按 sites 顺序切开的片段，members 是匿名代号。"
            "选择符合用户归属要求的类别。无要求时优先可解释、化学一致且覆盖较多的类别。"
            "同一代号可能出现在多个候选类中，它只应选择一种归属。"
            "按优先顺序输出类别，每类写短名称和一句切口依据（尽量在30字内），无需复述样本。切口含义相同的 family 可合并。"
            "不确定的类别可以省略。不要创造切法，只输出 JSON。"
            '\n格式 {"classes":[{"families":["P1"],"label":"环氮与磺酰基之间","reason":"环留在内侧变量"}]}'
            + "\n用户归属要求：" + (instruction.strip() or "无") + "\n" + "\n".join(lines)
        )
        try:
            if progress:
                progress("正在等待 WorkBuddy 返回归类建议")
            budget = BACKGROUND_MODEL_SECONDS if background else INTERACTIVE_MODEL_SECONDS
            check_delivery()
            output, _ = workbuddy_sdk.complete(
                prompt, profile="standard", timeout=budget, deadline=monotonic() + budget, retries=0,
                before_send=before_send,
                priority=workbuddy_sdk.PRIORITY_BACKGROUND if background else workbuddy_sdk.PRIORITY_INTERACTIVE,
                on_wait=(lambda ahead: progress(f"排队等待 AI 通道（前方 {ahead} 个任务）")) if progress else None,
            )
            parsed = workbuddy_sdk.parse_json(output)
        except workbuddy_sdk.WorkBuddySDKError as exc:
            raise InvalidInput(str(exc)) from exc
        if not isinstance(parsed, dict) or not isinstance(parsed.get("classes"), list):
            raise InvalidInput("WorkBuddy 未返回可核对的类别，请重试。")
        proposals = parsed["classes"]

    return verify_chain_families(group, records, edges, pending, submitted, proposals, progress=progress,
                                 source="workbuddy" if use_model else "local",
                                 skipped=len(families_to_check) - len(submitted))


def verify_chain_families(group, records, edges, pending, submitted, proposals, *, source, skipped=0, progress=None,
                          graph=None, verified_cuts=None):
    """Resolve only engine-enumerated families and verify every assignment on the original data."""
    selected = []
    for proposal in proposals[:len(submitted)]:
        if not isinstance(proposal, dict) or not isinstance(proposal.get("families"), list):
            continue
        label, reason = (proposal.get(field) for field in ("label", "reason"))
        if not all(isinstance(value, str) and value.strip() for value in (label, reason)):
            continue
        codes = dict.fromkeys(code for code in proposal["families"] if isinstance(code, str))
        families = [submitted[code] for code in codes if code in submitted]
        if families:
            selected.append((label.strip()[:70], reason.strip()[:240], families))

    total = len({identifier for _, _, families in selected for members in families
                 for member in members for identifier in member["ids"]})
    checked, last_reported = set(), 0
    interval = max(1, total // 20)
    stage = "正在逐条回拼检查"
    if progress and total:
        progress(stage, completed=0, total=total)
    classes, assignments, recommendations = [], {}, []
    for label, reason, families in selected:
        examples, identifiers = [], []
        for members in families:
            first = None
            for member in members:
                checkpoint()
                if any(identifier in assignments for identifier in member["ids"]):
                    continue
                subset = {identifier: group["assignments"][identifier] for identifier in member["ids"]}
                trial_group = {**group, "assignments": subset}
                # Only CutTools supplies this request-local memo. Reordering families
                # often repeats exactly the same subset and cut. Never cache a
                # rejection or use this in place of the complete draft review.
                key = (tuple(subset), tuple(member["cut"]))
                prior = verified_cuts.get(key) if verified_cuts is not None else None
                if prior is not None:
                    verified = {k:list(parts) for k, parts in prior.items()}
                elif graph is None:
                    verified = chain_split_plan(trial_group, records, edges, review_cut=member["cut"])["assignments"]
                else:
                    from markush.substituents.matching.linked_graph import graph_split_plan
                    verified = graph_split_plan(trial_group, records, graph, review_cut=member["cut"])["assignments"]
                checked.update(subset)
                if progress and (len(checked) - last_reported >= interval
                                 or len(checked) == total > last_reported):
                    last_reported = len(checked)
                    progress(stage, completed=last_reported, total=total)
                if verified.keys() != subset.keys():
                    continue
                if verified_cuts is not None and prior is None:
                    verified_cuts[key] = {k:tuple(parts) for k, parts in verified.items()}
                assignments.update(verified)
                identifiers.extend(verified)
                recommendations.append(member)
                if first is None:
                    first = member
            if first is not None:
                examples.append(first)
        if identifiers:
            classes.append({"label": label, "reason": reason,
                            "ids": identifiers, "examples": examples})
    return {"classes": classes, "assignments": assignments, "recommendations": recommendations,
            "source": source, "skipped_families": skipped,
            "remaining_groups": sum(not set(row["ids"]) <= assignments.keys() for row in pending)}


def suggest_chain_cuts(group, records, edges, instruction="", *, exceptions=False, feedback=None, graph=None,
                       max_rounds=2):
    set_stage("local")
    workbuddy_sdk = _advice_sdk()
    if not workbuddy_sdk.available():
        raise InvalidInput("当前工作台尚未配置 WorkBuddy，仍可在分组中选择切法。")
    max_rounds = max(1, min(int(max_rounds), 3))
    single_edge = len(edges) == 1
    if graph is not None:
        from markush.substituents.matching.linked_graph import graph_split_plan
        pending_groups = graph_split_plan(group, records, graph)["pending_groups"]
    elif exceptions and single_edge:
        group = {**group, "assignments": remerge_linked_r_assignments(group)}
        pending_groups = pending_ring_exceptions(group, records, edges)
    else:
        pending_groups = chain_split_plan(group, records, edges)["pending_groups"]
    ambiguous = []
    for pending in pending_groups:
        checkpoint()
        if graph is not None:
            if len(pending["cuts"]) > 1 and not pending.get("more_segments"):
                ambiguous.append({**pending, "kinds": ["graph_cut"] * len(pending["cuts"]),
                                  "offset": 0, "terminal_paths": []})
        elif exceptions:
            ring = pending.get("ring_hydrogen_cuts", ())
            direct = pending.get("optional_bond_cuts", ())
            terminal_paths = pending_terminal_hydrogen_paths(pending, edges)
            if ring or direct or terminal_paths:
                variants = [*ring, *direct]
                ambiguous.append({**pending, "cuts": variants, "kinds": (
                    ["ring_hydrogen"] * len(ring) + ["single_bond"] * len(direct)
                ), "offset": len(pending["cuts"]), "terminal_paths": terminal_paths})
        elif len(pending["cuts"]) > 1:
            ambiguous.append(pending)
    sites = core_site_labels(molecule(group["core"]))
    labels = {site: sites.get(int(site[1:]), site) for site in chain_sites(edges)}
    submitted, payload_lines, characters = {}, {}, 0
    header_lines = []
    if feedback is not None:
        diagnostics = json.dumps({"batch_diagnostics": feedback.summary()}, ensure_ascii=False, separators=(",", ":"))
        if len(diagnostics) < MAX_AI_CHARACTERS:
            header_lines.append(diagnostics)
            characters += len(diagnostics) + 1
    for index, entry in enumerate(ambiguous, 1):
        if len(submitted) >= MAX_AI_GROUPS:
            break
        code = f"F{index}"
        payload = {"group": code, "sites": [labels[site] for site in entry["sites"]], "candidates": entry["cuts"],
                   "count": len(entry["ids"]), "original": entry["original"], "reason": entry["reason"]}
        if feedback is not None:
            payload["diagnostics"] = feedback.diagnostics(entry["ids"])
        if exceptions:
            payload.update(candidate_kinds=entry["kinds"])
            if entry["terminal_paths"]:
                payload["terminal_paths"] = [
                    {"path": number, "prior_parts": prefix, "terminal": number_terminal_atoms(terminal),
                     "ring_atoms": atoms}
                    for number, (prefix, terminal, atoms) in enumerate(entry["terminal_paths"], 1)
                ]
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if characters + len(line) + 1 > MAX_AI_CHARACTERS:
            continue
        submitted[code] = entry
        payload_lines[code] = line
        characters += len(line) + 1

    # Expose the same local path lengths already used for cut environments.
    # Only enrich groups that fit *after* all original candidates are admitted:
    # optional hints must never reduce coverage or imply an approved position.
    path_hints = {}
    for code, entry in submitted.items():
        if "ring_hydrogen" not in entry.get("kinds", ()):
            continue
        checkpoint()
        bonds = []
        for kind, cut in zip(entry["kinds"], entry["cuts"], strict=True):
            end = (chain_cut_end(cut[0], edges[-1].join, edges[-1].anchor)
                   if kind == "ring_hydrogen" and len(cut) == 2 else None)
            bonds.append(end[3]-1 if end else None)
        if any(distance is not None for distance in bonds):
            path_hints[code] = bonds

    def build_prompt(target_codes, retry_errors=None, accepted_notes=None):
        allow_new_rules = any(submitted[code].get("terminal_paths") for code in target_codes)
        problem = ("有些候选表示在候选环上位点取 H，或把中间连接段设为单键。"
                   "候选类型按 candidate_kinds 的顺序给出。请结合失败原因和用户给出的变量定义，"
                   "只建议有依据的位置。并列位置缺乏判据时省略该组。" if exceptions else "")
        allowed_output = ("每组从 candidates 选择一个从 1 开始的编号，或者在 terminal_paths 中选择一条已有的"
                          "前序切分，并指定末位取 H 的环原子。path 对应前序切分编号，"
                          "atom 对应 terminal 中用冒号标注的重原子编号，须从 ring_atoms 中选择。"
                          "terminal 中的 [*:编号] 是连接端口。仅对包含 terminal_paths 的组返回此规则。"
                          "同一组只能出现在 choices 或 rules 中。" if allow_new_rules
                          else "只选已有选项，从 1 开始编号。")
        example = ('{"choices":{"F1":1},"rules":{"F2":{"path":1,"atom":2}},"summary":"中文说明"}'
                   if allow_new_rules else '{"choices":{"F1":1},"summary":"中文说明"}')
        task = "为同一批马库什通式的串联变量选择切法。变量从母核向外排列。"
        if graph is not None:
            task = "为马库什通式的相连变量选择切法，可能有支链、闭环或多个独立连接段。"
            problem = "graph_cut 仅定义当前待核对段，sites 是候选取值的顺序，不代表线性连接。保留其他已确定段。"
        if feedback is not None:
            problem += ("batch_diagnostics 为保存版本的整批回拼与成文覆盖统计，diagnostics 为该组校验结果。"
                        "missing_sites 表示缺位，not_emitted 表示正文遗漏，mapping_ambiguous 表示原子归属存在歧义。"
                        "如有 verified_examples，请保持已验证的变量含义，结合 affected_examples 的原分子与现有取值判断。"
                        "回拼成功不能单独证明位置正确，多个位置同样合理时省略。")
        extra_lines = list(header_lines)
        if path_hints:
            distances = {code:path_hints[code] for code in target_codes if code in path_hints}
            facts = json.dumps({"anchor_bonds": distances}, separators=(",", ":"))
            if distances and characters + len(facts) + 1 <= MAX_AI_CHARACTERS:
                extra_lines.append(facts)
                problem += ("anchor_bonds 已按每组 candidates 顺序列出本机实测值，直接按编号查表，无需重算。"
                            "它是当前片段内入口原子到取氢原子的最短键数（不计端口和氢，null 表示无此量测）。"
                            "距离相同不代表位置等价，仍需符合原要求。")
        if accepted_notes:
            extra_lines.append(json.dumps({"verified_previous_round": accepted_notes}, ensure_ascii=False, separators=(",", ":")))
        if retry_errors:
            extra_lines.append(json.dumps({"previous_round_rejected": retry_errors}, ensure_ascii=False, separators=(",", ":")))
            problem += "previous_round_rejected 为上一轮建议未通过程序校验的原因，请仅修正这些组；若仍无确切依据请省略该组。"
        extra_lines.extend(payload_lines[code] for code in target_codes)
        return (
            task +
            "请根据整批已提供的结构变化和候选诊断判断变量归属，优先处理 diagnostics 显示相同失败原因或缺位模式的相似组；"
            "verified_examples 若存在，作为已确认的变量语义约束，不要因待修分子的片段缺失而移动其他变量。"
            "结合母核到外侧的方向、拓扑位置、连接点和键型、元素与杂化环境、官能团及完整环系判断；"
            "对支链、闭环或多个独立连接段按 graph_cut 和 sites 所给局部连接关系判断，不将其误当作线性顺序。"
            "同类结构应在相同化学位置切开，优先遵循用户提供的归属要求。"
            "各组 candidates 已通过结构回拼。数组中每个选项按该组的 sites 顺序列出片段；只可选择已给候选，不能创造或改写片段。"
            + problem + allowed_output +
            "明确区分末端取 H、中间变量为单键、变量单元缺失和可变原子类型；只有候选明确表示且回拼符合原结构时才选择相应情形，不把空缺一律解释为 H。"
            "如果候选涉及官能团或环系，保持其完整性；不得为追求相似而切断环系、改变键型或丢失已正确识别的片段。"
            "若缺乏整批一致的化学依据、存在多个同等合理位置，或没有满足用户要求的候选，省略该组，交由人工确认。"
            "不要返回结构文本或创建新连接键。只输出 JSON，choices 的值必须是整数。summary 用一句中文概括共同依据。"
            + "\n格式 " + example
            + ("\n涉及变量：" + "、".join(labels.values()) if graph is not None else "\n变量顺序：" + "—".join(labels.values()))
            + "\n用户归属要求：" + (instruction.strip() or "无，按本批候选的共同结构位置判断")
            + "\n" + "\n".join(extra_lines)
        ), allow_new_rules

    assignments, recommendations = {}, []
    summary = ""
    rounds_used = 0
    retried_groups = 0
    pending_codes = list(submitted.keys())
    retry_errors = None
    accepted_notes = []

    deadline = monotonic() + INTERACTIVE_MODEL_SECONDS
    while pending_codes and rounds_used < max_rounds:
        checkpoint()
        rounds_used += 1
        prompt, allow_new_rules = build_prompt(pending_codes, retry_errors, accepted_notes if retry_errors else None)
        try:
            check_delivery()
            response, _ = workbuddy_sdk.complete(
                prompt, profile="standard", priority=workbuddy_sdk.PRIORITY_INTERACTIVE, retries=0,
                timeout=INTERACTIVE_MODEL_SECONDS, deadline=deadline,
            )
            parsed = workbuddy_sdk.parse_json(response)
        except workbuddy_sdk.WorkBuddySDKError as exc:
            if rounds_used == 1:
                raise InvalidInput(str(exc)) from exc
            break
        if not isinstance(parsed, dict):
            if rounds_used == 1:
                raise InvalidInput("WorkBuddy 未返回可核对的候选编号，请重新生成建议。")
            break
        selected = parsed.get("choices", {} if allow_new_rules and "rules" in parsed else None)
        rules = parsed.get("rules", {})
        if not isinstance(selected, dict) or not isinstance(rules, dict):
            if rounds_used == 1:
                raise InvalidInput("WorkBuddy 未返回可核对的候选或位点，请重新生成建议。")
            break
        if isinstance(parsed.get("summary"), str) and parsed["summary"].strip():
            summary = parsed["summary"].strip()[:300]

        next_retry_codes = []
        next_retry_errors = []
        for code in pending_codes:
            checkpoint()
            entry = submitted[code]
            option = selected.get(code)
            rule = rules.get(code)
            proposed = (code in selected) or (code in rules)
            if not proposed:
                # Model intentionally omitted ambiguous group -> hand directly to user without forcing a guess.
                continue
            if code in rules:
                if code in selected or not entry.get("terminal_paths"):
                    next_retry_codes.append(code)
                    next_retry_errors.append({"group": code, "error": "同一组不能同时出现在 choices 与 rules 中，或该组不支持 terminal_paths。"})
                    continue
                cut = execute_terminal_hydrogen_rule(entry["terminal_paths"], edges[-1], rule)
                if cut is None:
                    next_retry_codes.append(code)
                    next_retry_errors.append({"group": code, "attempted": rule, "error": "指定的 path 或 ring_atoms 无法生成合法化学结构。"})
                    continue
            elif type(option) is int and 1 <= option <= len(entry["cuts"]):
                cut = entry["cuts"][option - 1]
            else:
                next_retry_codes.append(code)
                next_retry_errors.append({"group": code, "attempted": option, "error": f"选项编号无效，必须是 1 到 {len(entry['cuts'])} 的整数。"})
                continue
            if graph is not None:
                subset = {key: group["assignments"][key] for key in entry["ids"]}
                verified = graph_split_plan({**group, "assignments": subset}, records, graph, review_cut=cut)["assignments"]
            else:
                verified = verify_reviewed_cut(group, records, edges, entry["ids"], cut, terminal_rule=rule)
            if len(verified) != len(entry["ids"]):
                next_retry_codes.append(code)
                next_retry_errors.append({
                    "group": code,
                    "attempted": rule if rule is not None else option,
                    "error": f"仅 {len(verified)}/{len(entry['ids'])} 条通过整分子回拼校验，请改选其他候选或省略该组。",
                })
                continue
            assignments.update(verified)
            recommendation = {"ids": entry["ids"], "sites": entry["sites"], "cut": cut, "option": option}
            if rule is not None:
                recommendation.update(original=entry["original"], kind="terminal_ring_hydrogen",
                                      reason="保留前序切分，末位在图示的环上连接位置取 H。")
            elif exceptions:
                recommendation.update(
                    original=entry["original"], kind=entry["kinds"][option - 1],
                    option=option + entry["offset"], reason=entry["reason"],
                )
            recommendations.append(recommendation)
            accepted_notes.append({"group": code, "cut": list(cut)})

        if not next_retry_codes or rounds_used >= max_rounds or monotonic() >= deadline:
            break
        retried_groups += len(next_retry_codes)
        pending_codes = next_retry_codes
        retry_errors = next_retry_errors

    return {"assignments": assignments, "recommendations": recommendations, "summary": summary,
            "rounds": rounds_used, "retried_groups": retried_groups,
            "skipped_groups": len(ambiguous) - len(submitted),
            "remaining_groups": len(pending_groups) - len(recommendations)}


def update_linked_chain(group, records, before, edges, claims):
    """Carry established cuts and explicitly allowed combinations to the edited chain."""
    old_core = before["core"]
    old_edges = linked_r_chain(molecule(old_core))
    shared = edges[:len(old_edges)]
    old_signature = [(edge.near_site, edge.far_site, edge.bond_type) for edge in old_edges]
    shared_signature = [(edge.near_site, edge.far_site, edge.bond_type) for edge in shared]
    port_map = {}
    if old_signature == shared_signature:
        port_map = {old.join: new.join for old, new in zip(old_edges, shared, strict=True) if old.join != new.join}

    result = apply_linked_edit(before, group, claims, records, port_map,
                               lambda draft, rows: chain_split_plan(draft, rows, edges))
    return any(len(pending["cuts"]) > 1 for pending in result["pending_groups"])


def auto_split_linked_r(group, records):
    """Share the first-drawing cut policy. Position strategies require a selection."""
    edges = linked_r_chain(molecule(group["core"]))
    if len(edges) != 1:
        return dict(group["assignments"])
    connection, = edges
    far_num = int(connection.far_site[1:])
    working = {}
    for identifier, parts in group["assignments"].items():
        cleaned = []
        for part in parts:
            if not part.startswith("X") and not part.startswith("R"):
                mol = molecule(part)
                ports = [a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomicNum() == 0] if mol else []
                if ports == [far_num]:
                    continue
            cleaned.append(part)
        working[identifier] = cleaned

    working_group = {**group, "assignments": working}
    # Retain each unsplit fragment so that both trial positions and manual
    # cuts remain available on the saved revision.
    plan = chain_split_plan(working_group, records, edges)
    working.update(plan["assignments"])
    return working

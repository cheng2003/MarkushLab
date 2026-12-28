"""Pure Stage 1 scaffold editing. Nothing here commits a revision or calls a model."""
from markush.errors import InvalidInput
from copy import deepcopy
from itertools import product

from markush.chemistry import (LINKED_R_VALUE, atom_variable_count,
                        chain_length_sites, draft_attachment_atoms, is_atom_variable,
                        linked_r_layout, molecule, rebuild, serialize_draft_mol,
                        validate_draft_structure)
from .core_diff import bridge_move
from markush.substituents.notation import fragment_sites
from markush.linked_r_batch import (apply_position_split, auto_split_linked_r, chain_split_plan, linked_r_chain,
                             linked_r_graph, position_choices, update_linked_chain)
from markush.substituents.matching.linked_graph import update_linked_graph
from markush.substituents.review.partial_evidence import attach_partial_evidence, read_partial_evidence
from markush.substituents.matching.site_mapping import LinkedMapping, remap_terms, site_map, terminal_expansion
from markush.revisions.changes import edit_alignment, normalize_evidence, summarize_change
from markush.revisions.lineage import Lineage, remember_cut, source_for
from markush.revisions.constraint_transfer import Migration
from markush.revisions.mutations import combo_key, inherited_limit_owners, migrate_limits
from markush.substituents.matching.candidates import concrete_core, possible_absences, solve_rows, split_concrete


def _rebuild(group, terms, key=None):
    return rebuild(group["core"], terms, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"),
                   input_key=key)


def _valid(group, terms, key):
    if terms is None:
        return False
    try:
        return _rebuild(group, terms, key) == key
    except (ValueError, RuntimeError):
        return False


def _retained(terms, deleted, drop_x):
    # Linked fragment port IDs are local: check the owner, not internal join numbers.
    for term in terms:
        if is_atom_variable(term):
            if not drop_x:
                yield term
        elif linked := LINKED_R_VALUE.fullmatch(term):
            if int(linked[1][1:]) not in deleted:
                yield term
        elif not deleted.intersection(fragment_sites(term)):
            yield term


def _extend(group, parts, added, key):
    """Keep an existing cut only when the complete new assignment reconstructs the input."""
    if not added:
        return parts if _valid(group, parts, key) else None
    core = concrete_core(group, [t for t in parts if is_atom_variable(t)])
    optional = set(possible_absences(core, group.get("atom_choices")))
    options = []
    for i in sorted(added):
        options.append([f"[*:{i}]", f"[H][*:{i}]"] if i in optional else [f"[H][*:{i}]"])
    if len(optional & added) > 5:
        return None
    valid = [[*parts, *extra] for extra in product(*options) if _valid(group, [*parts, *extra], key)]
    return valid[0] if len(valid) == 1 else None


def _split_remaining(group, subset, solved, errors):
    if not subset:
        return
    try:
        if atom_variable_count(group):
            # Retained assignments were already checked against the whole drawing.
            # A partial old vacancy mask must not select the first new X solution.
            matches, waiting = solve_rows(group, subset)
            solved.update(matches)
            for key, item in waiting.items():
                errors[key] = {k:v for k,v in item.items() if k not in ("options", "unsplit")}
                if item["options"]:
                    errors[key]["candidate_groups"] = item["options"]
                if item.get("code") == "search_limited":
                    errors[key]["candidates_truncated"] = True
            return
        assignments, pending = split_concrete(group, subset, group["core"], [], [])
    except (ValueError, RuntimeError, KeyError) as exc:
        for row in subset:
            errors[row["id"]] = {"reason": str(exc) or "当前母核无法完成分解。"}
        return
    keys = {row["id"]: row["key"] for row in subset}
    for item in pending:
        if item.get("id") in keys:
            errors[item["id"]] = item
    for identifier, candidate in assignments:
        if identifier in keys and _valid(group, candidate, keys[identifier]):
            solved[identifier] = candidate
        else:
            errors[identifier] = {"reason": "拆分后不能按当前通式回拼到原分子。"}


def _remap(group, before, records, removed, added, drop_x, move, mapping, rejected, current):
    solved, errors, remaining = {}, {}, []
    source = before["assignments"]
    # A failed intermediate edit can retain the previous cut as review evidence only.
    evidence = read_partial_evidence(before)
    # A filtered ancestor is only a proposal source. It must never replace
    # the user's most recent edits or become the provenance of a skipped row.
    protected = rejected.intersection(source) if current is not None else set()
    same_drawing = current is not None and current["core"] == group["core"]
    for row in records:
        identifier = row["id"]
        if row["problems"] or identifier not in source:
            continue
        if identifier in protected:
            parts = current["assignments"][identifier]
            if not read_partial_evidence(current, identifier) and _valid(group, parts, row["key"]):
                solved[identifier] = parts
            else:
                errors[identifier] = {"reason": "该编号未复用历史归属，请核对当前取值。"}
            continue
        old = [] if identifier in rejected and identifier in evidence else source[identifier]
        if not old and identifier in evidence and identifier not in rejected:
            old = evidence[identifier].get("original_terms", [])
        retained = list(_retained(old, removed, drop_x))
        try:
            if mapping and _valid(before, old, row["key"]):
                candidate = remap_terms(old, mapping)
                if candidate is not None and _valid(group, candidate, row["key"]):
                    solved[identifier] = candidate
                    continue
            if move:
                candidate = move.transfer(old)
                if _valid(group, candidate, row["key"]):
                    solved[identifier] = candidate
                    continue
            else:
                candidate = _extend(group, retained, added, row["key"])
                if candidate is not None:
                    solved[identifier] = candidate
                    continue
        except (RuntimeError, ValueError, KeyError):
            # An unsuitable prior cut only invalidates this attempt; try local decomposition.
            pass
        remaining.append(row)
    _split_remaining(group, remaining, solved, errors)

    # A change only to the fixed scaffold can still generate *different* products.
    # Keep those as tentative rows for the extra-structure comparison, never as claim evidence.
    tentative = {}
    if not (removed or added or drop_x or move):
        for row in records:
            key = row["id"]
            if key not in source or key in solved or key in evidence or row["problems"]:
                continue
            parts = source[key]
            if not _valid(before, parts, row["key"]):
                continue
            try:
                if _rebuild(group, parts, row["key"]) != row["key"]:
                    tentative[key] = parts
            except (ValueError, RuntimeError):
                pass
    group["assignments"] = {key: solved.get(key, tentative.get(key, [])) for key in source}
    if same_drawing:
        for key in protected:
            group["assignments"][key] = list(current["assignments"][key])
    pending = [{**errors.get(key, {"reason": "未能按当前母核确定取值。"}), "id": key,
                "core": group["core"], "group": group["name"]} for key in source if key not in solved]
    evidence_source = before
    if protected:
        latest = {key: current["assignments"][key] for key in protected}
        evidence_source = {**before, "assignments": {**source, **latest}}
    enriched, = attach_partial_evidence([evidence_source], [group], pending, records)
    for identifier in solved:
        enriched["partial_evidence"].pop(identifier, None)
    for identifier, item in enriched["partial_evidence"].items():
        if identifier in protected:
            saved = read_partial_evidence(current, identifier)
            if same_drawing and saved:
                enriched["partial_evidence"][identifier] = deepcopy(saved)
            continue
        if not item["original_terms"] and identifier in evidence:
            item["original_terms"] = evidence[identifier]["original_terms"]
    group.update(enriched)
    return pending


def _extend_verified_cuts(before, group, records, expansion):
    """Require an independently enumerated, complete cut with the old ownership."""
    old = before["assignments"]
    rows = [r for r in records if r["id"] in old and not r["problems"]]
    if not rows or len(rows)!=len(old) or before.get("partial_evidence"):
        return None
    solved, pending = solve_rows(group, rows)
    result = {}
    for row in rows:
        key, target = row["id"], row["key"]
        if not _valid(before, old[key], target):
            return None
        expected = expansion.extend(old[key])
        if not _valid(group, expected, target):
            return None
        item = pending.get(key)
        if item and (item["code"]!="ambiguous_assignment" or item.get("alignments")):
            return None
        choices = item["options"] if item else [solved[key]]
        matches = [parts for parts in choices if combo_key(parts)==combo_key(expected)]
        if len(matches)!=1:
            return None
        result[key] = matches[0]
    return result


def _migrate(group, before, claims, records, migration, move=None, rejected=frozenset(), *, current=None,
             positions=None, strategy=None):
    new = molecule(group["core"])
    old = molecule(before["core"])
    original_claims = deepcopy(claims)
    mapping = site_map(before, group, allow_linked=True)
    drop_x = atom_variable_count(before) and not any(a.GetAtomMapNum() and a.GetAtomicNum() for a in new.GetAtoms())
    if drop_x:
        group.update(x_sites=None, x1=False, atom_choices=None)
    removed = set(draft_attachment_atoms(old)) - set(draft_attachment_atoms(new))
    added = set(draft_attachment_atoms(new)) - set(draft_attachment_atoms(old))
    old_chains, chains = chain_length_sites(old), chain_length_sites(new)
    invalid = removed | {i for i in chains if chains[i] != old_chains.get(i)}
    layout = linked_r_layout(new)
    standalone = all(port["atom_index"] is not None for ports in layout.values() for port in ports)
    pending = []
    ambiguous = False
    transferred = {}
    if current is None and isinstance(mapping, LinkedMapping) and before["core"] != group["core"]:
        # A renumbering can consume an old internal join (e.g. changing R8 to
        # R1). Verify each original cut at its new ends before any re-split.
        for row in records:
            key = row["id"]
            parts = before["assignments"].get(key)
            if (row["problems"] or not parts or key in before.get("partial_evidence", {})
                    or not _valid(before, parts, row["key"])):
                continue
            translated = remap_terms(parts, mapping)
            if _valid(group, translated, row["key"]):
                transferred[key] = translated
        if transferred.keys() == before["assignments"].keys():
            group.update(assignments=transferred, partial_evidence={})
            migrate_limits(before, group, original_claims, claims, records, site_mapping=mapping)
            migration.finish_group(before, group, original_claims, claims, mapping)
            return pending, False
    if (not standalone and len(added)==1 and not removed and not mapping and current is None
            and not (move or rejected or strategy or before.get("sub_definitions"))
            and not inherited_limit_owners(before, group, original_claims, claims)
            and (expansion := terminal_expansion(before, group))):
        try:
            extended = _extend_verified_cuts(before, group, records, expansion)
        except (KeyError, ValueError, RuntimeError):
            extended = None
        if extended:
            group.update(assignments=extended, partial_evidence={})
            migration.risks.append(f"{group['name']} 将原固定末端改为 R{expansion.site}，"
                                   f"已核对并保留 {len(extended)} 条原切口。请确认新位置的取值和组合范围。")
            migration.finish_group(before, group, original_claims, claims, mapping)
            return pending, False
    if standalone or (chains and set(layout) <= {f"R{i}" for i in chains}):
        pending = _remap(group, before, records, invalid, added, drop_x, move, mapping, rejected, current)
        migrate_limits(before, group, original_claims, claims, records, site_mapping=mapping)
    else:
        group["partial_evidence"] = {}
        excluded = rejected.intersection(read_partial_evidence(before))
        group["assignments"] = {key: [] if key in excluded else list(_retained(parts, invalid, drop_x))
                                for key, parts in before["assignments"].items()}
        # A pending sibling has no bearing on the rows already proved. Supply
        # them to the planner at their new ends and keep them intact on retry.
        group["assignments"].update(transferred)
        if isinstance(mapping, LinkedMapping) and before["core"] != group["core"]:
            # The subsequent split planner only knows observed cuts. Translate
            # the entire written list while its original rows are still intact.
            migrate_limits(before, group, original_claims, claims, records, site_mapping=mapping)
        edges = linked_r_chain(new)
        if len(edges) > 1:
            ambiguous = update_linked_chain(group, records, before, edges, claims)
        elif edges:
            group["assignments"] = auto_split_linked_r(group, records)
            if positions is not None:
                positions.extend(position_choices(group, records))
                if strategy and any(option["id"]==strategy for option in positions):
                    selected = apply_position_split(group, records, strategy)
                    group["assignments"].update(selected["assignments"])
            migrate_limits(before, group, claims, claims, records,
                           planner=lambda draft, rows: chain_split_plan(draft, rows, edges))
        elif graph := linked_r_graph(new):
            update_linked_graph(group, records, before, graph, claims)
        else:
            migrate_limits(before, group, claims, claims, records)
        if transferred and not strategy:
            group["assignments"].update(transferred)
    migration.finish_group(before, group, original_claims, claims, mapping)
    return pending, bool(added and ambiguous)


def _compute(rules, records, group_index, core, prior, move=None, origin=None, distance=0, rejected=frozenset(),
             *, strategy=None):
    from markush.work import calculate

    draft = deepcopy(rules)
    before = rules["groups"][group_index]
    group = draft["groups"][group_index]
    group["core"] = core
    migration = Migration(distance=distance if origin else 0)
    positions = []
    pending, auto_chain = _migrate(group, origin or before, draft["claims"], records, migration, move, rejected,
                                  current=before if origin else None, positions=positions, strategy=strategy)
    if strategy and not any(option["id"] == strategy for option in positions):
        raise InvalidInput("当前画法没有这项切分方案，请重新核对。")
    remember_cut(draft, group, before, set(prior["verified_ids"]))
    normalize_evidence(draft)
    outcome = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(rules, draft, prior))
    summary = summarize_change(rules, draft, prior, outcome, len(records), pending=pending, force=bool(move),
                               migration=migration, records=records)
    summary.update(group=group["name"], core=core, x_sites=atom_variable_count(group))
    if positions:
        summary.update(position_choices=positions, selected_position=strategy, requires_confirmation=True)
    if move:
        summary["port"] = move.port
        summary["removed"] = sorted(move.removed)
    return dict(summary=summary, rules=draft, outcome=outcome, auto_chain=auto_chain)


def _origin(current, history, records, verified, rejected):
    """Require evidence linking every eligible prior cut to the current row."""
    if not history:
        return None
    parent = next((g for g in history["groups"] if g["name"] == current["name"]), None)
    if (not parent or parent["assignments"].keys() != current["assignments"].keys()
            or parent["core"] == current["core"]
            or any(parent.get(k) != current.get(k) for k in ("x_sites", "x1", "atom_choices", "combinations",
                                                            "sub_definitions"))
            or any(linked_r_layout(molecule(g["core"])) for g in (parent, current))):
        return None
    old = set(draft_attachment_atoms(molecule(parent["core"])))
    new = set(draft_attachment_atoms(molecule(current["core"])))
    if not (old < new or new < old):
        return None
    evidence = read_partial_evidence(current)
    keys = {row["id"]: row["key"] for row in records if not row["problems"]}
    for key, parts in parent["assignments"].items():
        if key in rejected:
            continue
        if key not in keys or not _valid(parent, parts, keys[key]):
            return None
        seen = current["assignments"][key]
        if key in verified:
            if combo_key(list(_retained(seen, new - old, False))) != combo_key(parts):
                return None
        elif key in evidence:
            if combo_key(evidence[key]["original_terms"]) != combo_key(parts):
                return None
        else:
            # Legacy drafts kept bridges but removed the single-ended parts. Reject unrelated edits.
            if not seen or not set(seen) <= set(parts):
                return None
            if any(not (set(fragment_sites(term)) & (old - new)) for term in set(parts) - set(seen)):
                return None
    if rejected:
        # Keep the complete row set, but never offer rejected terms to the bridge planner.
        parent = {**parent, "assignments":{k: ([] if k in rejected else v)
                                           for k,v in parent["assignments"].items()},
                  "partial_evidence":{}}
    return parent


def _history_move(rules, before, history, records, verified):
    rejected = history.rejected if isinstance(history, Lineage) else frozenset()
    if history and before["assignments"].keys() - verified - rejected:
        source, distance = source_for(history, rules, before)
        origin = _origin(before, source, records, verified, rejected)
        if origin:
            try:
                return origin, bridge_move(origin, before), distance, rejected
            except (ValueError, RuntimeError):
                pass
    return None, None, 0, rejected


def prepare_form_changes(previous, draft, records, history, prior):
    """Run the ordinary scaffold migration for inherited assignments in a raw form.

    A user may also supply a full manual replacement. Never overwrite those
    values with a guess, but still subject them to the same whole-batch checks.
    """
    originals = {g["name"]: g for g in previous["groups"]}
    # Preserve trusted evidence when only the SMILES traversal changed. Keep
    # stereochemistry, atom maps and custom variable labels in the comparison.
    for group in draft["groups"]:
        old = originals.get(group["name"])
        if old and group["core"] != old["core"]:
            original, current = molecule(old["core"]), molecule(group["core"])
            if original and current and serialize_draft_mol(original) == serialize_draft_mol(current):
                group["core"] = old["core"]
    # Migration itself may change dependent claims. Base all groups on the
    # form as submitted so the first migrated group cannot suppress the next.
    inherited_claims = draft["claims"] == previous["claims"]
    migration = Migration()
    verified = set(prior["verified_ids"])
    draft["groups"] = attach_partial_evidence(previous["groups"], draft["groups"], [], records)
    pending = []
    for group in draft["groups"]:
        old = originals.get(group["name"])
        if not old:
            continue
        if group["core"] != old["core"] and group["assignments"] == old["assignments"] and all(
                group.get(k) == old.get(k) for k in ("x1", "x_sites", "atom_choices", "combinations")
        ) and inherited_claims:
            if molecule(old["core"]) and molecule(group["core"]):
                group["core"] = validate_draft_structure(
                    old["core"], group["core"], core=True, x_sites=atom_variable_count(old),
                    atom_choices=old.get("atom_choices"), allow_drop_x=True)
                origin, move, distance, rejected = _history_move(previous, old, history, records, verified)
                if not move or move.core != group["core"]:
                    origin = move = None
                else:
                    migration.distance = max(distance, migration.distance)
                unresolved, _ = _migrate(group, origin or old, draft["claims"], records, migration, move, rejected,
                                         current=old if origin else None)
                remember_cut(draft, group, old, verified)
                pending.extend(unresolved)
                continue
        if old["assignments"] != group["assignments"] or old["core"] != group["core"]:
            mapping = site_map(old,group,allow_linked=True) if old["core"] != group["core"] else None
            inherited = inherited_limit_owners(old, group, previous["claims"], draft["claims"])
            migrate_limits(old, group, previous["claims"], draft["claims"], records, site_mapping=mapping)
            if old["core"] != group["core"]:
                migration.finish_group(old, group, previous["claims"], draft["claims"], mapping,
                                       prune=False, owners=inherited)
    return pending, migration


def _offer_unassigned(plans, previous, records, index, prior, history):
    """Try only unowned inputs against the actual drawing, never against an alternate port."""
    from markush.substituents.drawing.catalog import exclusion_signatures
    from markush.work import calculate

    owned = {key for g in previous["groups"] for key in g["assignments"]}
    rows = [r for r in records if not r["problems"] and r["id"] not in owned]
    if not rows:
        return
    strict = plans["strict"]
    summary = strict["summary"]
    source = strict["rules"]["groups"][index]
    scan = dict(total=len(rows), eligible_ids=[], pending=[])
    summary["unassigned_scan"] = scan
    try:
        exceptions = history.exceptions if isinstance(history, Lineage) else {}
        signatures = exclusion_signatures(previous["groups"][index], source) if exceptions else set()
        skipped = [r["id"] for r in rows if signatures.intersection(exceptions.get(r["id"], ()))]
        found, waiting = solve_rows(source, [r for r in rows if r["id"] not in skipped])
        for key in skipped:
            waiting[key] = {"reason":"此前已排除这条例外，可在整批拆分中重新选择。"}
    except (ValueError, RuntimeError) as exc:
        scan["note"] = f"未归组分子试算未完成。{exc}"
        return
    if source.get("combinations") is not None:
        allowed = {combo_key(parts) for parts in source["combinations"]}
        for key, terms in list(found.items()):
            if combo_key(terms) not in allowed:
                del found[key]
                waiting[key] = {"reason":"可以回拼，但不在本式已限定的组合中。"}
    scan["pending"] = [dict(id=k, reason=v["reason"]) for k,v in waiting.items()]
    if not found:
        return
    draft = deepcopy(strict["rules"])
    group = draft["groups"][index]
    group["assignments"].update(found)
    try:
        outcome = calculate(records, draft, [], lambda _: None, alignment=edit_alignment(previous, draft, prior))
    except (ValueError, RuntimeError) as exc:
        scan["note"] = f"补入后未能核完草稿。{exc}"
        return
    if not (set(found) | set(strict["outcome"]["verified_ids"])) <= set(outcome["verified_ids"]):
        scan["note"] = "补入后未能保留全部回拼结果，请逐条核对。"
        return
    scan["eligible_ids"] = list(found)
    summary["requires_confirmation"] = True
    checks = summarize_change(previous, draft, prior, outcome, len(records), force=True, records=records)
    for field in ("group","core","x_sites","retry","history","history_distance","migrations","blocked_reasons"):
        if field in summary:
            checks[field] = deepcopy(summary[field])
    checks["risks"] = list(dict.fromkeys([*checks["risks"], *summary["risks"]]))
    checks.update(include_ids=list(found), reasons=summary["reasons"])
    plans["include_unassigned"] = dict(summary=checks, rules=draft, outcome=outcome, auto_chain=strict["auto_chain"])


def plan_edit(rules, records, body, history=None, *, prior=None):
    """Calculate strict and optional alternate revisions from the same immutable source."""
    from markush.work import calculate

    index = next((i for i, g in enumerate(rules["groups"]) if g["name"] == body.group), None)
    if index is None:
        raise InvalidInput("当前基础草稿未引用该结构。")
    before = rules["groups"][index]
    if body.retry_saved:
        if body.format != "smiles" or body.replacement != before["core"] or linked_r_layout(molecule(before["core"])):
            raise InvalidInput("只能重算已保存的普通通式。相连变量请使用批量切分。")
        core = before["core"]
    else:
        core = validate_draft_structure(before["core"], body.replacement, core=True,
                                        x_sites=atom_variable_count(before), atom_choices=before.get("atom_choices"),
                                        replacement_format=body.format, allow_drop_x=True)
    if prior is None:
        prior = calculate(records, rules, [], lambda _: None)
    verified = set(prior["verified_ids"])
    historical, move, distance, rejected = _history_move(rules, before, history, records, verified)
    # A user-drawn restoration of the old boundary must match exactly, labels included.
    exact_restoration = move if move and move.core == core else None
    origin = historical if body.retry_saved or exact_restoration else None
    strict = _compute(rules, records, index, core, prior, exact_restoration, origin, distance, rejected,
                      strategy=body.position_strategy)
    plans = {"strict": strict}
    if body.retry_saved or origin:
        strict["summary"].update(retry=body.retry_saved, history=bool(origin), requires_confirmation=True)
    if strict["summary"]["lost"] or body.retry_saved:
        try:
            if not body.retry_saved:
                move = bridge_move(before, strict["rules"]["groups"][index])
            if move:
                alternative = _compute(rules, records, index, move.core, prior, move, origin, distance, rejected)
                if set(strict["outcome"]["verified_ids"]) < set(alternative["outcome"]["verified_ids"]):
                    plans["alternative"] = alternative
        except (ValueError, RuntimeError):
            # An optional cut is never a prerequisite to assessing the actual drawing.
            pass
    _offer_unassigned(plans, rules, records, index, prior, history)
    if body.retry_saved:
        if not (strict["summary"]["gained"] or "alternative" in plans or "unassigned_scan" in strict["summary"]):
            raise InvalidInput("重算后没有新增可确认的分子，当前稿保持不变。请核对母核连接位置。")
        if not strict["summary"]["gained"]:
            strict["summary"]["unchanged"] = True
    return plans

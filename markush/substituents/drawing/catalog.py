"""User-drawn batch proposals. A selection names server-verified candidates, never raw fragments."""
from collections import defaultdict
from math import prod

from markush.chemistry import atom_variable_count, is_atom_variable, molecule, rebuild, split_linked_r_values
from markush.contracts import AssignmentDecision, Revision
from markush.substituents.matching.cut_preferences import check_preference, site_names
from markush.linked_r_batch import chain_pattern, chain_sites, linked_r_chain
from markush.substituents.matching.site_mapping import TerminalExpansion, pair_groups, remap_terms, site_map, terminal_expansion
from markush.substituents.matching.candidates import (
    MAX_X_COMBINATIONS, drawing_positions, grouped_choices, multi_anchor_ports, solve_rows as solve_rows,
)
from markush.revisions.changes import Stage1Conflict, edit_alignment, normalize_evidence, summarize_change
from markush.revisions.decisions import check_plan_constraints
from markush.revisions.mutations import combo_key
from markush.infrastructure.serialization import decode, digest as digest, encode
from .legacy_origins import mark_review_origins
from .ownership import (
    adjacent_redraw_changes, changed_selections, compare_candidates, eligible as _eligible, excluded_drawings, fold_assignments, for_drawing as _for_drawing,
    history_protection as history_protection, matching_assignments as matching_assignments,
    merge_assignments as _merge, same_formula as same_formula,
)
from .identity import canonical_formula as _formula, drawing_key, value_digest as _hash

DRAW_VERSION = 9  # Expanded linked-cut catalog. Never reuse a pre-expansion drawing job.


def _owners(groups):
    result = defaultdict(list)
    for group in groups:
        for key in group["assignments"]:
            result[key].append(group)
    return result


def assignment_owner(groups, identifier):
    groups = [g for g in groups if identifier in g["assignments"]]
    if not groups:
        return None
    if len(groups) != 1:
        return {"conflict":True}
    group, = groups
    return dict(name=group["name"], formula=_formula(group), parts=group["assignments"][identifier])


def history_for(db, revision):
    if not revision or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage1_drawing_history'").fetchone():
        return {}
    row = db.execute("SELECT decisions FROM stage1_drawing_history WHERE revision_id=?", (revision,)).fetchone()
    if not row:
        return {}
    raw = row["decisions"]

    def read():
        history = decode(raw)
        mark_review_origins(db, revision, history, _inherited_cut)
        return history

    # A proof depends on audit, saved jobs and ancestors, not just decisions.
    # Never reuse it across connections, a local write, or a transaction.
    if not hasattr(db, "history_cache") or db.in_transaction or db.total_changes:
        return read()
    from markush.infrastructure.projections import ProjectionCache
    from markush.infrastructure.serialization import fingerprint
    if db.history_cache is None:
        db.history_cache = ProjectionCache(entries=4, capacity=4 * 1024 * 1024)
    version = db.execute("PRAGMA main.data_version").fetchone()[0]
    return db.history_cache.read(version, (revision, fingerprint(raw)), read)


def _exceptions(item, *, moves=None, exclude=None, release=None):
    """An exception follows proven edits, but retries of its original drawing also remain excluded.

    Keep independently excluded drawings separate. Releasing one exception must
    clear every alias of that exception, without clearing unrelated decisions.
    """
    blocked = excluded_drawings(item)
    families = [blocked.intersection(group) for group in item.get("exclusion_aliases", ())]
    families.extend({sig} for sig in blocked.difference(*families))
    if exclude and exclude not in blocked:
        families.append({exclude})
    if moves:
        for group in families:
            group.update({dest for sig in group for dest in moves.get(sig, ()) if dest not in blocked})
    retained = [group for group in families if group and release not in group]
    if not retained:
        return {}
    result = dict(excluded_drawings=sorted(set.union(*retained)))
    if aliases := sorted(sorted(group) for group in retained if len(group) > 1):
        result["exclusion_aliases"] = aliases
    return result


def check_switch_history(db, head, target):
    """Switching pointers has no inheritance step. Never reactivate a stale lesson."""
    from markush.revisions.structure_locks import for_revision, public
    if public(for_revision(db, head)) != public(for_revision(db, target)):
        raise Stage1Conflict("两个版本锁定的骨架不同。请先解除当前锁定，或在版本记录中恢复为新版本并核对。")
    current, other = history_for(db, head), history_for(db, target)
    target_drawings = None
    for key in current.keys() | other.keys():
        active, archived = current.get(key, {}), other.get(key, {})
        conflict = excluded_drawings(active) != excluded_drawings(archived)
        if archived.get("chosen"):
            conflict |= not active.get("chosen") or active.get("source") != archived.get("source")
        elif active.get("chosen"):
            # Independent formulas may have different ordinary splits. An
            # older copy of the same drawing must not forget an explicit cut.
            if target_drawings is None:
                row = db.execute("SELECT data FROM revisions WHERE id=?", (target,)).fetchone()
                target_drawings = {drawing_key(g) for g in decode(row["data"])["groups"]}
            conflict |= active["drawing"] in target_drawings
        if conflict:
            raise Stage1Conflict("两个方案的排除或拆分示例决定不同。为保留当前决定，请在版本记录中"
                                "核对目标方案后恢复为新版本。")


def _history_mapping(before, after):
    mapping = site_map(before, after, allow_linked=True)
    if (not mapping and before["assignments"].keys() <= after["assignments"].keys()
            and _eligible(before) and _eligible(after)):
        return terminal_expansion(before, after)
    return mapping


def exclusion_signatures(before, after):
    """An edit of this very group can inherit exceptions. A separate redraw cannot."""
    signatures = {drawing_key(after)}
    if before["core"] != after["core"] and _history_mapping(before, after):
        signatures.add(drawing_key(before))
    return signatures


def _drawing_transfers(previous, current):
    """Map both the chosen cut and its undo target, including renamed surviving groups."""
    old, new = ({g["name"]:g for g in groups} for groups in (previous, current))
    moves, signatures = {}, defaultdict(set)
    for name, before in pair_groups(old, new).items():
        after = new[name]
        left, right = _formula(before), _formula(after)
        if left == right:
            if before["name"] != name:
                moves[before["name"]] = (left, name, right, None)
            continue
        mapping = _history_mapping(before, after)
        if mapping:
            moves[before["name"]] = (left, name, right, mapping)
            signatures[drawing_key(before)].add(drawing_key(after))
    return moves, signatures


def _move_owner(owner, moves):
    if not owner or owner.get("name") not in moves:
        return owner
    left, name, right, mapping = moves[owner["name"]]
    if owner["formula"] != left:
        return owner
    if isinstance(mapping, TerminalExpansion):
        parts = mapping.extend(owner["parts"])
        try:
            if rebuild(left["core"],owner["parts"])!=rebuild(right["core"],parts):
                return owner
        except (ValueError, RuntimeError):
            return owner
    else:
        parts = remap_terms(owner["parts"], mapping) if mapping else owner["parts"]
    if parts is None:
        return owner
    return dict(name=name, formula=right, parts=parts)


def _same_cut(state, owner):
    return (state and owner and not state.get("conflict") and not owner.get("conflict")
            and state["name"] == owner["name"] and state["formula"] == owner["formula"]
            and combo_key(state["parts"]) == combo_key(owner["parts"]))


def _inherited_cut(key, original, current):
    try:
        return _valid_transfer(key, original, current)
    except (KeyError, ValueError, TypeError, RuntimeError, AttributeError, IndexError):
        # A damaged historical snapshot is not a proven port correspondence.
        return False


def _valid_transfer(key, original, current):
    """Use the same port proof as inheritance before consulting a pre-edit choice."""
    for record in (original, current):
        owner = record.get("state") or {}
        if (not owner.get("formula") or not owner.get("name") or not owner.get("parts")
                or record.get("chosen") != list(combo_key(owner["parts"]))
                or drawing_key(owner["formula"]) != record.get("drawing")):
            return False
    before, after = original["state"], current["state"]
    left, right = before["formula"], after["formula"]
    mapping = _history_mapping(dict(left, assignments={key: before["parts"]}),
                               dict(right, assignments={key: after["parts"]}))
    if not mapping:
        return False
    moved = _move_owner(before, {before["name"]: (left, after["name"], right, mapping)})
    return _same_cut(after, moved)


def inherit_teaching(db, revision, rules, updates, *, parent):
    """An exclusion belongs to a drawing and row. A positive lesson also needs an unchanged owner."""
    previous = history_for(db, parent["id"]) if parent else {}
    if not previous and not updates:
        return
    def context_of(data):
        return _hash([data["batch_id"], data["scope"], data["claims"]])

    context = context_of(rules)
    owners = _owners(rules["groups"])
    decisions = {}
    if previous:
        data = decode(parent["data"])
        # Accept legacy digests only against the actual parent that created them.
        legacy = _hash([data["batch_id"],data["scope"],data["claims"],data.get("write_combination_limits")])
        same_scope = context == context_of(data)
        moves, signatures = _drawing_transfers(data["groups"], rules["groups"])
        for key, item in previous.items():
            state = assignment_owner(owners[key], key)
            entry = dict(source=item.get("source") or parent["id"], state=state, context=context)
            entry.update(_exceptions(item, moves=signatures))
            if (same_scope and item.get("chosen") and (item.get("context") in (context, legacy) or item.get("origin_unverified"))
                    and _same_cut(state, _move_owner(item.get("state"), moves))
                    and all(_eligible(g) and key not in g.get("partial_evidence", {}) for g in owners[key])
                    and item["chosen"] == list(combo_key(item["state"]["parts"]))):
                drawing = item["drawing"]
                if drawing in signatures:
                    drawing = drawing_key(state["formula"])
                entry.update(drawing=drawing,
                             chosen=list(combo_key(state["parts"])), before=_move_owner(item.get("before"), moves))
                for field in ("batch_source", "manual_confirmation", "review_only", "origin_unverified"):
                    if item.get(field):
                        entry[field] = item[field]
            if entry.get("excluded_drawings") or entry.get("chosen"):
                decisions[key] = entry
    for key, item in (updates or {}).items():
        if item is None:
            decisions.pop(key, None)
        elif item != decisions.get(key):
            old = decisions.get(key, {})
            same_lesson = item.get("chosen") and all(old.get(k) == item.get(k) for k in ("drawing","chosen","before"))
            entry = dict(item, state=assignment_owner(owners[key], key),
                         source=old["source"] if same_lesson else revision, context=context)
            # Stamp the action only when a real revision is committed. A plain
            # replay keeps both the previous action and the assignment's origin.
            if entry.pop("confirm_manual", False):
                entry["manual_confirmation"] = dict(
                    revision=revision, same_value=bool(same_lesson), assignment_revision=entry["source"])
            elif same_lesson and old.get("manual_confirmation"):
                entry["manual_confirmation"] = old["manual_confirmation"]
            elif same_lesson and old.get("review_only"):
                entry["review_only"] = True
            # Re-saving an unchanged, ambiguous origin is not a fresh teaching gesture.
            stale = previous.get(key, {})
            if (stale.get("origin_unverified") and item.get("chosen")
                    and (same_lesson or all(stale.get(k) == item.get(k) for k in ("drawing", "chosen")))):
                entry["origin_unverified"] = True
            decisions[key] = entry
    if decisions:
        db.execute("INSERT INTO stage1_drawing_history VALUES (?,?)",(revision, encode(decisions)))


def drawing_context(rules, decisions, history):
    """A whole-batch regrouping must not rewrite a custom claim or a defined fragment."""
    protected = {d["id"] for d in decisions}
    if rules:
        claims = rules["claims"]
        if (len(claims) != 1 or claims[0].get("groups") is not None or claims[0].get("text")
                or claims[0].get("combinations") or rules["scope"] != "finite"):
            raise Stage1Conflict("当前稿有单独的条款范围，请从对应母核编辑并保留限定。")
        protected.update(k for k, groups in _owners(rules["groups"]).items()
                         if len(groups) != 1 or not _eligible(groups[0]) or groups[0].get("partial_evidence", {}).get(k))
    return dict(protected=sorted(protected), history=history)


def _reference_hints(group, auto, families, history):
    """Show only actual, complete, independent references. Hints never preselect options."""
    if not auto or not families:
        return
    edges = linked_r_chain(molecule(group["core"]))
    if not edges:
        return
    sites = chain_sites(edges)

    def pattern(parts):
        # Match only within the same X domain and concrete element assignment.
        variables = tuple(sorted(t for t in parts if is_atom_variable(t)))
        return variables, chain_pattern(parts, sites)

    by_value = defaultdict(set)
    for key, parts in auto.items():
        if key in history:
            continue
        variables, values = pattern(parts)
        if all(values):
            for index, value in enumerate(values):
                by_value[variables, index, value].add(key)
    for family in families:
        for option in family["options"]:
            for key, parts in option["assignments"].items():
                variables, values = pattern(parts)
                if None not in values:
                    continue
                matches = [by_value[variables, i, v] for i,v in enumerate(values) if v is not None]
                if matches and (refs := set.intersection(*matches)):
                    option.setdefault("reference_ids", {})[key] = sorted(refs)


def _shared_anchor_ports(core):
    """Distinct terminal slots at one atom can close a ring even with nonexchangeable labels."""
    return any(atom.GetAtomicNum() and len({
        n.GetAtomMapNum() for n in atom.GetNeighbors()
        if not n.GetAtomicNum() and n.GetDegree() == 1 and n.GetAtomMapNum()
    }) >= 2 for atom in core.GetAtoms())


def _batch_kind(core):
    from markush.substituents.matching.linked_topology import linked_r_components
    if core:
        if sum(len(g.edges) for g, _ in linked_r_components(core)) > 1:
            return "batch"
        if linked_r_chain(core):
            return "pair"
    return None


def supports_batches(formula):
    from markush.formulas.network_check import inspect_network
    if formula.get("positions"):
        return False
    check = inspect_network(formula)
    return not (check and check["blocked"]) and bool(_batch_kind(molecule(formula.get("core"))))


def _catalog_tags(formula, core):
    """Only invalidate jobs in domains whose numbering or candidates changed."""
    from markush.chem.sites import chain_length_sites
    from markush.substituents.matching.site_equivalence import free_permutations
    from markush.substituents.matching.adjacent_rings import has_adjacent_ports, has_reversible_ports

    if chain_length_sites(core):
        yield "chain2"
    if formula.get("positions"):
        yield "positions4"
        if core and sum(not a.GetAtomicNum() and a.GetDegree() == 1 for a in core.GetAtoms()) >= 2:
            yield "ringmaps2"
        if core and _shared_anchor_ports(core):
            yield "shared2"
        return
    choices = formula.get("atom_choices") or {}
    if prod(map(len, choices.values())) > MAX_X_COMBINATIONS:
        yield "x1"
    if not core:
        return
    if has_adjacent_ports(core):
        yield "adjacent2" if has_reversible_ports(formula, core) else "adjacent1"
        yield "ringmaps2"
    if _shared_anchor_ports(core):
        yield "shared2"
    if free_permutations(formula):
        yield "ports10"
    if atom_variable_count(formula) and multi_anchor_ports(core):
        yield "anchor1"
    kind = _batch_kind(core)
    if kind == "batch":
        yield "batch3"
    elif kind == "pair":
        yield "axis1"
        yield "pair3"


def catalog_version(formula):
    from markush.formulas.network_check import inspect_network
    check = inspect_network(formula)
    if check and check["blocked"]:
        return f"{DRAW_VERSION}.blocked1"
    tags = tuple(_catalog_tags(formula, molecule(formula.get("core"))))
    return ".".join((str(DRAW_VERSION), *tags)) if tags else DRAW_VERSION


def catalog(payload, *, keep_equivalent_choices=False, trace=None, swap_pair=(), review_saved=False):
    from markush.chem.equivalent_paths import path_policy
    from .stereo_paths import checked_sources, confirmed_paths
    # A fresh search on a saved formula needs the same proof as the preview.
    # Cached drawing jobs are always evaluated under their own version.
    opted_in = review_saved or (payload.get("equivalent_paths") == 1 and payload.get("match_review") == 1)
    enabled = opted_in and not payload.get("pins") and not payload["formula"].get("positions")
    with path_policy(enabled):
        if enabled:
            payload = dict(payload, records=checked_sources(payload))
        result = _catalog(payload, keep_equivalent_choices=keep_equivalent_choices, trace=trace, swap_pair=swap_pair)
        if enabled and not review_saved:
            if ids := confirmed_paths(payload["records"], result):
                result["equivalent_path_ids"] = ids
        return result


def _catalog(payload, *, keep_equivalent_choices=False, trace=None, swap_pair=()):
    group = payload["formula"]
    if group.get("positions"):
        from markush.substituents.matching.position_matching import position_catalog
        return position_catalog(payload)
    rows = payload["records"]
    protected = set(payload["protected"])
    signature = drawing_key(group)
    history = _for_drawing(payload["history"], signature)
    # Releasing a lock can change the available reference molecules. Never
    # substitute a newly inferred cut for a previous deliberate choice.
    active = [r for r in rows if r["id"] not in protected and not r["problems"]]
    from markush.formulas.network_check import inspect_network, solve_checked, summarize
    network = inspect_network(group)
    if network and network["blocked"]:
        network["failures"] = {"drawing_blocked":len(active)}
        return {**group, "network":network, "site_labels":site_names(group["core"]),
                "auto":{}, "auto_ids":[], "families":[], "position_choices":[], "cut_ids":[],
                "previous_batch_ids":[], "excluded_ids":[], "reviewed_cut_ids":[],
                "protected_ids":sorted(protected), "undoable_ids":[],
                "pending":[dict(id=r["id"], code="drawing_blocked", reason="通式连接待核对") for r in active]
                          + [dict(id=r["id"], code="invalid_input", reason="、".join(r["problems"]))
                             for r in rows if r["problems"]]}
    from markush.substituents.matching.port_search import port_search
    bound = dict(group, pins=payload["pins"]) if payload.get("pins") else group
    preferred = payload.get("matching_assignments")
    search = None
    if not keep_equivalent_choices or swap_pair:
        search = port_search(bound, protected=() if swap_pair else history,
                             preferred=preferred, trace=trace, keep_pair=swap_pair)
    auto, undecided = solve_checked(group, active, network, payload.get("network_strategy"),
                                    payload.get("network_focus"), trace=trace, search=search)
    retry, recovered = None, set()
    if payload.get("local_retry") == 1 and undecided and not keep_equivalent_choices and not swap_pair:
        from .local_retry import retry_unfinished
        retry, recovered = retry_unfinished(payload, active, network, auto, undecided)
    if trace:
        trace.groups = [g.get("sites") or g["labels"] for g in (network or {}).get("groups", [])]
        trace.observe("candidates", auto, undecided)
    if not keep_equivalent_choices:
        fold_assignments(bound, active, auto, undecided, existing=bool(payload.get("expected_head")),
                         preferred=preferred, protected=history, trace=trace)
    if trace:
        trace.observe("equivalence", auto, undecided, skip="keep_choices" if keep_equivalent_choices else None)
    # A later stage may reopen a real cut. Recheck only changed rows and
    # preserve the explicit review state, exclusions and earlier manual choice.
    before_supplements = {k: tuple(map(tuple, v["options"])) for k, v in undecided.items()}
    reopened = None
    if history and auto:
        from .alternatives import reopen_scope_family
        # Extra rows must not push the original manual comparison past its size limit.
        prior_auto = {k:v for k,v in auto.items() if k not in recovered} if recovered else auto
        reopened = reopen_scope_family(group, prior_auto, active, payload["history"], trace=trace)
        if reopened:
            for key in reopened["ids"]:
                del auto[key]
    reopened_families = [reopened] if reopened else []
    if trace:
        trace.observe("history", auto, undecided, families=reopened_families,
                      skip=None if history else "no_history")
    # A single conventional cut is not necessarily the only possible assignment.
    # Keep the preference itself out of the reusable job. An explicit preference
    # must be checked before classifying any linked cut as an automatic result.
    review = payload.get("check_cut_preference")
    from markush.substituents.matching.candidates import supplement_cuts, supplement_inner_links
    inputs = {r["id"]:r["key"] for r in active}
    supplement_inner_links(group, auto, undecided, inputs, history, review=review, trace=trace)
    if trace:
        trace.observe("inner_links", auto, undecided, families=reopened_families)
    if review or history:
        from .alternatives import reviewed_cuts
        supplement_cuts(group, undecided, inputs, history, review=review, trace=trace)
        for key, parts in list(auto.items()):
            lesson = history.get(key,{}).get("chosen")
            if not lesson and not (review and split_linked_r_values(parts)[0]):
                continue
            del auto[key]
            options = reviewed_cuts(group, parts, inputs[key], trace=trace, key=key)
            if lesson and not any(list(combo_key(o))==lesson for o in options):
                undecided[key] = dict(code="prior_unresolved",reason="原拆分示例未能按本图重现，请核对原拆分结果。",options=[])
                continue
            reason = ("已有人工拆分示例，请核对本次拆分结果。" if lesson else
                      "请核对相连变量是否符合本次偏好，常规切口也需验证。")
            undecided[key] = dict(reason=reason, options=options,
                                  reviewed_cut=bool(review and not lesson and len(options)>1))
    if trace:
        trace.observe("cut_review", auto, undecided, families=reopened_families,
                      skip=None if review or history else "no_preference_or_history")
    batch = None
    if _batch_kind(molecule(group["core"])):
        from .batch import BatchCuts
        batch = BatchCuts(group, active, payload.get("extension_sources", ()), history, payload["history"],
                          first=not payload.get("expected_head") and not payload.get("pins"))
        batch.prepare(auto, undecided, trace=trace)
    if not keep_equivalent_choices:
        changed = [r for r in active if (item := undecided.get(r["id"])) and len(item["options"]) > 1
                   and tuple(map(tuple, item["options"])) != before_supplements.get(r["id"])]
        if changed:
            from markush.substituents.matching.site_equivalence import collapse
            collapse(bound, changed, auto, undecided, protected=history, preferred=preferred,
                     require_match=bool(payload.get("expected_head")), trace=trace, stage="batch", keep_manual=True)
    if trace:
        trace.observe("batch", auto, undecided, families=reopened_families,
                      skip=None if batch else "not_applicable")
    # A sole newly computed cut is not permission to discard a saved one.
    for key, saved in (preferred or {}).items():
        if key in auto and key not in history and (not saved or combo_key(saved) != combo_key(auto[key])):
            undecided[key] = dict(reason="本次归属与原稿不同，请核对后选择。", options=[auto.pop(key)])
    families = grouped_choices(undecided)
    if reopened:
        families.append(dict(reopened, key=f"F{len(families)+1}"))
    compare_candidates(group, active, families, preferred)
    _reference_hints(group, auto, families, history)
    positions = drawing_positions(group, active, undecided, families, permits=batch.permits if batch else None)
    undoable = []
    for family in families:
        for choice in family["options"]:
            for key, parts in choice["assignments"].items():
                prior = history.get(key)
                if prior and prior.get("chosen") == list(combo_key(parts)):
                    choice["suggested_ids"].append(key)
                    undoable.append(key)
    from markush.substituents.review.joint_values import trial_rings
    rings, variants, failures = trial_rings(group, auto, families, active, trace=trace)
    for key, issue in failures.items():
        del auto[key]
        undecided[key] = issue
    available = set(auto) | {k for family in families for k in family["ids"]}
    excluded = [k for k,v in history.items() if k in available and v.get("excluded")]
    labels = site_names(group["core"])
    if payload.get("match_review") == 1 and not keep_equivalent_choices and not swap_pair:
        from .match_review import review_misses
        review_misses(payload, active, undecided)
    summarize(network, undecided)
    if retry:
        retry["resolved"] = len(recovered.intersection(auto))
    return {**group, **({"network":network} if network else {}),
            **({"local_retry":retry} if retry else {}),
            **({"pins": payload["pins"]} if payload.get("pins") else {}),
            **({"batch_cuts":batch.menu(families, labels)} if batch else {}),
            "previous_batch_ids":[k for k in undoable if payload["history"][k].get("batch_source")],
            **({"stereo_rings": variants} if variants else {}),
            "site_labels":labels, "rings":rings, "auto":auto, "auto_ids":[r["id"] for r in active if r["id"] in auto], "families":families, "excluded_ids":excluded,
            "position_choices":positions, "cut_ids":[k for k,item in undecided.items() if item.get("unsplit") or item.get("inner_link")],
            "reviewed_cut_ids":[k for k,item in undecided.items() if item.get("reviewed_cut")],
            "protected_ids":[r["id"] for r in rows if r["id"] in protected and not r["problems"]],
            "undoable_ids":undoable, "pending":[dict(id=k, reason=v["reason"],
                    code=v.get("code","template_mismatch"), suggested_core=v.get("suggested_core"),
                    **({"diagnosis": v["diagnosis"]} if v.get("diagnosis") else {}))
                    for k,v in undecided.items() if not v["options"]] + [
                dict(id=r["id"], code="invalid_input", reason="、".join(r["problems"])) for r in rows if r["problems"]]}


def batch_sources(trial, body):
    """Check provenance against server choices, including partial batches after overrides."""
    fragment_sources = {}
    if getattr(body, "fragment_picks", None) or getattr(body, "fragment_redo", None):
        from markush.substituents.fragments.choices import validate
        fragment_sources = validate(trial, body)
    position = getattr(body, "position_pick", None)
    if not body.batches and not body.learned_ids and not position:
        return fragment_sources
    plans = {p["id"]:p for p in trial.get("batch_cuts",{}).get("plans",())}
    picks = {k:p.option for p in body.selections for k in p.ids} if hasattr(body,"selections") else None
    # Learned suggestions are ordinary selections with a non-teaching marker.
    # This marker never authorizes an option, changes a lock or bypasses verification.
    selected = picks if picks is not None else dict(body.individual)
    learned = set(body.learned_ids)
    if len(learned) != len(body.learned_ids) or any(not selected.get(k) for k in learned):
        raise Stage1Conflict("批量填入的编号与选择不符，请重新核对。")
    sources = {**fragment_sources, **{k:"按拆分规则批量填入" for k in sorted(learned)}}
    if position:
        rule = next((p for p in trial.get("position_choices", ()) if p["id"] == position.strategy), None)
        for key in position.ids:
            if (not rule or key in sources or key not in rule["options_by_id"]
                    or selected.get(key) != rule["options_by_id"][key]):
                raise Stage1Conflict("按位置批选与本次选中的编号或归属不符，请重新核对。")
            sources[key] = "按位置批选"
    for batch in body.batches:
        plan = plans.get(batch.strategy)
        for key in batch.ids:
            if (not plan or key in sources or key not in plan["options_by_id"] or
                    (picks is not None and picks.get(key) != plan["options_by_id"][key])):
                raise Stage1Conflict("整批切法与本次选中的编号或归属不符，请重新核对。")
            sources[key] = plan["title"]
    return sources


def check_manual_ids(body, selected, sources):
    """The optional event list attributes existing picks. It never authorizes a pick."""
    ids = set(body.manual_ids)
    if (len(ids) != len(body.manual_ids) or ids.intersection(sources)
            or ids.intersection(body.excluded_ids) or ids.intersection(body.undo_ids)
            or ids.intersection(getattr(body, "held_ids", ()))
            or any(not selected.get(key) for key in ids)):
        raise Stage1Conflict("人工确认须对应本次单独选择，不能重复或与批选、暂缓及例外混用。")


def resolve_choices(trial, body, *, allow_empty=False):
    sources = batch_sources(trial, body)
    options = {(f["key"],o["key"]):o["assignments"] for f in trial["families"] for o in f["options"]}
    available = set(trial["auto"]) | {k for f in trial["families"] for k in f["ids"]}
    undo = set(body.undo_ids)
    requested = (body.excluded_ids if "excluded_ids" in body.model_fields_set
                 else [k for k in trial["excluded_ids"] if k not in undo])
    excluded = set(requested)
    if (len(excluded | undo) != len(requested)+len(body.undo_ids)
            or not excluded <= available or not undo <= set(trial["undoable_ids"])):
        raise Stage1Conflict("排除或撤回的编号不在当前预览中，或重复选择。")
    manual = {}
    for item in body.selections:
        pool = options.get((item.family,item.option), {})
        for key in item.ids:
            if key not in pool or key in manual or key in excluded or key in undo:
                raise Stage1Conflict("同一编号只能采用本类的一种有效拆分方式，不能同时排除或撤回。")
            manual[key] = pool[key]
    check_manual_ids(body, manual, sources)
    if body.lock and not manual:
        raise Stage1Conflict("请选择需要锁定的人工拆分设置。")
    applied = {k:v for k,v in trial["auto"].items() if k not in excluded}
    applied.update(manual)
    if not allow_empty and not (applied or undo or excluded or trial["excluded_ids"]):
        raise Stage1Conflict("请先选定要采用的拆分结果或例外。")
    return applied, manual, excluded, undo


def drawing_summary(records, trial, groups, applied, manual, excluded, undo, outcome):
    """Keep one row per imported line. Its disposition and where it ended up are independent."""
    owners = _owners(groups)
    blocked = set(trial["protected_ids"])
    pending = {p["id"]:p for p in trial["pending"]}
    unresolved = {key: family for family in trial["families"] for key in family["ids"]}
    concerns = {i.get("id") for i in outcome["validation"]["issues"]}
    unspecified = [r["id"] for r in records if "unspecified_stereo" in r.get("warnings", ()) and not r["problems"]]
    rows = []
    for r in records:
        key = r["id"]
        status = ("invalid" if r["problems"] else "protected" if key in blocked else
                  "excluded" if key in excluded else "undo" if key in undo else
                  "selected" if key in manual else "automatic" if key in applied else
                  "unmatched" if key in pending else "undecided")
        retained = ([g["name"] for g in owners[key]]
                    if not r["problems"] and key not in applied and key not in undo else [])
        detail = pending.get(key, {}) if status == "unmatched" else {}
        if status == "undecided" and key in unresolved:
            family = unresolved[key]
            count = len(family["options"])
            detail = dict(code="ambiguous" if count > 1 else "unconfirmed",
                          reason=family["reason"], options=count)
        rows.append(dict(line=r["line"], id=key, status=status, retained=retained,
                         review=key in concerns, reason="、".join(r["problems"]) or detail.get("reason", ""),
                         code=detail.get("code"), choices=detail.get("options", 0)))
    retained_centers = [key for key in applied if key in outcome.get("input_chirality", {})]
    return dict(total=len(rows), applied=len(applied), verified=len(outcome["verified_ids"]),
                **({"retained_chirality": len(retained_centers), "retained_chirality_ids": retained_centers}
                   if retained_centers else {}),
                **({"unspecified_stereo_ids": unspecified} if unspecified else {}),
                formula=drawing_key(trial),
                retained=sum(bool(r["retained"]) for r in rows), rows=rows)


def _allocation(parts, trial):
    """Short impact text. Exact stereochemical terms remain in the review options."""
    from markush.chem.links import DIRECT_BONDS, direct_bond_type
    values, _ = split_linked_r_values(parts)
    result = []
    for site, name in trial["site_labels"].items():
        if site not in values:
            continue
        mol = molecule(values[site])
        label = DIRECT_BONDS.get(direct_bond_type(mol))
        if not label:
            atoms = mol.GetNumHeavyAtoms()
            rings = mol.GetRingInfo().NumRings()
            label = (f"{atoms} 个重原子" + (f"、{rings} 个环" if rings else "")
                     if atoms else values[site])
        result.append(f"{name} {label}")
    return "，".join(result)


def trial_plan(batch, previous, records, prior, history, decisions, trial, body, *, rematch=False):
    """In-memory comparison. Saving always rechecks the current revision independently."""
    plan = make_plan(batch, previous, records, prior, history, trial, body, decisions=decisions, rematch=rematch)
    check_plan_constraints(previous, plan, decisions)
    return plan


def make_plan(batch, previous, records, prior, history, trial, body, *, decisions=(), limit_pairs=False, rematch=False):
    from markush.work import calculate

    if body.scope_option:
        if trial.get("positions"):
            raise Stage1Conflict("可变位点请按实际命中的连接图核对范围。")
        if body.batches or body.learned_ids or body.manual_ids or body.fragment_picks or body.position_pick:
            raise Stage1Conflict("整批切法不能与另一种范围方案同时采用。")
        from .alternatives import scope_plan
        return scope_plan(batch, previous, records, prior, history, decisions, trial, body)

    applied, manual, excluded, undo = resolve_choices(trial, body, allow_empty=rematch)
    released = set(trial["excluded_ids"]) - excluded - undo
    formula = _formula(trial)
    signature = drawing_key(formula)
    rows = {r["id"]:r for r in records if not r["problems"]}
    targets = None
    if trial.get("positions"):
        from markush.substituents.matching.position_matching import validate_applied
        targets = validate_applied(trial,body,applied,rows)
    else:
        for key, terms in applied.items():
            if key not in rows or rebuild(formula["core"], terms, x_sites=atom_variable_count(formula),
                                         atom_choices=formula["atom_choices"], input_key=rows[key]["key"]) != rows[key]["key"]:
                raise Stage1Conflict("有取值未能按编号还原，不能应用该方案。")
    groups = _merge(previous, formula, applied, undo, history,targets=targets)
    sources = batch_sources(trial, body)
    confirmed = set(body.manual_ids)
    carried = {k for k in manual.keys() - sources.keys() - confirmed
               if history.get(k, {}).get("drawing") == signature
               and history[k].get("chosen") == list(combo_key(manual[k]))}
    # Presence distinguishes a current client (including restored choices with
    # no evidence of a click) from legacy requests that predate this field.
    unknown = manual.keys() - sources.keys() - confirmed - carried
    if "manual_ids" in body.model_fields_set and unknown:
        raise Stage1Conflict("无法核实以下选择的来源，请重新单独选择或批选：" + "、".join(sorted(unknown)))
    reason = f"整批手绘拆分，采用 {len(applied)} 条，人工选择 {len(manual)-len(sources)-len(carried)} 条，排除 {len(excluded)} 条，撤回 {len(undo)} 条"
    if carried:
        reason += f"，沿用原选择 {len(carried)} 条"
    if sources:
        reason += f"，按整批切法选择 {len(sources)} 条"
    if released:
        reason += f"，取消排除 {len(released)} 条"
    if previous:
        draft = {**previous, "parent_id":body.expected_head, "groups":groups, "reason":reason}
        draft["scheme"] = "unique" if len(groups)==1 else "grouped"
    else:
        draft = Revision(batch_id=batch, stage=1, title="手绘通式基础稿", groups=groups,reason=reason).model_dump()
    if targets is not None and not previous:
        draft["write_combination_limits"] = True
        draft["scheme"] = "unique" if len(groups)==1 else "grouped"
    if limit_pairs:
        draft["write_combination_limits"] = True
        draft["reason"] += "，仅保留已列组合"
    normalize_evidence(draft)
    alignment = edit_alignment(previous,draft,prior) if previous else None
    outcome = calculate(records,draft,[],lambda _:None,alignment=alignment)
    if not set(applied) <= set(outcome["verified_ids"]):
        raise Stage1Conflict("批量拆分预览未能核对所有选中编号。")
    if previous is None:
        previous = dict(groups=[], claims=[], scope="finite")
        prior = dict(verified_ids=[], generated_smiles=[], validation={"checks":{}}, claim_ranges=[],
                     draft_scope=dict(complete=False, covered_ids=[], extra_examples=[]))
    summary = summarize_change(previous,draft,prior,outcome,len(records),force=True,records=records)
    summary["drawing_summary"] = outcome["drawing_summary"] = drawing_summary(
        records, trial, groups, applied, manual, excluded, undo, outcome)
    differences = changed_selections(trial, body.selections)
    if targets is None:
        automatic = {k: v for k, v in applied.items() if k not in manual}
        differences.extend(adjacent_redraw_changes(previous["groups"], formula, rows, automatic))
    if differences:
        summary["drawing_summary"]["ownership_changes"] = differences
        summary["requires_confirmation"] = True
        summary["risks"].append("已选切口与原稿不同，请逐号核对原子和连接位置。")
    if targets is not None:
        summary["drawing_summary"]["position_groups"] = [
            dict(name=g["name"],core=g["core"],x_sites=g.get("x_sites"),landing=g["attachment"]["landing"],
                 ids=[key for key in g["assignments"] if key in applied])
            for g in groups if g.get("attachment") and applied.keys() & g["assignments"].keys()]
        summary["requires_confirmation"] = True
    if confirmed:
        summary["drawing_summary"]["manual_ids"] = list(body.manual_ids)
    if sources:
        summary["drawing_summary"]["batch_sources"] = sources
    if body.fragment_picks:
        from markush.substituents.fragments.choices import provenance
        summary["drawing_summary"]["fragment_picks"] = provenance(body, applied)
    reopened = trial.get("batch_cuts", {}).get("reopened", {})
    changes = []
    for family in trial["families"] if reopened else ():
        for key in family["ids"]:
            if key not in reopened or key not in manual:
                continue
            before = next(o["assignments"][key] for o in family["options"] if o["key"] == reopened[key])
            if combo_key(before) != combo_key(manual[key]):
                changes.append(dict(id=key, before=_allocation(before, trial), after=_allocation(manual[key], trial)))
    if changes:
        summary["drawing_summary"]["cut_changes"] = changes
    summary.update(applied_ids=list(applied), manual_ids=list(manual), excluded_ids=sorted(excluded),
                   undo_ids=sorted(undo), released_ids=sorted(released))
    if applied and body.instruction.strip():
        conflicts = []
        for current in (summary["drawing_summary"]["position_groups"] if targets is not None else [formula]):
            subset = {k:applied[k] for k in current["ids"]} if targets is not None else applied
            match, conflict = check_preference(body.instruction, current["core"],
                                                dict(assignments=subset, classes=[current]),atom_choices=formula.get("atom_choices"))
            if match is not True:
                prefix = current["name"]+" · " if targets is not None else ""
                conflicts.append(prefix+(conflict or "无法完整验证所填偏好，请人工核对实际取值。"))
        if conflicts:
            summary["preference_review"] = " ".join(conflicts)
            summary["risks"].append("本次采用的拆分结果需确认。" + summary["preference_review"])
    if summary["lost"]:
        summary["risks"].append("撤回后部分编号需要重新核对，请检查减少的还原结果。")
    owners = _owners(previous["groups"])
    updates = {}
    for key in set(applied) | excluded | undo | released:
        old = history.get(key, {})
        item = {}
        # Only adopting a replacement or explicitly undoing it revokes a lesson.
        if key not in applied and key not in undo and old.get("chosen"):
            item = {field:old[field] for field in ("drawing","chosen","before")}
        if key in manual:
            before = (old["before"] if old.get("chosen") and old["drawing"] == signature
                      else assignment_owner(owners[key], key))
            item = dict(drawing=signature, chosen=list(combo_key(applied[key])), before=before)
        if key in confirmed:
            item["confirm_manual"] = True
        if key in sources:
            item["batch_source"] = sources[key]
        elif (old.get("batch_source") and item.get("chosen") == old.get("chosen")
              and item.get("drawing") == old.get("drawing")):
            item["batch_source"] = old["batch_source"]
        item.update(_exceptions(old, exclude=signature) if key in excluded else _exceptions(old, release=signature))
        updates[key] = item or None
    return dict(summary=summary, rules=draft, outcome=outcome, teaching=updates,
                decision_change=AssignmentDecision(action="lock", lines=[rows[k]["line"] for k in manual])
                if body.lock else None)


def preview_plans(batch, previous, records, prior, history, decisions, trial, body):
    """Offer combination limits only after independent revalidation of the exact same assignments."""
    from markush.revisions.validation import clean_stage1, limit_paragraphs, stage1_preview

    plan = make_plan(batch,previous,records,prior,history,trial,body,decisions=decisions)
    plans = {"strict":plan}
    checked = plan["outcome"]
    scope = checked["draft_scope"]
    # Offer a second *fully checked* document only for a complete first drawing.
    # No saved limits, exclusions, custom clauses or historical choices are rewritten.
    if (previous is None and not trial.get("positions") and not body.scope_option and not body.excluded_ids
            and len(plan["rules"]["groups"])==1 and len(checked["verified_ids"])==len(records)
            and scope["extra_count"] and not scope["review"] and not scope["failed_combinations"]
            and not checked["validation"]["issues"] and not plan["summary"].get("preference_review")):
        limited = make_plan(batch,previous,records,prior,history,trial,body,
                            decisions=decisions, limit_pairs=True)
        after = limited["outcome"]
        if (clean_stage1(after) and after["draft_scope"]["limited_groups"]
                and limited["rules"]["groups"]==plan["rules"]["groups"]
                and set(after["verified_ids"])==set(checked["verified_ids"])):
            paragraphs = limit_paragraphs(stage1_preview(limited["rules"]))
            if paragraphs:
                limited["summary"].update(requires_confirmation=True,limit_paragraphs=paragraphs,
                                          original_extras=scope["extra_count"],original_complete=scope["complete"])
                plans["limited"] = limited
    return plans

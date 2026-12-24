from collections import Counter, defaultdict
from functools import lru_cache
from itertools import product
from math import prod
from typing import NamedTuple

from rdkit import Chem, rdBase

from markush.chemistry import (
    LinkedValueMismatch,
    cut_linked_r_sites,
    decompose,
    is_atom_variable,
    linked_r_layout,
    linked_r_outer_bonds,
    molecule,
    rebuild,
    serialize_draft_mol,
    split_linked_r_values,
    validate_linked_r_values,
)
from markush.linked_r_batch import (LinkedRForest, chain_sites, chain_split_plan, cut_review, linked_r_chain,
                             split_fragments, verified_cut)
from markush.revisions.mutations import apply_linked_edit, migrate_limits
from markush.chem.term_semantics import CandidateSearchLimit, ReconstructionUncertain


MAX_GRAPH_STATES = 256


def opened_cycle_fragments(original, closure):
    fragment = molecule(original)
    if fragment is None or len(Chem.GetMolFrags(fragment)) != 1:
        return
    for bond in fragment.GetBonds():
        if (not bond.IsInRing() or str(bond.GetBondType()) != closure.bond_type
                or min(bond.GetBeginAtom().GetAtomicNum(), bond.GetEndAtom().GetAtomicNum()) <= 1):
            continue
        with rdBase.BlockLogs():
            opened = Chem.FragmentOnBonds(fragment, [bond.GetIdx()], dummyLabels=[(0, 0)])
            # Leave one copy of the closure port at each of the two original bond endpoints.
            for atom in list(opened.GetAtoms())[fragment.GetNumAtoms():]:
                atom.SetAtomMapNum(closure.join)
            if not Chem.SanitizeMol(opened, catchErrors=True):
                yield Chem.MolToSmiles(opened)


def _closure_ports_below(graph):
    """For each tree cut, count both ends of every closure in the detached subtree."""
    ports = defaultdict(Counter)
    for closure in graph.closures:
        ports[closure.near_site][closure.join] += 1
        ports[closure.far_site][closure.join] += 1
    for edge in reversed(graph.edges):
        ports[edge.near_site].update(ports[edge.far_site])
    return ports


def _zero_cuts(fragment, edge, zero_sites):
    """Split on an exterior port only when that end can be a zero-length chain."""
    from .linked_topology import cut_bond_pair, hydrogen_cut_pairs

    if edge.bond_type != "SINGLE":
        return
    for port in fragment.GetAtoms():
        if port.GetAtomicNum() or port.GetDegree() != 1:
            continue
        near = port.GetAtomMapNum() == edge.anchor
        site = edge.near_site if near else edge.far_site
        if zero_sites.get(site) == 2 and str(port.GetBonds()[0].GetBondType()) == "SINGLE":
            pair = cut_bond_pair(fragment, port.GetBonds()[0].GetIdx(), edge)
            if pair:
                yield pair
    if zero_sites.get(edge.far_site) == 1:
        yield from hydrogen_cut_pairs(fragment, edge, [a.GetIdx() for a in fragment.GetAtoms()
                                                       if a.GetAtomicNum() > 1 and a.GetTotalNumHs()])


def graph_candidates(starting_values, graph, *, terminal_hydrogen=False, open_cycle=False, zero_sites=None):
    """Cut a rooted fragment into the connected components of the variable graph."""
    edges = graph.edges
    sites = chain_sites(edges)
    positions = {site: index for index, site in enumerate(sites)}
    parents = {edge.near_site for edge in edges}
    internal_ports = {edge.join for edge in edges}
    closure_ports = {closure.join for closure in graph.closures}
    expected = _closure_ports_below(graph) if graph.closures else {}
    budget = MAX_GRAPH_STATES
    states = {starting_values}
    if open_cycle:
        # Recompute ring membership after each opening. An already opened bridge
        # cannot be cut again as a ring edge. All openings share the search budget.
        for closure in graph.closures:
            opened_states = set()
            for state in states:
                for opened in opened_cycle_fragments(state[0], closure):
                    opened_states.add((opened, *state[1:]))
                    if len(opened_states) > budget:
                        raise CandidateSearchLimit("候选开环位置过多，已达到搜索上限，请先核对变量边界。")
            if not opened_states:
                return (), "原片段中未找到足够的可按闭环连接键型切开的环键。"
            budget -= len(opened_states)
            states = opened_states
    for edge in edges:
        parent = positions[edge.near_site]
        child = positions[edge.far_site]
        if starting_values[child]:
            continue
        next_states = set()
        for state in states:
            fragment = molecule(state[parent])
            if fragment is None:
                continue
            options = split_fragments(fragment, edge, allow_hydrogen=terminal_hydrogen and edge.far_site not in parents)
            if zero_sites:
                for near, far in _zero_cuts(fragment, edge, zero_sites):
                    options.setdefault(near, set()).add(far)
            for near, distal in options.items():
                for far in distal:
                    far_ports = [atom.GetAtomMapNum() for atom in molecule(far).GetAtoms() if not atom.GetAtomicNum()]
                    # A later cut must leave previously assigned connections on their own branch.
                    if set(far_ports) & internal_ports != {edge.join}:
                        continue
                    if closure_ports and Counter(p for p in far_ports if p in closure_ports) != expected[edge.far_site]:
                        continue
                    updated = list(state)
                    updated[parent], updated[child] = near, far
                    next_states.add(tuple(updated))
                    if len(next_states) > budget:
                        raise CandidateSearchLimit("候选切法过多，已达到搜索上限，请先核对变量边界。")
        if not next_states:
            return (), ""
        budget -= len(next_states)
        states = next_states
    return sorted(states), ""


class _Segment(NamedTuple):
    sites: tuple[str, ...]
    original: str
    retained: tuple[str, ...]
    options: tuple[tuple[str, ...], ...]


def _segment_options(graph, linked, ordinary, layout, outer, candidates):
    """Consume only this component's starting fragment. Keep established boundaries."""
    sites = tuple(chain_sites(graph.edges))
    current = {site: linked[site] for site in sites if site in linked}
    if current:
        if (sites[0] not in current
                or any(e.far_site in current and e.near_site not in current for e in graph.edges)
                or any(not {c.near_site, c.far_site} <= current.keys() for c in graph.closures)):
            raise ValueError("已有取值缺少相邻变量或闭环端点，请核对原片段。")
        initial = tuple(current.get(site, "") for site in sites)
        retained = tuple(f"{site}={value}" for site, value in current.items())
        boundary = dict.fromkeys(e.near_site for e in graph.edges
                                 if e.near_site in current and e.far_site not in current)
        original = ".".join(current[site] for site in boundary)
    else:
        anchor = graph.edges[0].anchor
        attached = [(i, mol) for i, part in enumerate(ordinary)
                    if not is_atom_variable(part) and (mol := molecule(part)) is not None
                    and any(not atom.GetAtomicNum() and atom.GetAtomMapNum() == anchor for atom in mol.GetAtoms())]
        if len(attached) != 1:
            raise ValueError("找不到唯一的相连变量起始片段，请核对连接端点。")
        (index, fragment), = attached
        original = Chem.MolToSmiles(fragment)
        initial = (original, *("" for _ in graph.edges))
        retained = (ordinary.pop(index),)

    local_layout = {site: layout[site] for site in sites}
    for terminal_h in (False, True):
        cuts, reason = candidates(initial, graph, terminal_hydrogen=terminal_h,
                                  open_cycle=bool(graph.closures and not current))
        if reason:
            raise ValueError(reason)
        valid = []
        for cut in cuts:
            try:
                validate_linked_r_values(local_layout, dict(zip(sites, cut, strict=True)), outer)
            except LinkedValueMismatch:
                continue
            except ValueError as error:
                raise ReconstructionUncertain("独立变量段的端口核对未能完成。") from error
            valid.append(cut)
        if valid:
            return _Segment(sites, original, retained, tuple(valid))
    raise ValueError("未找到符合本段连接端点和键型的切法，已保留原片段。")


def _assemble_segments(ordinary, segments, choices):
    parts = list(ordinary)
    for segment, cut in zip(segments, choices, strict=True):
        if cut is None:
            parts.extend(segment.retained)
        else:
            parts.extend(f"{site}={value}" for site, value in zip(segment.sites, cut, strict=True))
    return parts


def _complete_segments(ordinary, segments, verifies):
    """A drawing choice must specify every segment, including the other ambiguous ones."""
    pools = [segment.options for segment in segments]
    if prod(map(len, pools)) > MAX_GRAPH_STATES:
        raise CandidateSearchLimit("独立变量段的组合超过搜索上限，请先核对切分位置。")
    return [cuts for cuts in product(*pools) if verifies(_assemble_segments(ordinary, segments, cuts))]


def _alternatives(complete):
    return [tuple(dict.fromkeys(pool)) for pool in zip(*complete, strict=True)]


def graph_split_plan(group, records, graph, *, review_cut=None, collect_choices=False):
    edges = graph.edges
    sites = tuple(chain_sites(edges))
    site_set = set(sites)
    valid = {row["id"]: row["key"] for row in records if not row["problems"]}
    assignments, pending = {}, defaultdict(list)
    partial, complete_choices = {}, {}
    candidates = lru_cache(maxsize=256)(graph_candidates)
    preserved = 0
    if isinstance(graph, LinkedRForest):
        core = molecule(group["core"])
        layout = linked_r_layout(core)
        outer = linked_r_outer_bonds(core, layout)

    def flag(identifier, reason, original=None, cuts=(), locations=sites, *, more_segments=False, code=None):
        pending[original, tuple(cuts), reason, locations, more_segments, code].append(identifier)

    for identifier, parts in group["assignments"].items():
        with cut_review(identifier, flag) as context:
            if identifier not in valid:
                flag(identifier, "该编号的输入仍待确认。")
                continue

            def verifies(values):
                return verified_cut(group, values, valid[identifier], rebuild)

            try:
                linked, ordinary = split_linked_r_values(parts)
            except ValueError as exc:
                flag(identifier, str(exc))
                continue
            if linked.keys() == site_set and verifies(parts):
                preserved += 1
                continue
            if isinstance(graph, LinkedRForest):
                if not linked.keys() <= site_set:
                    flag(identifier, "已有变量与当前通式不符，请核对原片段。")
                    continue
                segments = []
                try:
                    for component in graph.components:
                        segments.append(_segment_options(component, linked, ordinary, layout, outer, candidates))
                    complete = _complete_segments(ordinary, segments, verifies)
                    if not complete:
                        flag(identifier, "未找到可整条回拼的切法，请核对所有连接段。")
                        continue
                    if collect_choices:
                        if len(complete) == 1:
                            assignments[identifier] = _assemble_segments(ordinary, segments, complete[0])
                        else:
                            complete_choices[identifier] = [_assemble_segments(ordinary, segments, cuts)
                                                            for cuts in complete]
                            flag(identifier, "独立变量段有多种可整条回拼的切法，请确认各段归属。")
                        continue
                    verified = _alternatives(complete)
                except (CandidateSearchLimit, ReconstructionUncertain):
                    raise
                except ValueError as exc:
                    failed = len(segments)
                    locations = (tuple(chain_sites(graph.components[failed].edges))
                                 if failed < len(graph.components) else sites)
                    flag(identifier, str(exc), locations=locations)
                    continue
                choices = [pool[0] if len(pool) == 1 else None for pool in verified]
                if review_cut is not None:
                    if None not in choices or review_cut not in verified[choices.index(None)]:
                        flag(identifier, "所选切法与当前待确认段不符，请刷新后核对。")
                        continue
                    index = choices.index(None)
                    verified = _alternatives([cuts for cuts in complete if cuts[index] == review_cut])
                    choices = [pool[0] if len(pool) == 1 else None for pool in verified]
                updated = _assemble_segments(ordinary, segments, choices)
                if None in choices:
                    index = choices.index(None)
                    segment = segments[index]
                    if review_cut is not None:
                        partial[identifier] = updated
                    flag(identifier, "本段有多种可回拼切法，请确认变量归属。",
                         segment.original, verified[index], segment.sites, more_segments=choices.count(None) > 1)
                elif verifies(updated):
                    assignments[identifier] = updated
                else:
                    flag(identifier, "整条回拼不一致，已保留原片段。")
                continue
            if linked:
                if (not linked.keys() < site_set or sites[0] not in linked
                        or any(edge.far_site in linked and edge.near_site not in linked for edge in edges)):
                    flag(identifier, "已有相连变量取值未能回拼，请核对原片段及连接端点。")
                    continue
                if any(not {c.near_site, c.far_site} <= linked.keys() for c in graph.closures):
                    flag(identifier, "已有部分变量取值，闭环的两个连接端点仍待核对。")
                    continue
                starting_values = tuple(linked.get(site, "") for site in sites)
                boundary_sites = dict.fromkeys(edge.near_site for edge in edges
                                               if edge.near_site in linked and edge.far_site not in linked)
                original = ".".join(linked[site] for site in boundary_sites)
                unchanged = ordinary
            else:
                attached = [(index, fragment) for index, part in enumerate(ordinary)
                            if (fragment := molecule(part)) is not None
                            and any(not atom.GetAtomicNum() and atom.GetAtomMapNum() == edges[0].anchor
                                    for atom in fragment.GetAtoms())]
                if len(attached) != 1:
                    flag(identifier, "找不到唯一的相连变量起始片段。")
                    continue
                (index, fragment), = attached
                original = Chem.MolToSmiles(fragment)
                starting_values = (original, *("" for _ in edges))
                unchanged = ordinary[:index] + ordinary[index + 1:]

            def verified_cuts(options):
                result = {}
                for option in options:
                    terms = [*unchanged, *(f"{site}={value}" for site, value in zip(sites, option, strict=True))]
                    if verifies(terms):
                        result[option] = terms
                return result

            context.update(original=original)
            open_cycle = bool(graph.closures and not linked)
            options, reason = candidates(starting_values, graph, open_cycle=open_cycle)
            verified = verified_cuts(options)
            if not verified and not reason:
                options, reason = candidates(starting_values, graph, terminal_hydrogen=True, open_cycle=open_cycle)
                verified = verified_cuts(options)
            if review_cut in verified:
                assignments[identifier] = verified[review_cut]
            elif review_cut is None and len(verified) == 1:
                assignments[identifier] = next(iter(verified.values()))
            else:
                flag(identifier, reason or ("存在多种可回拼的划分，请确认变量归属。" if verified
                                            else "未找到符合通式端点和键型且可回拼的切法。"),
                     original, verified)
    return {"assignments": assignments, "preserved": preserved, "total": len(group["assignments"]),
            **({"partial_assignments": partial} if partial else {}),
            **({"complete_choices":complete_choices} if complete_choices else {}),
            "pending_groups": [{"original": original, "sites": locations, "ids": ids, "cuts": cuts,
                                **({"code":code} if code else {}),
                                "reason": reason, **({"more_segments": True} if more else {})}
                               for (original, cuts, reason, locations, more, code), ids in pending.items()]}


def _split_attached(records, core, graph, name, initial, collect_choices):
    """Resolve one placement per row using the original linked drawing."""
    canonical = serialize_draft_mol(core)
    group = {"name": name, "core": canonical, "assignments": initial, "combinations": None}
    plan = (graph_split_plan(group, records, graph, collect_choices=collect_choices) if graph is not None
            else chain_split_plan(group, records, linked_r_chain(core), independent=collect_choices))
    pending = []
    for row in plan["pending_groups"]:
        for identifier in row["ids"]:
            item = {"id": identifier, "reason": row["reason"], "core": canonical, "fragments": initial[identifier]}
            if row.get("code"):
                item["code"] = row["code"]
            if identifier in plan.get("complete_choices", {}):
                item["candidate_groups"] = plan["complete_choices"][identifier]
            elif collect_choices and row["original"] and not row.get("more_segments"):
                from .candidates import linked_drawing_choices
                item["candidate_groups"], truncated = linked_drawing_choices(row, initial[identifier])
                if truncated:
                    item["candidates_truncated"] = True
            pending.append(item)
    group["assignments"] = plan["assignments"]
    return group, pending


def _competing_placements(row, core, graph, name, placements):
    """A cut on the truncated scaffold is not itself a complete drawing choice."""
    identifier = row["id"]
    options = []
    for placement in placements:
        group, pending = _split_attached([row], core, graph, name, {identifier:placement}, True)
        if identifier in group["assignments"]:
            options.append(group["assignments"][identifier])
        for item in pending:
            if item.get("code") in ("search_limited", "calculation_failed") or item.get("candidates_truncated"):
                return {"code":item.get("code", "search_limited"), "reason":item["reason"]}
            options.extend(item.get("candidate_groups", ()))
        if len(options) > MAX_GRAPH_STATES:
            return {"code":"search_limited", "reason":"骨架方向与切口组合达到搜索上限。"}
    return {"candidate_groups":options} if options else {}


def decompose_linked_graph(records, core, graph, name, selected_ids, *, collect_choices=False, search=None):
    """Find each attached fragment on the scaffold before splitting it."""
    from .candidates import drawing_assignments

    scaffold = serialize_draft_mol(cut_linked_r_sites(core, linked_r_layout(core)))
    base = decompose(records, scaffold, name=name, selected_ids=selected_ids,
                     collect_choices=collect_choices, search=search)
    initial = dict(drawing_assignments(base, records, scaffold, can_suggest=False))
    group, linked_pending = _split_attached(records, core, graph, name, initial, collect_choices)
    rows = {row["id"]:row for row in records}
    pending = []
    for item in base["pending"]:
        entry = {k:v for k,v in item.items() if k != "candidate_groups"}
        if collect_choices and item.get("candidate_groups") and not item.get("candidates_truncated"):
            entry.update(_competing_placements(rows[item["id"]], core, graph, name, item["candidate_groups"]))
        pending.append(entry)
    return {"groups": [group] if group["assignments"] else [], "pending": [*pending, *linked_pending]}


def internal_connections(core):
    """Index internal ports by the two named R sites and the joining bond."""
    return {(site, port["target"], port["bond_type"]): port["port"]
            for site, ports in linked_r_layout(core).items() for port in ports if port["atom_index"] is None}


def update_linked_graph(group, records, before, graph, claims):
    """Keep established variable connections when the edited graph adds new neighbors."""
    previous = internal_connections(molecule(before["core"]))
    current = internal_connections(molecule(group["core"]))
    if not previous.keys() <= current.keys():
        migrate_limits(before, group, claims, claims, records)
        return
    port_map = {port: current[key] for key, port in previous.items() if current[key] != port}
    apply_linked_edit(before, group, claims, records, port_map,
                      lambda draft, rows: graph_split_plan(draft, rows, graph))

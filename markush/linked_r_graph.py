from collections import Counter, defaultdict
from functools import lru_cache
from itertools import islice, product
from typing import NamedTuple

from rdkit import Chem, rdBase

from .chemistry import (
    atom_variable_count,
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
from .linked_r_batch import LinkedRForest, chain_sites, chain_split_plan, linked_r_chain, split_fragments
from .stage1_mutations import apply_linked_edit, migrate_limits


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


def graph_candidates(starting_values, graph, *, terminal_hydrogen=False, open_cycle=False):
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
                        return (), "候选开环位置过多，已达到搜索上限，请先核对变量边界。"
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
                        return (), "候选切法过多，已达到搜索上限，请先核对变量边界。"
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
            except ValueError:
                continue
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


def _verified_segments(ordinary, segments, verifies):
    """Find one complete witness, then vary one disjoint set of ports at a time."""
    pools = [segment.options for segment in segments]
    if sum(len(pool) - 1 for pool in pools) >= MAX_GRAPH_STATES:
        raise ValueError("独立变量段的候选过多，请先核对切分位置。")
    attempts = islice(product(*pools), MAX_GRAPH_STATES)
    witness = next((cuts for cuts in attempts if verifies(_assemble_segments(ordinary, segments, cuts))), None)
    if witness is None:
        raise ValueError("在搜索上限内未找到可整条回拼的切法，请核对所有连接段。")
    verified = []
    for index, pool in enumerate(pools):
        verified.append(tuple(cut for cut in pool if cut == witness[index] or verifies(
            _assemble_segments(ordinary, segments, (*witness[:index], cut, *witness[index + 1:])))))
    return verified


def graph_split_plan(group, records, graph, *, review_cut=None):
    edges = graph.edges
    sites = tuple(chain_sites(edges))
    site_set = set(sites)
    valid = {row["id"]: row["key"] for row in records if not row["problems"]}
    x_sites = atom_variable_count(group)
    assignments, pending = {}, defaultdict(list)
    partial = {}
    candidates = lru_cache(maxsize=256)(graph_candidates)
    preserved = 0
    if isinstance(graph, LinkedRForest):
        core = molecule(group["core"])
        layout = linked_r_layout(core)
        outer = linked_r_outer_bonds(core, layout)

    def flag(identifier, reason, original=None, cuts=(), locations=sites, *, more_segments=False):
        pending[original, tuple(cuts), reason, locations, more_segments].append(identifier)

    for identifier, parts in group["assignments"].items():
        if identifier not in valid:
            flag(identifier, "该编号的输入仍待确认。")
            continue

        def verifies(values):
            if len(values) > 100 or any(len(part) > 4000 for part in values):
                return False
            try:
                return rebuild(group["core"], values, x_sites=x_sites,
                               atom_choices=group.get("atom_choices")) == valid[identifier]
            except ValueError:
                return False

        try:
            linked, ordinary = split_linked_r_values(parts)
        except ValueError as exc:
            flag(identifier, str(exc))
            continue
        if linked and verifies(parts):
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
                verified = _verified_segments(ordinary, segments, verifies)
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
                choices[choices.index(None)] = review_cut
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
            "pending_groups": [{"original": original, "sites": locations, "ids": ids, "cuts": cuts,
                                "reason": reason, **({"more_segments": True} if more else {})}
                               for (original, cuts, reason, locations, more), ids in pending.items()]}


def decompose_linked_graph(records, core, graph, name, selected_ids, *, collect_choices=False):
    """Find the original attached fragment on the scaffold before splitting it."""
    scaffold = cut_linked_r_sites(core, linked_r_layout(core))
    base = decompose(records, serialize_draft_mol(scaffold), name=name, selected_ids=selected_ids,
                     collect_choices=collect_choices)
    canonical = serialize_draft_mol(core)
    initial = {identifier: parts for group in base["groups"] for identifier, parts in group["assignments"].items()}
    group = {"name": name, "core": canonical, "assignments": initial, "combinations": None}
    plan = (graph_split_plan(group, records, graph) if graph is not None
            else chain_split_plan(group, records, linked_r_chain(core), independent=collect_choices))
    # A split on the truncated scaffold is not itself a complete drawing choice.
    pending = [{k:v for k,v in item.items() if k != "candidate_groups"} for item in base["pending"]]
    for row in plan["pending_groups"]:
        for identifier in row["ids"]:
            item = {"id": identifier, "reason": row["reason"], "core": canonical, "fragments": initial[identifier]}
            if collect_choices and row["original"] and not row.get("more_segments"):
                from .stage1_candidates import MAX_ROW_CHOICES, linked_terms
                item["candidate_groups"] = linked_terms(row, initial[identifier])
                if sum(len(row.get(k, ())) for k in ("cuts","optional_bond_cuts","ring_hydrogen_cuts")) > MAX_ROW_CHOICES:
                    item["candidates_truncated"] = True
            pending.append(item)
    group["assignments"] = plan["assignments"]
    return {"groups": [group] if plan["assignments"] else [], "pending": pending}


def update_linked_graph(group, records, before, graph, claims):
    """Keep established variable connections when the edited graph adds new neighbors."""
    def internal_connections(core):
        layout = linked_r_layout(core)
        return {(site, port["target"], port["bond_type"]): port["port"]
                for site, ports in layout.items() for port in ports if port["atom_index"] is None}

    previous = internal_connections(molecule(before["core"]))
    current = internal_connections(molecule(group["core"]))
    if not previous.keys() <= current.keys():
        migrate_limits(before, group, claims, claims, records)
        return
    port_map = {port: current[key] for key, port in previous.items() if current[key] != port}
    apply_linked_edit(before, group, claims, records, port_map,
                      lambda draft, rows: graph_split_plan(draft, rows, graph))

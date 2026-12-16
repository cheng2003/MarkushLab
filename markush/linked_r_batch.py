import json
from collections import Counter, defaultdict
from contextlib import contextmanager
from functools import lru_cache
from time import monotonic
from typing import NamedTuple

import httpx
from rdkit import Chem, rdBase

from . import workbuddy_sdk
from .model_policy import deepseek_key
from .ai_preview import checkpoint, set_stage
from .stage1_mutations import apply_linked_edit, combo_key
from .term_semantics import CandidateSearchLimit, ChemicalExclusion, ReconstructionUncertain
from .chemistry import (
    atom_variable_count,
    core_site_labels,
    linked_r_layout,
    molecule,
    rebuild,
    ring_atom_systems,
    serialize_draft_mol,
    split_linked_r_values,
)

CHAIN_AI_JOB = "linked_chain_ai"
CHAIN_AI_SETTING = "auto-linked-chain-ai"
MAX_AI_GROUPS = 80
MAX_AI_CHARACTERS = 24000
# Total model budget, including the queue and any correction round. Local
# verification of returned selections always runs to completion unless cancelled.
INTERACTIVE_MODEL_SECONDS = 120
BACKGROUND_MODEL_SECONDS = 300


class SplitConnection(NamedTuple):
    near_site: str
    far_site: str
    anchor: int
    join: int
    bond_type: str


class LinkedRGraph(NamedTuple):
    edges: tuple[SplitConnection, ...]
    closures: tuple[SplitConnection, ...] = ()

    @property
    def closure(self):
        """First closure for callers displaying the original single-ring layout."""
        return self.closures[0] if self.closures else None


class LinkedRForest(NamedTuple):
    components: tuple[LinkedRGraph, ...]

    @property
    def edges(self):
        return tuple(edge for component in self.components for edge in component.edges)


class UnsupportedLinkedTopology(ValueError):
    """The layout can be drawn, but the automatic splitter cannot safely orient it."""


def _linked_r_components(core, *, strict=False):
    """Orient each independent variable network from its own scaffold attachment."""
    layout = linked_r_layout(core) if core is not None else {}
    anchors = [(site, port) for site, ports in layout.items() for port in ports if port["atom_index"] is not None]
    components, covered = [], set()
    for root, attachment in anchors:
        if root in covered:
            continue
        visited, edges, closures = _orient_component(layout, root, attachment["port"])
        if not edges:
            if strict:
                raise UnsupportedLinkedTopology("相连 R 位存在单独的多端点变量，暂不支持自动拆分，请核对连接位置。")
            return ()
        covered.update(visited)
        components.append((LinkedRGraph(tuple(edges), tuple(closures)),
                           sum(site in visited for site, _ in anchors)))
    if len(covered) != len(layout):
        if strict:
            raise UnsupportedLinkedTopology("相连 R 位缺少与母核相接的端点，请核对连接位置。")
        return ()
    return tuple(components)


def _orient_component(layout, site, anchor):
    visited = {site}
    edges, closures = [], []
    seen_ports = set()
    queue = [(site, anchor)]
    for site, anchor in queue:
        for join in layout[site]:
            port = join["port"]
            if port in seen_ports or join["atom_index"] is not None:
                continue
            seen_ports.add(port)
            next_site = join["target"]
            connection = SplitConnection(site, next_site, anchor, port, join["bond_type"])
            if next_site in visited:
                closures.append(connection)
                continue
            edges.append(connection)
            visited.add(next_site)
            queue.append((next_site, port))
    return visited, edges, closures


def _is_chain(graph, anchors):
    return (anchors == 1 and not graph.closures
            and len({edge.near_site for edge in graph.edges}) == len(graph.edges))


def linked_r_chain(core):
    components = _linked_r_components(core)
    return components[0][0].edges if len(components) == 1 and _is_chain(*components[0]) else ()


def linked_r_graph(core, *, strict=False):
    components = _linked_r_components(core, strict=strict)
    if len(components) > 1:
        return LinkedRForest(tuple(graph for graph, _ in components))
    if components and not _is_chain(*components[0]):
        return components[0][0]
    return None


def split_connection(core):
    if len(edges := linked_r_chain(core)) == 1:
        return edges[0]
    raise ValueError("批量拆分适用于从一个已有 R 位向外接一个新 R 位。")


def _cut_bond_pair(source, bond_idx, connection):
    """Cut a single bond on `source` and return (near_smiles, far_smiles) or None."""
    with rdBase.BlockLogs():
        cut = Chem.FragmentOnBonds(source, [bond_idx], dummyLabels=[(0, 0)])
        for atom in list(cut.GetAtoms())[source.GetNumAtoms():]:
            atom.SetAtomMapNum(connection.join)
        pieces = Chem.GetMolFrags(cut, asMols=True, sanitizeFrags=False)
        if len(pieces) != 2 or any(Chem.SanitizeMol(piece, catchErrors=True) for piece in pieces):
            return None
        near, far = pieces
        if not any(not atom.GetAtomicNum() and atom.GetAtomMapNum() == connection.anchor for atom in near.GetAtoms()):
            near, far = far, near
        return Chem.MolToSmiles(Chem.RemoveHs(near)), Chem.MolToSmiles(Chem.RemoveHs(far))


def hydrogen_cut_pairs(fragment, connection, atom_indices):
    if not atom_indices or connection.bond_type != "SINGLE":
        return
    explicit = Chem.AddHs(fragment, onlyOnAtoms=list(atom_indices))
    for index in atom_indices:
        for bond in explicit.GetAtomWithIdx(index).GetBonds():
            if bond.GetOtherAtomIdx(index) >= fragment.GetNumAtoms():
                pair = _cut_bond_pair(explicit, bond.GetIdx(), connection)
                if pair is not None:
                    yield pair


def _isotope_hydrogen(atom):
    return atom.GetAtomicNum() == 1 and atom.GetIsotope() != 0


def split_fragments(fragment, connection, *, allow_hydrogen=True):
    anchors = [atom for atom in fragment.GetAtoms() if not atom.GetAtomicNum()
               and atom.GetAtomMapNum() == connection.anchor and atom.GetDegree() == 1]
    if len(anchors) != 1 or len(Chem.GetMolFrags(fragment)) != 1:
        return {}
    # Explicit isotope labels are part of the input. A bond to D or T is
    # an ordinary candidate, distinct from adding an implicit terminal H.
    eligible = {atom.GetIdx() for atom in fragment.GetAtoms()
                if atom.GetAtomicNum() > 1 or _isotope_hydrogen(atom)}
    tagged = [(fragment, bond.GetIdx()) for bond in fragment.GetBonds()
              if not bond.IsInRing() and str(bond.GetBondType()) == connection.bond_type
              and bond.GetBeginAtomIdx() in eligible and bond.GetEndAtomIdx() in eligible]
    root = anchors[0].GetNeighbors()[0]
    if (not tagged and allow_hydrogen and fragment.GetNumHeavyAtoms() == 1
            and connection.bond_type == "SINGLE" and root.GetTotalNumHs()):
        # A one-atom substituent can keep that atom and place H at the new variable.
        explicit = Chem.AddHs(fragment, onlyOnAtoms=[root.GetIdx()])
        for bond in explicit.GetAtomWithIdx(root.GetIdx()).GetBonds():
            if bond.GetOtherAtomIdx(root.GetIdx()) >= fragment.GetNumAtoms():
                tagged.append((explicit, bond.GetIdx()))
                break

    options = defaultdict(set)
    for source, index in tagged:
        pair = _cut_bond_pair(source, index, connection)
        if pair is None:
            continue
        near_smiles, far_smiles = pair
        options[near_smiles].add(far_smiles)
    return options


def _acyclic_functional_groups(mol, anchor_idx, bond_type):
    """Group atoms of a purely acyclic substituent into chemical functional-group units."""
    heavy = [atom.GetIdx() for atom in mol.GetAtoms() if atom.GetIdx() != anchor_idx and atom.GetAtomicNum() > 1]
    if not heavy:
        return {}, {}
    heavy_set = set(heavy)

    # Identify functional cores: atom with double/triple bond to terminal O/N/S, or halogen-bearing C.
    group_of = {}
    groups = {}
    gid = 0
    for idx in heavy:
        atom = mol.GetAtomWithIdx(idx)
        terminals = []
        for bond in atom.GetBonds():
            nb = bond.GetOtherAtom(atom)
            nb_idx = nb.GetIdx()
            if nb_idx not in heavy_set:
                continue
            nb_deg = sum(1 for b in nb.GetBonds() if b.GetOtherAtomIdx(nb_idx) in heavy_set)
            if nb_deg == 1 and (
                bond.GetBondType() in (Chem.BondType.DOUBLE, Chem.BondType.TRIPLE)
                or nb.GetAtomicNum() in (9, 17, 35, 53)
            ):
                terminals.append(nb_idx)
        if terminals:
            members = {idx, *terminals}
            if not any(m in group_of for m in members):
                groups[gid] = {"kind": "func", "atoms": members}
                for m in members:
                    group_of[m] = gid
                gid += 1

    # Remaining heteroatoms become individual linker/group units; contiguous remaining carbons group together
    # unless the whole molecule is a pure carbon chain (then keep individual atoms so 2+ carbons can split).
    remaining = [idx for idx in heavy if idx not in group_of]
    all_carbon = len(groups) == 0 and all(mol.GetAtomWithIdx(idx).GetAtomicNum() == 6 for idx in remaining)
    for idx in remaining:
        if idx in group_of:
            continue
        atom = mol.GetAtomWithIdx(idx)
        if all_carbon or atom.GetAtomicNum() != 6:
            groups[gid] = {"kind": "linker" if atom.GetAtomicNum() != 6 else "alkyl", "atoms": {idx}}
            group_of[idx] = gid
            gid += 1
        else:
            comp = set()
            stack = [idx]
            while stack:
                cur = stack.pop()
                if cur in comp or cur in group_of:
                    continue
                if mol.GetAtomWithIdx(cur).GetAtomicNum() != 6:
                    continue
                comp.add(cur)
                for nb in mol.GetAtomWithIdx(cur).GetNeighbors():
                    nb_idx = nb.GetIdx()
                    if nb_idx in heavy_set and nb_idx not in group_of and nb_idx not in comp:
                        stack.append(nb_idx)
            groups[gid] = {"kind": "alkyl", "atoms": comp}
            for m in comp:
                group_of[m] = gid
            gid += 1
    return groups, group_of


def segment_fragment_units(fragment, connection):
    """Segment a substituent outward from `connection.anchor` into ordered chemical building-block units.

    Returns a dict:
      - unit_count: number of main-axis chemical units (>= 1)
      - unit_kinds: list[str] ('ring' | 'acyclic' | 'func' | 'linker' | 'alkyl' | 'atom')
      - cuts: list[dict] for each boundary between unit i and unit i+1:
              {"index": i (1-based), "near": near_smiles, "far": far_smiles,
               "left_kind": ..., "right_kind": ..., "after_ring": bool, "before_ring": bool}
    """
    anchors = [atom for atom in fragment.GetAtoms() if not atom.GetAtomicNum()
               and atom.GetAtomMapNum() == connection.anchor and atom.GetDegree() == 1]
    if len(anchors) != 1 or len(Chem.GetMolFrags(fragment)) != 1:
        return {"unit_count": 0, "unit_kinds": [], "cuts": []}
    anchor = anchors[0]
    anchor_idx = anchor.GetIdx()
    root = anchor.GetNeighbors()[0]
    root_idx = root.GetIdx()

    # Never let the position strategy replace an explicit isotope with an
    # ordinary H or decide between two distinct labeled hydrogens.
    if fragment.GetNumHeavyAtoms() == 1:
        options = split_fragments(fragment, connection)
        pairs = [(near, far) for near, distal in options.items() for far in distal]
        if len(pairs) == 1:
            near, far = pairs[0]
            return {
                "unit_count": 2,
                "unit_kinds": ["atom", "hydrogen"],
                "cuts": [{
                    "index": 1, "near": near, "far": far,
                    "left_kind": "atom", "right_kind": "hydrogen",
                    "after_ring": False, "before_ring": False, "is_hydrogen": True,
                }],
            }
        return {"unit_count": 1, "unit_kinds": ["atom"], "cuts": []}

    systems = ring_atom_systems(fragment)
    if systems:
        nodes = {}
        node_of = {}
        nid = 0
        for system in systems:
            nodes[nid] = {"kind": "ring", "atoms": set(system)}
            for idx in system:
                node_of[idx] = nid
            nid += 1
        adj = {a.GetIdx(): [] for a in fragment.GetAtoms() if a.GetIdx() != anchor_idx and a.GetAtomicNum() > 1}
        for bond in fragment.GetBonds():
            u, v = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
            if u in adj and v in adj:
                adj[u].append((v, bond))
                adj[v].append((u, bond))
        for idx in adj:
            if idx in node_of:
                continue
            comp = set()
            stack = [idx]
            while stack:
                cur = stack.pop()
                if cur in comp or cur in node_of:
                    continue
                comp.add(cur)
                for nb, _ in adj[cur]:
                    if nb not in node_of and nb not in comp:
                        stack.append(nb)
            nodes[nid] = {"kind": "acyclic", "atoms": comp}
            for atom_idx in comp:
                node_of[atom_idx] = nid
            nid += 1
    else:
        nodes, node_of = _acyclic_functional_groups(fragment, anchor_idx, connection.bond_type)

    if root_idx not in node_of:
        return {"unit_count": 1, "unit_kinds": ["atom"], "cuts": []}

    s_adj = {k: [] for k in nodes}
    for bond in fragment.GetBonds():
        u, v = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if u not in node_of or v not in node_of:
            continue
        nu, nv = node_of[u], node_of[v]
        if nu != nv and not bond.IsInRing() and str(bond.GetBondType()) == connection.bond_type:
            s_adj[nu].append((nv, bond.GetIdx()))
            s_adj[nv].append((nu, bond.GetIdx()))

    root_node = node_of[root_idx]
    parent = {root_node: (None, None)}
    order = [root_node]
    for cur in order:
        for nb, bidx in s_adj[cur]:
            if nb not in parent:
                parent[nb] = (cur, bidx)
                order.append(nb)

    weight = {n: len(nodes[n]["atoms"]) for n in nodes}
    for cur in reversed(order):
        par, _ = parent[cur]
        if par is not None:
            weight[par] += weight[cur]

    # Walk down the main outward axis (heaviest child at each step), skipping trivial 1-atom ring decorations
    # when multiple tiny substituents sit on a terminal ring (e.g. two =O on a cyclic sulfone ring).
    chain = []  # [(node_id, kind, exit_bond_idx)]
    cur = root_node
    while True:
        children = [(nb, bidx) for nb, bidx in s_adj[cur] if parent[nb][0] == cur]
        if not children:
            chain.append((cur, nodes[cur]["kind"], None))
            break
        best_nb, best_bidx = max(children, key=lambda item: (weight[item[0]], nodes[item[0]]["kind"] == "ring"))
        if (nodes[cur]["kind"] == "ring" and nodes[best_nb]["kind"] != "ring"
                and weight[best_nb] <= 1 and len(children) > 1):
            chain.append((cur, nodes[cur]["kind"], None))
            break
        chain.append((cur, nodes[cur]["kind"], best_bidx))
        cur = best_nb

    unit_kinds = [kind for _, kind, _ in chain]
    cuts = []
    for idx in range(len(chain) - 1):
        _, left_kind, bidx = chain[idx]
        _, right_kind, _ = chain[idx + 1]
        if bidx is None:
            continue
        pair = _cut_bond_pair(fragment, bidx, connection)
        if pair is None:
            continue
        cuts.append({
            "index": idx + 1,
            "near": pair[0],
            "far": pair[1],
            "left_kind": left_kind,
            "right_kind": right_kind,
            "after_ring": left_kind == "ring",
            "before_ring": right_kind == "ring",
            "is_hydrogen": False,
        })
    result = {"unit_count": len(chain), "unit_kinds": unit_kinds, "cuts": cuts}
    terminal, kind, _ = chain[-1]
    if kind == "ring" and unit_kinds.count("ring") == 1 and len(s_adj[terminal]) <= 1:
        result["terminal_first_ring_atoms"] = tuple(sorted(nodes[terminal]["atoms"]))
    return result


def _choose_cut_for_strategy(seg, strategy_id):
    """Return the cut at the requested boundary, if that boundary is available."""
    if strategy_id == "after_unit_1" or (strategy_id == "two_unit_exact" and seg["unit_count"] == 2):
        index = 1
    elif strategy_id == "after_first_ring" and "ring" in seg["unit_kinds"]:
        index = seg["unit_kinds"].index("ring") + 1
    elif strategy_id == "before_last_unit":
        index = seg["unit_count"] - 1
    else:
        return None
    return next((cut for cut in seg["cuts"] if cut["index"] == index), None)


def _prepare_unsplit_context(group, records):
    core_mol = molecule(group["core"])
    connection = split_connection(core_mol)
    site_names = core_site_labels(core_mol)
    near_label = site_names.get(int(connection.near_site[1:]), connection.near_site)
    far_label = site_names.get(int(connection.far_site[1:]), connection.far_site)
    valid = {item["id"]: item["key"] for item in records if not item["problems"]}
    originals, pending, preserved = {}, {}, []
    molecules_cache = {}
    segments_cache = {}

    for identifier, parts in group["assignments"].items():
        checkpoint()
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
            if text not in molecules_cache:
                molecules_cache[text] = molecule(text)
            fragment = molecules_cache[text]
            if fragment is not None and any(not atom.GetAtomicNum() and atom.GetAtomMapNum() == connection.anchor
                                            for atom in fragment.GetAtoms()):
                attached.append(index)
        if len(attached) != 1:
            pending[identifier] = f"找不到唯一的原 {near_label} 片段。"
            continue
        index, = attached
        original = ordinary[index]
        if original not in segments_cache:
            segments_cache[original] = segment_fragment_units(molecules_cache[original], connection)
        originals[identifier] = (ordinary[:index] + ordinary[index + 1:], original)

    return {
        "core_mol": core_mol,
        "connection": connection,
        "near_label": near_label,
        "far_label": far_label,
        "valid": valid,
        "originals": originals,
        "pending": pending,
        "preserved": preserved,
        "molecules": molecules_cache,
        "segments": segments_cache,
    }


def _cut_terms(ctx, ordinary, near_smiles, far_smiles):
    connection = ctx["connection"]
    return [*ordinary, f"{connection.near_site}={near_smiles}", f"{connection.far_site}={far_smiles}"]


def _verify_cut_assignment(group, ctx, identifier, ordinary, near_smiles, far_smiles):
    checkpoint()
    parts = _cut_terms(ctx, ordinary, near_smiles, far_smiles)
    if len(parts) > 100 or any(len(part) > 4000 for part in parts):
        return None, "拆分后的片段或组合超出草稿支持长度。"
    try:
        rebuilt = rebuild(group["core"], parts, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
    except ValueError as exc:
        return None, str(exc)
    if rebuilt != ctx["valid"][identifier]:
        return None, "拆分后未能拼回原分子。"
    return parts, None


def _ring_hydrogen_cuts(fragment, connection, segment=None):
    if segment is None:
        segment = segment_fragment_units(fragment, connection)
    return set(hydrogen_cut_pairs(fragment, connection, segment.get("terminal_first_ring_atoms", ())))


def _group_pending_cuts(ctx, pending, *, group=None):
    grouped = defaultdict(list)
    for identifier, reason in pending.items():
        _, original = ctx["originals"].get(identifier, (None, None))
        grouped[original, reason].append(identifier)

    groups = []
    for (original, reason), identifiers in grouped.items():
        options = split_fragments(ctx["molecules"][original], ctx["connection"]) if original else {}
        cuts = [{"near": near, "far": far} for near in sorted(options) for far in sorted(options[near])]
        if group is not None and original:
            ring_cuts = _ring_hydrogen_cuts(ctx["molecules"][original], ctx["connection"], ctx["segments"][original])
            for near, far in sorted(ring_cuts):
                if all(_verify_cut_assignment(group, ctx, identifier, ctx["originals"][identifier][0], near, far)[1]
                       is None for identifier in identifiers):
                    cuts.append({"near": near, "far": far, "kind": "ring_hydrogen"})
        groups.append({"original": original, "reason": reason, "ids": identifiers, "cuts": cuts})
    return groups


def apply_review_cut(group, records, cut):
    ctx = _prepare_unsplit_context(group, records)
    near, far = cut
    assignments = {}
    pending = dict(ctx["pending"])
    candidates = {}
    for identifier, (ordinary, original) in ctx["originals"].items():
        if original not in candidates:
            regular = split_fragments(ctx["molecules"][original], ctx["connection"])
            candidates[original] = far in regular.get(near, ()) or (near, far) in _ring_hydrogen_cuts(
                ctx["molecules"][original], ctx["connection"], ctx["segments"][original])
        if not candidates[original]:
            pending[identifier] = "原片段没有所选切口。"
            continue
        parts, error = _verify_cut_assignment(group, ctx, identifier, ordinary, near, far)
        if error:
            pending[identifier] = error
        else:
            assignments[identifier] = parts
    return {"assignments": assignments, "pending_groups": _group_pending_cuts(ctx, pending, group=group)}


def _evaluate_position_strategies(group, ctx, *, verified_options=None):
    near_label, far_label = ctx["near_label"], ctx["far_label"]
    unit_stats = {"two_unit": 0, "multi_unit": 0, "single_unit": 0}
    has_ring_outward = False
    has_multi_ring = False
    for _, original in ctx["originals"].values():
        seg = ctx["segments"][original]
        if seg["unit_count"] == 2:
            unit_stats["two_unit"] += 1
        elif seg["unit_count"] >= 3:
            unit_stats["multi_unit"] += 1
        else:
            unit_stats["single_unit"] += 1
        if any(cut["after_ring"] for cut in seg["cuts"]):
            has_ring_outward = True
        if sum(1 for k in seg["unit_kinds"] if k == "ring") >= 2:
            has_multi_ring = True

    if not ctx["originals"]:
        return [], unit_stats

    candidate_specs = []
    if unit_stats["multi_unit"] == 0 and unit_stats["two_unit"] > 0:
        candidate_specs.append((
            "two_unit_exact",
            f"按两段基团对应（第 1 段归 {near_label}，第 2 段归 {far_label}）",
            f"保留靠近骨架的基团段作为 {near_label}，其余部分作为 {far_label}。请核对这个切分位置。",
        ))
    else:
        if has_ring_outward:
            candidate_specs.append((
                "after_first_ring",
                f"切在第 1 个环系后（{near_label} 含连接基+首环，{far_label} 为环外基团）",
                f"按位置切在第 1 个环系外侧：不同连接基和不同核心环都会汇总到 {near_label}，外侧磺酰基/酰基/支链汇总到 {far_label}。",
            ))
        candidate_specs.append((
            "after_unit_1",
            f"切在第 1 个基团段后（{near_label} 为骨架连接段，{far_label} 为其余外侧部分）",
            f"按位置切在贴近骨架的第 1 个基团段后：同一位置的不同连接基（如 -NH-、-O-、-CH2-）都会汇总到 {near_label}。",
        ))
        if has_multi_ring or unit_stats["multi_unit"] > 0:
            candidate_specs.append((
                "before_last_unit",
                f"切在最后一个基团段前（{far_label} 为末端基团，前段归 {near_label}）",
                f"{far_label} 汇总最后一个基团段，{near_label} 汇总前面的连接基和环系。",
            ))

    strategies = []
    seen_signatures = set()
    for strat_id, title, description in candidate_specs:
        selected = {}
        near_counts = Counter()
        far_counts = Counter()
        matched = 0
        two_unit_auto = 0
        multi_unit_count = 0
        signature_pairs = []

        for identifier, (ordinary, original) in ctx["originals"].items():
            seg = ctx["segments"][original]
            cut = _choose_cut_for_strategy(seg, strat_id)
            if cut is None:
                continue
            if verified_options is None:
                _, err = _verify_cut_assignment(group, ctx, identifier, ordinary, cut["near"], cut["far"])
                if err is not None:
                    continue
            else:
                parts = _cut_terms(ctx, ordinary, cut["near"], cut["far"])
                option = verified_options.get((identifier, combo_key(parts)))
                if option is None:
                    continue
                selected[identifier] = option
            matched += 1
            near_counts[cut["near"]] += 1
            far_counts[cut["far"]] += 1
            signature_pairs.append((identifier, cut["near"], cut["far"]))
            if seg["unit_count"] == 2:
                two_unit_auto += 1
            elif seg["unit_count"] >= 3:
                multi_unit_count += 1

        if not matched:
            continue
        signature = tuple(sorted(signature_pairs))
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        strategies.append({
            "id": strat_id,
            "title": title,
            "description": description,
            "matching": matched,
            **({"options_by_id":selected} if verified_options is not None else {}),
            "unique_near_count": len(near_counts),
            "unique_far_count": len(far_counts),
            "sample_near": [smi for smi, _ in near_counts.most_common(5)],
            "sample_far": [smi for smi, _ in far_counts.most_common(5)],
            "two_unit_auto": two_unit_auto,
            "multi_unit_count": multi_unit_count,
        })

    # Prefer highest coverage, then balanced grouping (avoiding trivial single-atom only if after_first_ring has same coverage).
    strategies.sort(key=lambda item: (
        -item["matching"],
        0 if item["id"] == "after_first_ring" else (1 if item["id"] == "two_unit_exact" else 2),
    ))
    return strategies, unit_stats


def position_choices(group, records, *, verified_options=None):
    """Options are suggestions. No ordering implies the user's preferred split."""
    ctx = _prepare_unsplit_context(group, records)
    return _evaluate_position_strategies(group, ctx, verified_options=verified_options)[0] if ctx["originals"] else []


def apply_position_split(group, records, strategy_id):
    """Apply a verified position-based split strategy across all remaining unsplit assignments."""
    ctx = _prepare_unsplit_context(group, records)
    assignments = {}
    pending = dict(ctx["pending"])
    near_set, far_set = set(), set()
    two_unit_auto = 0
    multi_unit_count = 0

    for identifier, (ordinary, original) in ctx["originals"].items():
        seg = ctx["segments"][original]
        cut = _choose_cut_for_strategy(seg, strategy_id)
        if cut is None:
            pending[identifier] = (
                "首环后未找到可切的重原子键，请核对环上连接位置。"
                if strategy_id == "after_first_ring" and seg.get("terminal_first_ring_atoms")
                else "该分子原片段无法按当前位置拆分为两段。"
            )
            continue
        parts, err = _verify_cut_assignment(group, ctx, identifier, ordinary, cut["near"], cut["far"])
        if err is not None:
            pending[identifier] = err
            continue
        assignments[identifier] = parts
        near_set.add(cut["near"])
        far_set.add(cut["far"])
        if seg["unit_count"] == 2:
            two_unit_auto += 1
        elif seg["unit_count"] >= 3:
            multi_unit_count += 1

    return {
        "assignments": assignments,
        "preserved": len(ctx["preserved"]),
        "pending": [{"id": identifier, "reason": reason} for identifier, reason in pending.items()],
        "pending_groups": _group_pending_cuts(ctx, pending, group=group if strategy_id == "after_first_ring" else None),
        "stats": {
            "two_unit": two_unit_auto,
            "multi_unit": multi_unit_count,
            "unique_near": len(near_set),
            "unique_far": len(far_set),
        },
    }


def _direct_deepseek_key():
    # A missing SDK dependency or an unsuccessful request must never redirect
    # the user's input to a different provider.
    return "" if workbuddy_sdk.api_keys() else deepseek_key()


def _ai_model_available():
    return workbuddy_sdk.available() or bool(_direct_deepseek_key())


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
    if workbuddy_sdk.available():
        try:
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
        set_stage("waiting_external")
        try:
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
            "exception_ai_available": workbuddy_sdk.available(),
            "options": [{**item, "other_sites": sorted(item["other_sites"])} for item in ordered],
            "preserved": len(preserved),
            "total": total,
            "remaining": remaining,
            "pending_groups": _group_pending_cuts(ctx, pending_review) if remaining else [],
        }

    if retained_fragment not in options:
        raise ValueError("当前草稿没有这个拆法，请重新查找。")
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
            rebuilt = rebuild(group["core"], parts, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
        except ValueError as exc:
            pending[identifier] = str(exc)
            continue
        if rebuilt != valid[identifier]:
            pending[identifier] = "拆分后未能拼回原分子。"
            continue
        assignments[identifier] = parts
    return {"assignments": assignments, "preserved": len(preserved),
            "pending": [{"id": identifier, "reason": reason} for identifier, reason in pending.items()]}


def remerge_linked_r_assignments(group):
    """Merge already-split near/far linked R values back into single near-site fragments."""
    connection = split_connection(molecule(group["core"]))
    params = Chem.MolzipParams()
    params.label = Chem.MolzipLabel.AtomMapNumber
    merged = {}
    for identifier, parts in group["assignments"].items():
        checkpoint()
        try:
            values, ordinary = split_linked_r_values(parts)
        except ValueError:
            merged[identifier] = list(parts)
            continue
        if connection.near_site not in values or connection.far_site not in values:
            merged[identifier] = list(parts)
            continue
        near = molecule(values[connection.near_site])
        far = molecule(values[connection.far_site])
        if near is None or far is None:
            merged[identifier] = list(parts)
            continue
        with rdBase.BlockLogs():
            joined = Chem.molzip(near, far, params)
            if joined is None or Chem.SanitizeMol(joined, catchErrors=True):
                merged[identifier] = list(parts)
                continue
            joined = Chem.RemoveHs(joined)
            Chem.AssignStereochemistry(joined, cleanIt=True, force=True)
            smiles = Chem.MolToSmiles(joined, isomericSmiles=True, canonical=True)
        merged[identifier] = [*ordinary, smiles]
    return merged


def chain_sites(edges):
    return list(dict.fromkeys(site for edge in edges for site in (edge.near_site, edge.far_site)))


def skip_linker(fragment, edge):
    if edge.bond_type != "SINGLE":
        return None
    anchor = next((atom for atom in fragment.GetAtoms()
                   if not atom.GetAtomicNum() and atom.GetAtomMapNum() == edge.anchor), None)
    if (anchor is None or anchor.GetDegree() != 1 or anchor.GetNeighbors()[0].GetAtomicNum() <= 1
            or anchor.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE):
        return None
    tail = Chem.Mol(fragment)
    tail.GetAtomWithIdx(anchor.GetIdx()).SetAtomMapNum(edge.join)
    return f"[*:{edge.anchor}]-[*:{edge.join}]", Chem.MolToSmiles(tail)


def chain_candidates(original, edges, *, terminal_hydrogen=False, optional_bond=False):
    """Enumerate successive cuts rooted at the incoming port, keeping each ring intact."""
    budget = 256
    stack = [((), original, False)]
    candidates = []
    while stack:
        prefix, tail, used_optional = stack.pop()
        if len(prefix) == len(edges):
            if used_optional == optional_bond:
                candidates.append((*prefix, tail))
            continue
        fragment = molecule(tail)
        remaining = len(edges) - len(prefix)
        minimum = 1 if optional_bond else remaining + int(not terminal_hydrogen)
        if fragment is None:
            continue
        # At most one explicit hydrogen can occupy the terminal position.
        heavy = fragment.GetNumHeavyAtoms()
        if heavy < minimum and (heavy + 1 < minimum or not any(_isotope_hydrogen(a) for a in fragment.GetAtoms())):
            continue
        edge = edges[len(prefix)]
        options = split_fragments(fragment, edge, allow_hydrogen=terminal_hydrogen and remaining == 1)
        next_cuts = [(near, far, used_optional) for near in sorted(options) for far in sorted(options[near])]
        if optional_bond and (skipped := skip_linker(fragment, edge)):
            next_cuts.append((*skipped, True))
        budget -= len(next_cuts)
        if budget < 0:
            return (), "可能的切口过多，请先核对该类结构的切分位置。"
        stack.extend(((*prefix, near), far, optional) for near, far, optional in next_cuts)
    return sorted(set(candidates)), ""


@lru_cache(maxsize=256)
def terminal_hydrogen_paths(original, edges):
    """Find partial cuts that leave an intact ring at the last connection."""
    if not original or len(edges) < 2 or edges[-1].bond_type != "SINGLE":
        return ()
    partial, _ = chain_candidates(original, edges[:-1])
    paths = []
    for *prefix, terminal in partial:
        fragment = molecule(terminal)
        atoms = tuple(atom.GetIdx() + 1 for atom in fragment.GetAtoms()
                      if atom.IsInRing() and atom.GetAtomicNum() > 1 and atom.GetTotalNumHs())
        if atoms:
            paths.append((tuple(prefix), terminal, atoms))
            if len(paths) > 12:
                return ()
    return tuple(paths)


def pending_terminal_hydrogen_paths(pending, edges):
    remaining = len(pending["sites"]) - 1
    if remaining < 2 or pending["cuts"]:
        return ()
    return terminal_hydrogen_paths(pending["original"], edges[-remaining:])


def number_terminal_atoms(smiles):
    fragment = molecule(smiles)
    for atom in fragment.GetAtoms():
        if atom.GetAtomicNum() > 1:
            atom.SetAtomMapNum(atom.GetIdx() + 1)
    return Chem.MolToSmiles(fragment)


def execute_terminal_hydrogen_rule(paths, edge, rule):
    if not isinstance(rule, dict) or set(rule) != {"path", "atom"}:
        return None
    selection, number = rule["path"], rule["atom"]
    if type(selection) is not int or type(number) is not int or not 1 <= selection <= len(paths):
        return None
    prefix, terminal, atoms = paths[selection - 1]
    if number not in atoms:
        return None
    pairs = set(hydrogen_cut_pairs(molecule(terminal), edge, [number - 1]))
    if len(pairs) != 1:
        return None
    (pair,) = pairs
    return (*prefix, *pair)


def matches_before_chain_extension(current, previous, edges):
    old_mol = molecule(previous)
    if old_mol is None:
        return False
    old_edges = linked_r_chain(old_mol)
    if len(old_edges) >= len(edges):
        return False
    removed = {int(edge.far_site[1:]) for edge in edges[len(old_edges):]}
    trimmed = Chem.RWMol(molecule(current))
    indexes = [atom.GetIdx() for atom in trimmed.GetAtoms()
               if not atom.GetAtomicNum() and atom.GetAtomMapNum() in removed]
    for index in reversed(indexes):
        trimmed.RemoveAtom(index)
    return serialize_draft_mol(trimmed) == serialize_draft_mol(old_mol)


@lru_cache(maxsize=2048)
def _chain_value(smiles):
    part = molecule(smiles)
    if part is not None and (part.GetNumHeavyAtoms() or any(_isotope_hydrogen(a) for a in part.GetAtoms())):
        return Chem.MolToSmiles(part)
    return None


def chain_pattern(parts, sites):
    values, _ = split_linked_r_values(parts)
    return tuple(_chain_value(values[site]) for site in sites)


def _reference_matcher(references):
    """Intersect reference rows at every retained position, without enumerating gap subsets."""
    index = defaultdict(int)
    for number, pattern in enumerate(references):
        if all(pattern):
            for position, value in enumerate(pattern):
                index[position, value] |= 1 << number

    def supported(pattern):
        matches = None
        for position, value in enumerate(pattern):
            if value is None:  # A verified direct connection or terminal H.
                continue
            rows = index.get((position, value), 0)
            matches = rows if matches is None else matches & rows
            if not matches:
                return False
        return bool(matches)

    return supported


@contextmanager
def cut_review(identifier, flag):
    """One unresolved candidate revokes uniqueness for this row, not its neighbours."""
    context = {}
    try:
        yield context
    except CandidateSearchLimit as error:
        flag(identifier, str(error), code="search_limited", **context)
    except (ReconstructionUncertain, RuntimeError):
        flag(identifier, "切分候选核算发生异常，尚未核完本条归属。", code="calculation_failed", **context)


def verified_cut(group, parts, target, join):
    checkpoint()
    if len(parts) > 100 or any(len(part) > 4000 for part in parts):
        raise CandidateSearchLimit("候选片段超过长度或数量上限，请核对变量边界。")
    try:
        return join(group["core"], parts, x_sites=atom_variable_count(group),
                    atom_choices=group.get("atom_choices")) == target
    except ChemicalExclusion:
        return False
    except (RuntimeError, ValueError) as error:
        raise ReconstructionUncertain("切分候选未能核算。") from error


def chain_split_plan(group, records, edges, *, review_cut=None, terminal_rule=None, independent=False):
    """Apply only uniquely verified cuts, or one explicitly selected cut for a review group."""
    sites = chain_sites(edges)
    valid = {item["id"]: item["key"] for item in records if not item["problems"]}
    assignments, pending = {}, defaultdict(list)
    options_by_tail = lru_cache(maxsize=256)(chain_candidates)
    preserved = 0
    references, optional_rows = set(), []

    def verifies(parts, identifier):
        return identifier in valid and verified_cut(group, parts, valid[identifier], rebuild)

    def flag(identifier, reason, *, original=None, locations=(), cuts=(), ring=(), direct=(), code=None):
        pending[original, locations, tuple(cuts), tuple(ring), tuple(direct), reason, code].append(identifier)

    for identifier, parts in group["assignments"].items():
        checkpoint()
        with cut_review(identifier, flag) as context:
            try:
                values, ordinary = split_linked_r_values(parts)
            except ValueError as exc:
                flag(identifier, str(exc))
                continue
            if identifier not in valid:
                flag(identifier, "该编号的输入仍待确认。")
            elif values and set(values) == set(sites):
                if verifies(parts, identifier):
                    preserved += 1
                    references.add(chain_pattern(parts, sites))
                else:
                    flag(identifier, "当前取值未能拼回原分子，请核对已有片段。")
            else:
                if values and set(values) == set(sites[:len(values)]):
                    offset = len(values) - 1
                    tail = values[sites[offset]]
                    prefix = [*ordinary, *(f"{site}={values[site]}" for site in sites[:offset])]
                elif not values:
                    offset = 0
                    attached = [part for part in ordinary if (mol := molecule(part)) is not None
                                and any(not a.GetAtomicNum() and a.GetAtomMapNum() == edges[0].anchor for a in mol.GetAtoms())]
                    tail = attached[0] if len(attached) == 1 else None
                    prefix = [part for part in ordinary if part != tail]
                else:
                    tail = None
                fragment = molecule(tail)
                if fragment is None:
                    flag(identifier, "找不到完整且唯一的起始片段，请核对已有取值。")
                    continue
                tail = Chem.MolToSmiles(fragment)
                tail_sites = tuple(sites[offset:])
                tail_edges = edges[offset:]
                context.update(original=tail, locations=tail_sites)

                def verified_cuts(cuts):
                    verified = {}
                    for cut in cuts:
                        candidate = [*prefix, *(f"{site}={value}" for site, value in zip(tail_sites, cut, strict=True))]
                        if verifies(candidate, identifier):
                            verified[cut] = candidate
                    return verified

                if terminal_rule is not None:
                    paths = terminal_hydrogen_paths(tail, tail_edges)
                    cut = execute_terminal_hydrogen_rule(paths, tail_edges[-1], terminal_rule)
                    verified = verified_cuts((cut,)) if cut else {}
                    if cut in verified:
                        assignments[identifier] = verified[cut]
                    else:
                        flag(identifier, "建议的环上 H 位点无法用于该原片段或回拼失败。", original=tail, locations=tail_sites)
                    continue

                candidates, reason = options_by_tail(tail, tail_edges)
                verified = verified_cuts(candidates)
                fallback_h = False
                if not verified and not reason:
                    fallback, reason = options_by_tail(tail, tail_edges, terminal_hydrogen=True)
                    verified = verified_cuts(fallback)
                    fallback_h = True
                chosen = review_cut
                if chosen is None and len(verified) == 1 and not fallback_h:
                    chosen, = verified
                    references.add(chain_pattern(verified[chosen], sites))
                if chosen in verified:
                    assignments[identifier] = verified[chosen]
                    continue
                ring_hydrogen = {}
                if not verified and not reason and len(tail_sites) == 2:
                    # Keep the established prefix. Ring H positions always require explicit selection.
                    ring_hydrogen = verified_cuts(sorted(_ring_hydrogen_cuts(fragment, edges[offset])))
                if review_cut in ring_hydrogen:
                    assignments[identifier] = ring_hydrogen[review_cut]
                    continue
                direct_bonds = {}
                if not reason and (not verified or fallback_h or review_cut is not None):
                    candidates, optional_reason = options_by_tail(
                        tail, tail_edges, terminal_hydrogen=True, optional_bond=True)
                    direct_bonds = verified_cuts(candidates)
                    if review_cut in direct_bonds:
                        assignments[identifier] = direct_bonds[review_cut]
                        continue
                    reason = optional_reason
                if reason:
                    # chain_candidates emits a reason only on exhaustion of its state budget.
                    raise CandidateSearchLimit(reason)
                if (review_cut is None and not reason and not ring_hydrogen
                        and (direct_bonds or (fallback_h and verified))):
                    optional_rows.append((identifier, tail, tail_sites, verified, direct_bonds))
                    continue
                reason = reason or ("有多种可回拼的切法，请确认变量归属。" if verified else
                                    "保留前面的取值后，可核对末位取 H 的环上位置。" if ring_hydrogen else
                                    "候选可用单键代替相连变量，请确认对应位置。" if direct_bonds else
                                    "没有找到能按通式键型切开并完整回拼的切法。")
                flag(identifier, reason, original=tail, locations=tail_sites,
                     cuts=verified, ring=ring_hydrogen, direct=direct_bonds)

    # Only complete, independently verified rows can supply evidence. Do not
    # combine different molecules' fragments or learn from another fallback.
    # In a candidate catalog a peer may be excluded or withdrawn at any time.
    # Show all viable cuts, including terminal H versus direct on a two-site tail.
    supported = _reference_matcher(()) if independent else _reference_matcher(references)
    for identifier, tail, tail_sites, hydrogen, direct in optional_rows:
        matches = {cut: parts for cut, parts in direct.items() if supported(chain_pattern(parts, sites))}
        h_matches = [parts for parts in hydrogen.values() if supported(chain_pattern(parts, sites))]
        if len(matches) + len(h_matches) == 1:
            assignments[identifier] = h_matches[0] if h_matches else next(iter(matches.values()))
        elif not matches and len(hydrogen) == 1 and (not direct or (not independent and len(tail_sites) == 2)):
            # With just the final edge left, keep the existing atom at its
            # site. For a longer tail an internal single bond can instead
            # retain the terminal group, and a unique H cut proves neither.
            assignments[identifier] = next(iter(hydrogen.values()))
        else:
            reason = ("同批结构支持多种省略位置，请核对单键或末位 H 的归属。" if matches or h_matches else
                      "单键直连与末位取 H 都能回拼，请确认变量归属。" if hydrogen and direct else
                      "有多种可回拼的切法，请确认变量归属。" if hydrogen else
                      "候选可用单键代替相连变量，请确认对应位置。")
            flag(identifier, reason, original=tail, locations=tail_sites, cuts=hydrogen, direct=matches or direct)

    return {"assignments": assignments, "preserved": preserved, "total": len(group["assignments"]),
            "pending_groups": [
                {"original": original, "sites": locations, "cuts": cuts, "reason": reason, "ids": ids,
                 **({"code":code} if code else {}),
                 **({"ring_hydrogen_cuts": ring_cuts} if ring_cuts else {}),
                 **({"optional_bond_cuts": direct_cuts} if direct_cuts else {})}
                for (original, locations, cuts, ring_cuts, direct_cuts, reason, code), ids in pending.items()
            ]}


def chain_review_summary(group, records, edges, *, plan=None):
    if plan is None:
        plan = chain_split_plan(group, records, edges)
    pending_ids = set(plan["assignments"])
    choices = manual = 0
    for pending in plan["pending_groups"]:
        pending_ids.update(pending["ids"])
        if pending["cuts"] or pending.get("ring_hydrogen_cuts") or pending.get("optional_bond_cuts"):
            choices += len(pending["ids"])
        else:
            manual += len(pending["ids"])
    sites = chain_sites(edges)
    site_keys = set(sites)
    missing = set()
    for identifier in pending_ids:
        defined = {part.partition("=")[0] for part in group["assignments"][identifier]}
        missing.update(site_keys - defined)
    return {"pending": len(pending_ids), "choices": choices, "manual": manual,
            "ready": len(plan["assignments"]), "missing_sites": [site for site in sites if site in missing]}


@lru_cache(maxsize=2048)
def chain_cut_end(smiles, port, anchor=None):
    fragment = molecule(smiles)
    ends = [atom for atom in fragment.GetAtoms()
            if not atom.GetAtomicNum() and atom.GetAtomMapNum() == port and atom.GetDegree() == 1]
    if len(ends) != 1:
        return None
    end, = ends
    atom, = end.GetNeighbors()
    ring_position = "芳环" if atom.GetIsAromatic() else "环内" if atom.IsInRing() else "链上"
    environment = (atom.GetSymbol(), ring_position, str(atom.GetHybridization()))
    if anchor is None:
        return environment
    entrances = [marker.GetIdx() for marker in fragment.GetAtoms()
                 if not marker.GetAtomicNum() and marker.GetAtomMapNum() == anchor]
    if len(entrances) != 1:
        return None
    distance = len(Chem.GetShortestPath(fragment, entrances[0], end.GetIdx())) - 2
    return (*environment, distance) if distance > 0 else None


def cut_environments(cut, connections):
    return tuple((chain_cut_end(near, edge.join, edge.anchor), chain_cut_end(far, edge.join))
                 for edge, near, far in zip(connections, cut, cut[1:]))


def describe_cut_environments(environments):
    boundary = "、".join(f"{left[1]}{left[0]}到{right[1]}{right[0]}" for left, right in environments)
    distances = "、".join(str(left[3]) for left, _ in environments)
    return boundary, f"从各自连接端到切口，依次保留 {distances} 个原子。"


def summarize_applied_chain_cuts(previous, current, records, edges):
    pending = chain_split_plan(previous, records, edges)["pending_groups"]
    offset = {edge.near_site: index for index, edge in enumerate(edges)}
    families = {}
    for entry in pending:
        if len(entry["cuts"]) < 2:
            continue
        for identifier in entry["ids"]:
            parts = current["assignments"].get(identifier)
            if not parts:
                continue
            values, _ = split_linked_r_values(parts)
            cut = tuple(values.get(site) for site in entry["sites"])
            if cut not in entry["cuts"]:
                continue
            environments = cut_environments(cut, edges[offset[entry["sites"][0]]:])
            if not all(left and right for left, right in environments):
                continue
            key = (entry["sites"], environments)
            if key not in families:
                label, reason = describe_cut_environments(environments)
                families[key] = {"label": label, "reason": reason, "ids": [],
                                 "examples": [{"original": entry["original"], "sites": entry["sites"],
                                               "cut": cut, "ids": [identifier]}]}
            families[key]["ids"].append(identifier)
    return sorted(families.values(), key=lambda entry: -len(entry["ids"]))


def chain_cut_families(pending_groups, edges):
    """Collect uniquely located cuts with the same oriented bond environments."""
    offset = {edge.near_site: index for index, edge in enumerate(edges)}
    families = defaultdict(list)
    for entry in pending_groups:
        checkpoint()
        if len(entry["cuts"]) < 2:
            continue
        connections = edges[offset[entry["sites"][0]]:]
        candidates = defaultdict(list)
        for option, cut in enumerate(entry["cuts"], 1):
            environments = cut_environments(cut, connections)
            if all(left and right for left, right in environments):
                candidates[environments].append((option, cut))
        for environments, matches in candidates.items():
            if len(matches) == 1:
                (option, cut), = matches
                families[(entry["sites"], environments)].append(
                    {"original": entry["original"], "sites": entry["sites"], "ids": entry["ids"],
                     "option": option, "cut": cut})
    return sorted(families.items(), key=lambda item: -sum(len(row["ids"]) for row in item[1]))


def pending_ring_exceptions(group, records, edges):
    plan = apply_position_split(group, records, "after_first_ring")
    result = []
    for pending in plan["pending_groups"]:
        ring_cuts = [(cut["near"], cut["far"]) for cut in pending["cuts"] if cut.get("kind") == "ring_hydrogen"]
        if ring_cuts:
            result.append({**pending, "sites": chain_sites(edges), "ring_hydrogen_cuts": ring_cuts,
                           "cuts": [(cut["near"], cut["far"]) for cut in pending["cuts"]
                                    if cut.get("kind") != "ring_hydrogen"]})
    return result


def verify_reviewed_cut(group, records, edges, ids, cut, *, terminal_rule=None):
    subset = {identifier: group["assignments"][identifier] for identifier in ids}
    review_group = {**group, "assignments": subset}
    result = (apply_review_cut(review_group, records, cut) if len(edges) == 1
              else chain_split_plan(review_group, records, edges, review_cut=cut, terminal_rule=terminal_rule))
    return result["assignments"]


@lru_cache(maxsize=2048)
def fragment_with_port_signature(smiles):
    fragment = molecule(smiles)
    ports = []
    for atom in fragment.GetAtoms():
        port = atom.GetAtomMapNum() if not atom.GetAtomicNum() else 0
        if not atom.GetAtomicNum():
            ports.append(port)
        at_port = any(not neighbor.GetAtomicNum() for neighbor in atom.GetNeighbors())
        atom.SetProp("cut_signature", str((port, atom.GetIsotope(), atom.GetFormalCharge(),
                                          str(atom.GetHybridization()) if at_port else "",
                                          fragment.GetRingInfo().NumAtomRings(atom.GetIdx()))))
    return fragment, tuple(sorted(ports))


def exceptional_cut_matches(reference, target, kind):
    part = len(reference) - (2 if kind == "ring_hydrogen_cuts" else 1)
    if reference[:part] != target[:part] or reference[part + 1:] != target[part + 1:]:
        return False
    query, reference_ports = fragment_with_port_signature(reference[part])
    fragment, target_ports = fragment_with_port_signature(target[part])
    if reference_ports != target_ports:
        return False
    parameters = Chem.SubstructMatchParameters()
    parameters.useChirality = True
    parameters.atomProperties = ["cut_signature"]
    return fragment.HasSubstructMatch(query, parameters)


def preview_similar_chain_cuts(group, records, edges, reference_id, review_cut):
    """Reuse an explicit cut when the retained fragments and oriented cut agree."""
    if len(edges) == 1:
        group = {**group, "assignments": remerge_linked_r_assignments(group)}
        pending = pending_ring_exceptions(group, records, edges)
    else:
        pending = chain_split_plan(group, records, edges)["pending_groups"]
    source = next((entry for entry in pending if reference_id in entry["ids"]), None)
    kinds = ("ring_hydrogen_cuts", "optional_bond_cuts")
    kind = next((key for key in kinds if source and review_cut in source.get(key, ())), None)
    if not source or (not kind and (len(edges) == 1 or review_cut not in source["cuts"])):
        raise ValueError("请从当前待确认分组中选择需要复用的切法。")
    related = []
    if kind:
        for entry in pending:
            if entry is source or entry["sites"] != source["sites"]:
                continue
            matches = [cut for cut in entry.get(kind, ()) if exceptional_cut_matches(review_cut, cut, kind)]
            if len(matches) == 1:
                related.append({"original": entry["original"], "sites": entry["sites"],
                                "ids": entry["ids"], "cut": matches[0]})
    else:
        for _, members in chain_cut_families(pending, edges):
            if any(reference_id in member["ids"] and review_cut == member["cut"] for member in members):
                related = [member for member in members
                           if reference_id not in member["ids"] and member["cut"][:-1] == review_cut[:-1]]
                break

    assignments = verify_reviewed_cut(group, records, edges, source["ids"], review_cut)
    source_ids = list(assignments)
    similar_ids = []
    examples = []
    for entry in related:
        checked = verify_reviewed_cut(group, records, edges, entry["ids"], entry["cut"])
        assignments.update(checked)
        similar_ids.extend(checked)
        if checked and len(examples) < 4:
            examples.append({**entry, "ids": list(checked)})
    return {"assignments": assignments, "source_ids": source_ids, "similar_ids": similar_ids,
            "examples": examples, "kind": kind, "pending_count": sum(
                identifier not in assignments for entry in pending for identifier in entry["ids"]
            )}


def classify_chain_cuts(group, records, edges, instruction="", *, progress=None, background=False):
    set_stage("local")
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
            output, _ = workbuddy_sdk.complete(
                prompt, profile="standard", timeout=budget, deadline=monotonic() + budget, retries=0,
                priority=workbuddy_sdk.PRIORITY_BACKGROUND if background else workbuddy_sdk.PRIORITY_INTERACTIVE,
                on_wait=(lambda ahead: progress(f"排队等待 AI 通道（前方 {ahead} 个任务）")) if progress else None,
            )
            parsed = workbuddy_sdk.parse_json(output)
        except workbuddy_sdk.WorkBuddySDKError as exc:
            raise ValueError(str(exc)) from exc
        if not isinstance(parsed, dict) or not isinstance(parsed.get("classes"), list):
            raise ValueError("WorkBuddy 未返回可核对的类别，请重试。")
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
                    from .linked_r_graph import graph_split_plan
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
    if not workbuddy_sdk.available():
        raise ValueError("当前工作台尚未配置 WorkBuddy，仍可在分组中选择切法。")
    max_rounds = max(1, min(int(max_rounds), 3))
    single_edge = len(edges) == 1
    if graph is not None:
        from .linked_r_graph import graph_split_plan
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
            response, _ = workbuddy_sdk.complete(
                prompt, profile="standard", priority=workbuddy_sdk.PRIORITY_INTERACTIVE, retries=0,
                timeout=INTERACTIVE_MODEL_SECONDS, deadline=deadline,
            )
            parsed = workbuddy_sdk.parse_json(response)
        except workbuddy_sdk.WorkBuddySDKError as exc:
            if rounds_used == 1:
                raise ValueError(str(exc)) from exc
            break
        if not isinstance(parsed, dict):
            if rounds_used == 1:
                raise ValueError("WorkBuddy 未返回可核对的候选编号，请重新生成建议。")
            break
        selected = parsed.get("choices", {} if allow_new_rules and "rules" in parsed else None)
        rules = parsed.get("rules", {})
        if not isinstance(selected, dict) or not isinstance(rules, dict):
            if rounds_used == 1:
                raise ValueError("WorkBuddy 未返回可核对的候选或位点，请重新生成建议。")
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

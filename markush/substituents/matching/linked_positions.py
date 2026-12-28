"""Apply manual cuts and verify fragments against their original positions."""
from collections import Counter, defaultdict
from rdkit import Chem, rdBase
from markush.infrastructure.ai_preview import checkpoint
from markush.revisions.mutations import combo_key
from markush.chemistry import (
    atom_variable_count, core_site_labels, molecule, rebuild, ring_atom_systems, split_linked_r_values,
)
from .linked_topology import split_connection, cut_bond_pair, hydrogen_cut_pairs, split_fragments


def acyclic_functional_groups(mol, anchor_idx, bond_type):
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


def segment_fragment_units(fragment, connection, *, reject_ties=False):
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
        nodes, node_of = acyclic_functional_groups(fragment, anchor_idx, connection.bond_type)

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
    ambiguous_axis = False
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
        if reject_ties and len(children)>1:
            # Never let atom traversal order decide between distinct branches.
            tied = [bond for child,bond in children if weight[child]==weight[best_nb]
                    and (nodes[child]["kind"]=="ring") == (nodes[best_nb]["kind"]=="ring")]
            pairs = {cut_bond_pair(fragment, b, connection) for b in tied} if len(tied) > 1 else set()
            if None in pairs or len(pairs) > 1:
                # Earlier cuts are still uniquely defined. There is no
                # meaningful "last unit" beyond the fork.
                ambiguous_axis = True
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
        pair = cut_bond_pair(fragment, bidx, connection)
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
    if ambiguous_axis:
        result["ambiguous_axis"] = True
    terminal, kind, _ = chain[-1]
    if kind == "ring" and unit_kinds.count("ring") == 1 and len(s_adj[terminal]) <= 1:
        result["terminal_first_ring_atoms"] = tuple(sorted(nodes[terminal]["atoms"]))
    return result


def choose_cut_for_strategy(seg, strategy_id):
    """Return the cut at the requested boundary, if that boundary is available."""
    if seg.get("ambiguous_axis") and strategy_id in ("two_unit_exact", "before_last_unit"):
        return None
    if strategy_id == "after_unit_1" or (strategy_id == "two_unit_exact" and seg["unit_count"] == 2):
        index = 1
    elif strategy_id == "after_first_ring" and "ring" in seg["unit_kinds"]:
        index = seg["unit_kinds"].index("ring") + 1
    elif strategy_id == "before_last_unit":
        index = seg["unit_count"] - 1
    else:
        return None
    return next((cut for cut in seg["cuts"] if cut["index"] == index), None)


def prepare_unsplit_context(group, records):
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
            segments_cache[original] = segment_fragment_units(molecules_cache[original], connection, reject_ties=True)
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


def cut_terms(ctx, ordinary, near_smiles, far_smiles):
    connection = ctx["connection"]
    return [*ordinary, f"{connection.near_site}={near_smiles}", f"{connection.far_site}={far_smiles}"]


def verify_cut_assignment(group, ctx, identifier, ordinary, near_smiles, far_smiles):
    checkpoint()
    parts = cut_terms(ctx, ordinary, near_smiles, far_smiles)
    if len(parts) > 100 or any(len(part) > 4000 for part in parts):
        return None, "拆分后的片段或组合超出草稿支持长度。"
    try:
        rebuilt = rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                          atom_choices=group.get("atom_choices"), input_key=ctx["valid"][identifier])
    except ValueError as exc:
        return None, str(exc)
    if rebuilt != ctx["valid"][identifier]:
        return None, "拆分后未能拼回原分子。"
    return parts, None


def ring_hydrogen_cuts(fragment, connection, segment=None):
    if segment is None:
        segment = segment_fragment_units(fragment, connection)
    return set(hydrogen_cut_pairs(fragment, connection, segment.get("terminal_first_ring_atoms", ())))


def group_pending_cuts(ctx, pending, *, group=None):
    grouped = defaultdict(list)
    for identifier, reason in pending.items():
        _, original = ctx["originals"].get(identifier, (None, None))
        grouped[original, reason].append(identifier)

    groups = []
    for (original, reason), identifiers in grouped.items():
        options = split_fragments(ctx["molecules"][original], ctx["connection"]) if original else {}
        cuts = [{"near": near, "far": far} for near in sorted(options) for far in sorted(options[near])]
        if group is not None and original:
            ring_cuts = ring_hydrogen_cuts(ctx["molecules"][original], ctx["connection"], ctx["segments"][original])
            for near, far in sorted(ring_cuts):
                if all(verify_cut_assignment(group, ctx, identifier, ctx["originals"][identifier][0], near, far)[1]
                       is None for identifier in identifiers):
                    cuts.append({"near": near, "far": far, "kind": "ring_hydrogen"})
        groups.append({"original": original, "reason": reason, "ids": identifiers, "cuts": cuts})
    return groups


def apply_review_cut(group, records, cut):
    ctx = prepare_unsplit_context(group, records)
    near, far = cut
    assignments = {}
    pending = dict(ctx["pending"])
    candidates = {}
    for identifier, (ordinary, original) in ctx["originals"].items():
        if original not in candidates:
            regular = split_fragments(ctx["molecules"][original], ctx["connection"])
            candidates[original] = far in regular.get(near, ()) or (near, far) in ring_hydrogen_cuts(
                ctx["molecules"][original], ctx["connection"], ctx["segments"][original])
        if not candidates[original]:
            pending[identifier] = "原片段没有所选切口。"
            continue
        parts, error = verify_cut_assignment(group, ctx, identifier, ordinary, near, far)
        if error:
            pending[identifier] = error
        else:
            assignments[identifier] = parts
    return {"assignments": assignments, "pending_groups": group_pending_cuts(ctx, pending, group=group)}


def evaluate_position_strategies(group, ctx, *, verified_options=None):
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
            cut = choose_cut_for_strategy(seg, strat_id)
            if cut is None:
                continue
            if verified_options is None:
                _, err = verify_cut_assignment(group, ctx, identifier, ordinary, cut["near"], cut["far"])
                if err is not None:
                    continue
            else:
                parts = cut_terms(ctx, ordinary, cut["near"], cut["far"])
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
    ctx = prepare_unsplit_context(group, records)
    return evaluate_position_strategies(group, ctx, verified_options=verified_options)[0] if ctx["originals"] else []


def apply_position_split(group, records, strategy_id):
    """Apply a verified position-based split strategy across all remaining unsplit assignments."""
    ctx = prepare_unsplit_context(group, records)
    assignments = {}
    pending = dict(ctx["pending"])
    near_set, far_set = set(), set()
    two_unit_auto = 0
    multi_unit_count = 0

    for identifier, (ordinary, original) in ctx["originals"].items():
        seg = ctx["segments"][original]
        cut = choose_cut_for_strategy(seg, strategy_id)
        if cut is None:
            pending[identifier] = (
                "存在等重但切口不同的分支，请选择实际切口。" if seg.get("ambiguous_axis") else
                "首环后未找到可切的重原子键，请核对环上连接位置。"
                if strategy_id == "after_first_ring" and seg.get("terminal_first_ring_atoms")
                else "该分子原片段无法按当前位置拆分为两段。"
            )
            continue
        parts, err = verify_cut_assignment(group, ctx, identifier, ordinary, cut["near"], cut["far"])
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
        "pending_groups": group_pending_cuts(ctx, pending, group=group if strategy_id == "after_first_ring" else None),
        "stats": {
            "two_unit": two_unit_auto,
            "multi_unit": multi_unit_count,
            "unique_near": len(near_set),
            "unique_far": len(far_set),
        },
    }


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

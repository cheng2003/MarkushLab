import json
import os
from collections import Counter, defaultdict
from functools import lru_cache
from typing import NamedTuple

import httpx
from rdkit import Chem, rdBase

from . import workbuddy_sdk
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


class SplitConnection(NamedTuple):
    near_site: str
    far_site: str
    anchor: int
    join: int
    bond_type: str


def linked_r_chain(core):
    """Return the successive edges of a single chain attached at one scaffold position."""
    layout = linked_r_layout(core) if core is not None else {}
    anchors = [(site, port) for site, ports in layout.items() for port in ports if port["atom_index"] is not None]
    if len(anchors) != 1:
        return ()
    (site, attachment), = anchors
    anchor = attachment["port"]
    visited = {site}
    edges = []
    while len(joins := [port for port in layout[site] if port["port"] != anchor]) == 1:
        join, = joins
        next_site = join["target"]
        if next_site in visited:
            return ()
        edges.append(SplitConnection(site, next_site, anchor, join["port"], join["bond_type"]))
        visited.add(next_site)
        site, anchor = next_site, join["port"]
    return tuple(edges) if not joins and len(visited) == len(layout) else ()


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


def split_fragments(fragment, connection, *, allow_hydrogen=True):
    anchors = [atom for atom in fragment.GetAtoms() if not atom.GetAtomicNum()
               and atom.GetAtomMapNum() == connection.anchor and atom.GetDegree() == 1]
    if len(anchors) != 1 or len(Chem.GetMolFrags(fragment)) != 1:
        return {}
    tagged = [(fragment, bond.GetIdx()) for bond in fragment.GetBonds()
              if not bond.IsInRing() and str(bond.GetBondType()) == connection.bond_type
              and bond.GetBeginAtom().GetAtomicNum() > 1 and bond.GetEndAtom().GetAtomicNum() > 1]
    root = anchors[0].GetNeighbors()[0]
    if allow_hydrogen and fragment.GetNumHeavyAtoms() == 1 and connection.bond_type == "SINGLE" and root.GetTotalNumHs():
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

    # Single-heavy-atom fragment with optional H cut.
    if fragment.GetNumHeavyAtoms() == 1:
        if connection.bond_type == "SINGLE" and root.GetTotalNumHs():
            explicit = Chem.AddHs(fragment, onlyOnAtoms=[root_idx])
            for bond in explicit.GetAtomWithIdx(root_idx).GetBonds():
                if bond.GetOtherAtomIdx(root_idx) >= fragment.GetNumAtoms():
                    pair = _cut_bond_pair(explicit, bond.GetIdx(), connection)
                    if pair is not None:
                        return {
                            "unit_count": 2,
                            "unit_kinds": ["atom", "hydrogen"],
                            "cuts": [{
                                "index": 1, "near": pair[0], "far": pair[1],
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
    return {"unit_count": len(chain), "unit_kinds": unit_kinds, "cuts": cuts}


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


def _verify_cut_assignment(group, ctx, identifier, ordinary, near_smiles, far_smiles):
    connection = ctx["connection"]
    parts = [*ordinary, f"{connection.near_site}={near_smiles}", f"{connection.far_site}={far_smiles}"]
    if len(parts) > 100 or any(len(part) > 4000 for part in parts):
        return None, "拆分后的片段或组合超出草稿支持长度。"
    try:
        rebuilt = rebuild(group["core"], parts, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
    except ValueError as exc:
        return None, str(exc)
    if rebuilt != ctx["valid"][identifier]:
        return None, "拆分后未能拼回原分子。"
    return parts, None


def _group_pending_cuts(ctx, pending):
    grouped = defaultdict(list)
    for identifier, reason in pending.items():
        _, original = ctx["originals"].get(identifier, (None, None))
        grouped[original, reason].append(identifier)

    groups = []
    for (original, reason), identifiers in grouped.items():
        options = split_fragments(ctx["molecules"][original], ctx["connection"]) if original else {}
        cuts = [{"near": near, "far": far} for near in sorted(options) for far in sorted(options[near])]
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
            candidates[original] = split_fragments(ctx["molecules"][original], ctx["connection"])
        if far not in candidates[original].get(near, ()):
            pending[identifier] = "原片段没有所选切口。"
            continue
        parts, error = _verify_cut_assignment(group, ctx, identifier, ordinary, near, far)
        if error:
            pending[identifier] = error
        else:
            assignments[identifier] = parts
    return {"assignments": assignments, "pending_groups": _group_pending_cuts(ctx, pending)}


def _evaluate_position_strategies(group, ctx):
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
            f"自动按两段基团对应（第 1 段归 {near_label}，第 2 段归 {far_label}）",
            f"所有待拆分片段均由 2 个基团段组成，无需人工挑选，系统按化学键位置一一对应归入 {near_label} 和 {far_label}。",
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
            parts, err = _verify_cut_assignment(group, ctx, identifier, ordinary, cut["near"], cut["far"])
            if err is not None:
                continue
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
            pending[identifier] = "该分子原片段无法按当前位置拆分为两段。"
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
        "pending_groups": _group_pending_cuts(ctx, pending),
        "stats": {
            "two_unit": two_unit_auto,
            "multi_unit": multi_unit_count,
            "unique_near": len(near_set),
            "unique_far": len(far_set),
        },
    }


def _ai_model_available():
    return workbuddy_sdk.available() or bool(os.getenv("DEEPSEEK_API_KEY", "").strip())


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
        + "\n".join(lines[:80])
        + '\n\nReturn JSON only: {"choices": {"F1": 1, ...}, "summary": "一句中文总结拆分逻辑"}'
    )

    if workbuddy_sdk.available():
        try:
            text, _ = workbuddy_sdk.complete(prompt, timeout=240, priority=workbuddy_sdk.PRIORITY_INTERACTIVE)
            parsed = workbuddy_sdk.parse_json(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("choices"), dict):
                return parsed["choices"], str(parsed.get("summary") or ""), "workbuddy"
        except workbuddy_sdk.WorkBuddySDKError:
            pass

    deepseek_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if deepseek_key:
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
    ctx = _prepare_unsplit_context(group, records)
    assignments = {}
    pending = dict(ctx["pending"])
    near_set, far_set = set(), set()
    two_unit_auto = 0
    multi_unit_count = 0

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
        choices, ai_summary, ai_source = _call_ai_for_multi_unit_cuts(
            unique_multi, ctx["near_label"], ctx["far_label"], instruction,
        )
        fallback_strategy, fallback_summary = _local_consensus_strategy(instruction, unique_multi)
        summary = ai_summary or fallback_summary

        for original, info in multi_groups.items():
            key = info["key"]
            seg = ctx["segments"][original]
            chosen_cut = None
            if choices and key in choices:
                try:
                    wanted_idx = int(choices[key])
                    chosen_cut = next((c for c in info["cuts"] if c["index"] == wanted_idx), None)
                except (TypeError, ValueError):
                    chosen_cut = None
            if chosen_cut is None:
                chosen_cut = _choose_cut_for_strategy(seg, fallback_strategy) or info["cuts"][0]

            for identifier, ordinary in info["members"]:
                parts, err = _verify_cut_assignment(group, ctx, identifier, ordinary, chosen_cut["near"], chosen_cut["far"])
                if err is not None:
                    pending[identifier] = err
                    continue
                assignments[identifier] = parts
                near_set.add(chosen_cut["near"])
                far_set.add(chosen_cut["far"])
                multi_unit_count += 1

    return {
        "assignments": assignments,
        "preserved": len(ctx["preserved"]),
        "pending": [{"id": identifier, "reason": reason} for identifier, reason in pending.items()],
        "ai_source": ai_source,
        "summary": summary,
        "stats": {
            "two_unit": two_unit_auto,
            "multi_unit": multi_unit_count,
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
    return [edges[0].near_site, *(edge.far_site for edge in edges)]


def chain_candidates(original, edges, *, terminal_hydrogen=False):
    """Enumerate successive cuts rooted at the incoming port, keeping each ring intact."""
    budget = 256
    stack = [((), original)]
    candidates = []
    while stack:
        prefix, tail = stack.pop()
        if len(prefix) == len(edges):
            candidates.append((*prefix, tail))
            continue
        fragment = molecule(tail)
        remaining = len(edges) - len(prefix)
        if fragment is None or fragment.GetNumHeavyAtoms() < remaining + int(not terminal_hydrogen):
            continue
        options = split_fragments(fragment, edges[len(prefix)], allow_hydrogen=terminal_hydrogen and remaining == 1)
        for near in sorted(options):
            for far in sorted(options[near]):
                budget -= 1
                if budget < 0:
                    return (), "可能的切口过多，请先核对该类结构的切分位置。"
                stack.append(((*prefix, near), far))
    return sorted(set(candidates)), ""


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


def chain_split_plan(group, records, edges, *, review_cut=None):
    """Apply only uniquely verified cuts, or one explicitly selected cut for a review group."""
    sites = chain_sites(edges)
    valid = {item["id"]: item["key"] for item in records if not item["problems"]}
    assignments, pending = {}, defaultdict(list)
    options_by_tail = lru_cache(maxsize=256)(chain_candidates)
    preserved = 0

    def verifies(parts, identifier):
        if identifier not in valid or len(parts) > 100 or any(len(part) > 4000 for part in parts):
            return False
        try:
            return rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                           atom_choices=group.get("atom_choices")) == valid[identifier]
        except ValueError:
            return False

    for identifier, parts in group["assignments"].items():
        try:
            values, ordinary = split_linked_r_values(parts)
        except ValueError as exc:
            pending[None, (), (), str(exc)].append(identifier)
            continue
        if identifier not in valid:
            pending[None, (), (), "该编号的输入仍待确认。"].append(identifier)
        elif values and set(values) == set(sites):
            if verifies(parts, identifier):
                preserved += 1
            else:
                pending[None, (), (), "当前取值未能拼回原分子，请核对已有片段。"].append(identifier)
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
                pending[None, (), (), "找不到完整且唯一的起始片段，请核对已有取值。"].append(identifier)
                continue
            tail = Chem.MolToSmiles(fragment)
            tail_sites = tuple(sites[offset:])
            candidates, reason = options_by_tail(tail, edges[offset:])

            def verified_cuts(cuts):
                verified = {}
                for cut in cuts:
                    candidate = [*prefix, *(f"{site}={value}" for site, value in zip(tail_sites, cut, strict=True))]
                    if verifies(candidate, identifier):
                        verified[cut] = candidate
                return verified

            verified = verified_cuts(candidates)
            if not verified and not reason:
                fallback, reason = options_by_tail(tail, edges[offset:], terminal_hydrogen=True)
                verified = verified_cuts(fallback)
            chosen = review_cut
            if chosen is None and len(verified) == 1:
                chosen, = verified
            if chosen in verified:
                assignments[identifier] = verified[chosen]
                continue
            reason = reason or ("有多种可回拼的切法，请确认变量归属。" if verified else
                                "没有找到能按通式键型切开并完整回拼的切法。")
            pending[tail, tail_sites, tuple(verified), reason].append(identifier)

    return {"assignments": assignments, "preserved": preserved, "total": len(group["assignments"]),
            "pending_groups": [{"original": original, "sites": locations, "cuts": cuts, "reason": reason, "ids": ids}
                               for (original, locations, cuts, reason), ids in pending.items()]}


def chain_review_summary(group, records, edges, *, plan=None):
    if plan is None:
        plan = chain_split_plan(group, records, edges)
    pending_ids = set(plan["assignments"])
    choices = manual = 0
    for pending in plan["pending_groups"]:
        pending_ids.update(pending["ids"])
        if pending["cuts"]:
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


def classify_chain_cuts(group, records, edges, instruction="", *, progress=None):
    use_model = workbuddy_sdk.available()
    if progress:
        progress("正在整理候选切法")
    plan = chain_split_plan(group, records, edges)
    pending = plan["pending_groups"]
    families = chain_cut_families(pending, edges)
    pending_codes = {row["ids"][0]: index for index, row in enumerate(pending, 1)}
    names = core_site_labels(molecule(group["core"]))
    submitted, lines, size, proposals = {}, [], 0, []
    for index, ((sites, environments), members) in enumerate(families, 1):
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
        if size + len(line) + 1 > 24000:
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
            "按优先顺序输出类别，给每类写短名称和一句理由。切口含义相同的 family 可合并。"
            "不确定的类别可以省略。不要创造切法，只输出 JSON。"
            '\n格式 {"classes":[{"families":["P1"],"label":"环氮与磺酰基之间","reason":"环留在内侧变量"}]}'
            + "\n用户归属要求：" + (instruction.strip() or "无") + "\n" + "\n".join(lines)
        )
        try:
            if progress:
                progress("正在等待 WorkBuddy 返回归类建议")
            output, _ = workbuddy_sdk.complete(
                prompt, timeout=300,
                priority=workbuddy_sdk.PRIORITY_USER_JOB,
                on_wait=(lambda ahead: progress(f"排队等待 AI 通道（前方 {ahead} 个任务）")) if progress else None,
            )
            parsed = workbuddy_sdk.parse_json(output)
        except workbuddy_sdk.WorkBuddySDKError as exc:
            raise ValueError(str(exc)) from exc
        if not isinstance(parsed, dict) or not isinstance(parsed.get("classes"), list):
            raise ValueError("WorkBuddy 未返回可核对的类别，请重试。")
        proposals = parsed["classes"]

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
                if any(identifier in assignments for identifier in member["ids"]):
                    continue
                subset = {identifier: group["assignments"][identifier] for identifier in member["ids"]}
                verified = chain_split_plan({**group, "assignments": subset}, records, edges,
                                            review_cut=member["cut"])["assignments"]
                checked.update(subset)
                if progress and (len(checked) - last_reported >= interval
                                 or len(checked) == total > last_reported):
                    last_reported = len(checked)
                    progress(stage, completed=last_reported, total=total)
                if verified.keys() != subset.keys():
                    continue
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
            "source": "workbuddy" if use_model else "local",
            "remaining_groups": sum(len(row["cuts"]) > 1 for row in pending) - len(recommendations)}


def suggest_chain_cuts(group, records, edges, instruction=""):
    if not workbuddy_sdk.available():
        raise ValueError("当前工作台尚未配置 WorkBuddy，仍可在分组中选择切法。")
    plan = chain_split_plan(group, records, edges)
    ambiguous = [pending for pending in plan["pending_groups"] if len(pending["cuts"]) > 1]
    sites = core_site_labels(molecule(group["core"]))
    labels = {site: sites.get(int(site[1:]), site) for site in chain_sites(edges)}
    submitted, lines, characters = {}, [], 0
    for index, entry in enumerate(ambiguous, 1):
        code = f"F{index}"
        line = json.dumps({"group": code, "sites": [labels[site] for site in entry["sites"]],
                           "candidates": entry["cuts"]}, ensure_ascii=False, separators=(",", ":"))
        if characters + len(line) > 24000:
            continue
        submitted[code] = entry
        lines.append(line)
        characters += len(line)

    selected, summary = {}, ""
    if submitted:
        prompt = (
            "为同一批马库什通式的串联变量选择切法。变量从母核向外排列。"
            "同类结构应在相同化学位置切开，优先遵循用户提供的归属要求。"
            "各组 candidates 已通过结构回拼。数组中每个选项按该组的 sites 顺序列出片段。"
            "只选已有选项，从 1 开始编号。若缺乏一致的化学依据或没有满足要求的选项，省略该组。"
            "不要编写新结构或改动已有切口。只输出 JSON，choices 的值必须是整数。"
            '\n格式 {"choices":{"F1":1},"summary":"用一句中文说明本批建议采用的归属依据"}'
            + "\n变量顺序：" + "—".join(labels.values())
            + "\n用户归属要求：" + (instruction.strip() or "无，按本批候选的共同结构位置判断")
            + "\n" + "\n".join(lines)
        )
        try:
            response, _ = workbuddy_sdk.complete(prompt, timeout=300, priority=workbuddy_sdk.PRIORITY_INTERACTIVE)
            parsed = workbuddy_sdk.parse_json(response)
        except workbuddy_sdk.WorkBuddySDKError as exc:
            raise ValueError(str(exc)) from exc
        if not isinstance(parsed, dict) or not isinstance(parsed.get("choices"), dict):
            raise ValueError("WorkBuddy 未返回可核对的候选编号，请重新生成建议。")
        selected = parsed["choices"]
        if isinstance(parsed.get("summary"), str):
            summary = parsed["summary"].strip()[:300]

    assignments, recommendations = {}, []
    for code, entry in submitted.items():
        option = selected.get(code)
        if type(option) is not int or not 1 <= option <= len(entry["cuts"]):
            continue
        cut = entry["cuts"][option - 1]
        subset = {identifier: group["assignments"][identifier] for identifier in entry["ids"]}
        verified = chain_split_plan({**group, "assignments": subset}, records, edges, review_cut=cut)["assignments"]
        if verified.keys() != subset.keys():
            continue
        assignments.update(verified)
        recommendations.append({"ids": entry["ids"], "sites": entry["sites"], "cut": cut, "option": option})

    return {"assignments": assignments, "recommendations": recommendations, "summary": summary,
            "remaining_groups": len(ambiguous) - len(recommendations)}


def apply_chain_suggestions(group, claims, assignments):
    replacements = defaultdict(set)
    for identifier, parts in assignments.items():
        replacements[tuple(sorted(group["assignments"][identifier]))].add(tuple(parts))

    def translate(combos):
        updated = []
        for combo in combos:
            candidates = replacements.get(tuple(sorted(combo)), ())
            updated.append(list(next(iter(candidates))) if len(candidates) == 1 else combo)
        return updated

    group["assignments"].update(assignments)
    if group.get("combinations") is not None:
        group["combinations"] = translate(group["combinations"])
    for claim in claims:
        combos = claim.get("combinations", {})
        if group["name"] in combos:
            combos[group["name"]] = translate(combos[group["name"]])


def remap_chain_prefix(parts, port_map):
    updated = []
    for part in parts:
        site, equals, value = part.partition("=")
        if equals and site.startswith("R") and (mol := molecule(value)) is not None:
            for atom in mol.GetAtoms():
                if not atom.GetAtomicNum() and atom.GetAtomMapNum() in port_map:
                    atom.SetAtomMapNum(port_map[atom.GetAtomMapNum()])
            part = f"{site}={Chem.MolToSmiles(mol)}"
        updated.append(part)
    return updated


def update_linked_chain(group, records, old_core, edges, claims):
    """Carry established cuts and explicitly allowed combinations to the edited chain."""
    old_edges = linked_r_chain(molecule(old_core))
    shared = edges[:len(old_edges)]
    old_signature = [(edge.near_site, edge.far_site, edge.bond_type) for edge in old_edges]
    shared_signature = [(edge.near_site, edge.far_site, edge.bond_type) for edge in shared]
    port_map = {}
    if old_signature == shared_signature:
        port_map = {old.join: new.join for old, new in zip(old_edges, shared, strict=True) if old.join != new.join}

    def remap(parts):
        return remap_chain_prefix(parts, port_map) if port_map else parts

    def translate(combinations):
        original_assignments = {str(index): parts for index, parts in enumerate(combinations)}
        inputs = []
        for identifier, parts in original_assignments.items():
            try:
                key = rebuild(old_core, parts, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
            except ValueError:
                continue
            inputs.append({"id": identifier, "key": key, "problems": []})
        working = {identifier: remap(parts) for identifier, parts in original_assignments.items()}
        result = chain_split_plan({**group, "assignments": working}, inputs, edges)
        working.update(result["assignments"])
        return list(working.values())

    assignments = {identifier: remap(parts) for identifier, parts in group["assignments"].items()}
    result = chain_split_plan({**group, "assignments": assignments}, records, edges)
    group["assignments"] = {**assignments, **result["assignments"]}
    if group.get("combinations") is not None:
        group["combinations"] = translate(group["combinations"])
    for claim in claims:
        combinations = claim.get("combinations", {})
        if group["name"] in combinations:
            combinations[group["name"]] = translate(combinations[group["name"]])
    return any(len(pending["cuts"]) > 1 for pending in result["pending_groups"])


def auto_split_linked_r(group, records):
    """Apply one verified position rule and leave unmatched assignments for review."""
    try:
        connection = split_connection(molecule(group["core"]))
    except ValueError:
        return dict(group["assignments"])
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
    ctx = _prepare_unsplit_context(working_group, records)
    strategies, _ = _evaluate_position_strategies(working_group, ctx)
    if strategies:
        result = apply_position_split(working_group, records, strategies[0]["id"])
        working.update(result["assignments"])
    return working

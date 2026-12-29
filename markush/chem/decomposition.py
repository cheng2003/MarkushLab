"""Scaffold matching, variable chain lengths and verified row assignments."""
from markush.errors import InvalidInput
from collections import Counter, defaultdict
from itertools import product
from math import prod
from .term_semantics import CandidateSearchLimit, ChemicalExclusion
from rdkit import Chem, rdBase
from rdkit.Chem import rdFMCS, rdRGroupDecomposition as rgd
from .inputs import molecule, identity
from .sites import (
    atom_variable_count, labels, chain_length_sites, core_site_labels, serialize_draft_mol,
    draft_smiles_molecule,
)
from .links import linked_r_layout, cut_linked_r_sites
from .rebuild import rebuild
from .equivalent_paths import respect_search_policy


def fold_constant_substituents(group):
    """Move invariant one-ended fragments into the drawn core of an automatic group."""
    assignments = group["assignments"]
    if not assignments or group.get("combinations") is not None or atom_variable_count(group):
        return group
    parts = list(assignments.values())
    common = set(parts[0]).intersection(*parts[1:])
    fixed = {}
    for part in sorted(common):
        fragment = molecule(part)
        if fragment and fragment.GetNumAtoms() > 1 and len(labels(fragment)) == 1:
            fixed[part] = fragment
    if not fixed or all(set(row) <= fixed.keys() for row in parts):
        return group
    try:
        core = molecule(group["core"])
        for fragment in fixed.values():
            core = Chem.CombineMols(core, fragment)
        with rdBase.BlockLogs():
            core = Chem.RemoveHs(Chem.molzip(core))
            Chem.SanitizeMol(core)
        renumber = {site: index for index, site in enumerate(sorted(labels(core, core=True)), 1)}

        def remap(mol):
            for atom in mol.GetAtoms():
                if not atom.GetAtomicNum():
                    atom.SetAtomMapNum(renumber[atom.GetAtomMapNum()])
            return Chem.MolToSmiles(mol)

        replacements = {part: remap(molecule(part)) for part in set().union(*parts) - fixed.keys()}
        return {**group, "core": remap(core), "assignments": {
            number: [replacements[part] for part in combo if part not in fixed] for number, combo in assignments.items()
        }}
    except (ValueError, RuntimeError, KeyError):
        return group


def scaffold(mols, seed=None):
    if len(mols) == 1:
        return Chem.MolToSmiles(mols[0]), False
    params = rdFMCS.MCSParameters()
    params.Timeout = 2 if seed else 4
    params.AtomCompareParameters.RingMatchesRingOnly = True
    params.BondCompareParameters.RingMatchesRingOnly = True
    params.BondCompareParameters.CompleteRingsOnly = True
    params.BondTyper = rdFMCS.BondCompare.CompareOrderExact
    if seed:
        params.InitialSeed = seed
        params.AtomCompareParameters.CompleteRingsOnly = True
    result = rdFMCS.FindMCS(mols, params)
    if not result.smartsString:
        return None, result.canceled
    query = Chem.MolFromSmarts(result.smartsString)
    match = mols[0].GetSubstructMatch(query) if query else ()
    core = Chem.MolFragmentToSmiles(mols[0], atomsToUse=list(match), isomericSmiles=True) if match else None
    return core, result.canceled


def instantiate_chain_sites(core, chain_choices, layout):
    """Replace selected chain-length dummy sites with concrete straight carbon chains (n=0..20)."""
    divalent_layout = {f"R{site}": layout[f"R{site}"] for site, (_, degree) in chain_choices.items() if degree == 2}
    working = cut_linked_r_sites(core, divalent_layout) if divalent_layout else Chem.Mol(core)
    assigned_parts = []
    direct_links = []
    pieces = []
    for site, (n, degree) in sorted(chain_choices.items()):
        if degree == 2:
            p1, p2 = divalent_layout[f"R{site}"][0]["port"], divalent_layout[f"R{site}"][1]["port"]
            if n == 0:
                assigned_parts.append(f"R{site}=[*:{p1}]-[*:{p2}]")
                direct_links.append((p1, p2))
            else:
                frag_text = f"[*:{p1}]{'C' * n}[*:{p2}]"
                assigned_parts.append(f"R{site}={frag_text}")
                pieces.append(molecule(frag_text))
        else:
            if n == 0:
                assigned_parts.append(f"[H][*:{site}]")
                pieces.append(molecule(f"[H][*:{site}]"))
            else:
                frag_text = f"{'C' * n}[*:{site}]"
                assigned_parts.append(frag_text)
                pieces.append(molecule(frag_text))

    edited = Chem.RWMol(working)
    for p1, p2 in direct_links:
        a1 = next((a for a in edited.GetAtoms() if a.GetAtomicNum() == 0 and a.GetAtomMapNum() == p1), None)
        a2 = next((a for a in edited.GetAtoms() if a.GetAtomicNum() == 0 and a.GetAtomMapNum() == p2), None)
        if a1 is None or a2 is None or a1.GetDegree() != 1 or a2.GetDegree() != 1:
            return None, assigned_parts
        n1, n2 = a1.GetNeighbors()[0].GetIdx(), a2.GetNeighbors()[0].GetIdx()
        if n1 == n2:
            return None, assigned_parts
        if edited.GetBondBetweenAtoms(n1, n2) is None:
            edited.AddBond(n1, n2, Chem.BondType.SINGLE)
        for idx in sorted((a1.GetIdx(), a2.GetIdx()), reverse=True):
            edited.RemoveAtom(idx)
    combined = edited.GetMol()

    zip_ports = {a.GetAtomMapNum() for piece in pieces for a in piece.GetAtoms() if a.GetAtomicNum() == 0}
    for piece in pieces:
        combined = Chem.CombineMols(combined, piece)
    with rdBase.BlockLogs():
        if pieces:
            for atom in combined.GetAtoms():
                if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() not in zip_ports:
                    atom.SetIntProp("_stash_map", atom.GetAtomMapNum())
                    atom.SetAtomMapNum(0)
            combined = Chem.molzip(combined)
            for atom in combined.GetAtoms():
                if atom.HasProp("_stash_map"):
                    atom.SetAtomMapNum(atom.GetIntProp("_stash_map"))
                    atom.ClearProp("_stash_map")
        combined = Chem.RemoveHs(combined)
        if Chem.SanitizeMol(combined, catchErrors=True):
            return None, assigned_parts
    return combined, assigned_parts


@respect_search_policy
def decompose_chain_length_core(records, core_text, *, name="系列", selected_ids=None,
                                x_sites=0, atom_choices=None, max_trials=64, collect_choices=False, join=rebuild, search=None):
    """Keep every verified allocation until the length search proves uniqueness."""
    from .keys import combo_key

    core = draft_smiles_molecule(core_text, auto_number=True)
    if not core:
        raise InvalidInput("无法解析候选骨架 SMILES。")
    chain_sites = chain_length_sites(core)
    if not chain_sites:
        return decompose(records, core_text, name=name, selected_ids=selected_ids,
                         collect_choices=collect_choices, join=join)
    layout = linked_r_layout(core)
    canonical_core = serialize_draft_mol(core)
    lengths = {f"R{i}" for i in chain_sites}
    if layout.keys() - lengths or any(p["atom_index"] is None for ports in layout.values() for p in ports):
        # Collapsing a chain in isolation loses the internal port numbers of
        # adjacent networks. Locate all boundaries on the original scaffold.
        from markush.substituents.matching.standalone_sites import decompose_on_scaffold
        return decompose_on_scaffold(records, canonical_core, molecule(canonical_core), None,
                                     lambda parts, key: join(canonical_core, parts, input_key=key,
                                                             x_sites=x_sites, atom_choices=atom_choices),
                                     name=name, selected_ids=selected_ids, search=search)
    rows = [row for row in records if not row["problems"] and (selected_ids is None or row["id"] in selected_ids)]
    site_items = sorted(chain_sites.items())
    ranges = [range(low, high + 1) for _, (low, high, _) in site_items]
    keys = {row["id"]: row["key"] for row in rows}
    def chain_index(key):
        # Lookup only. accept() still compares every atom and specified centre.
        if "@" not in key:
            return key
        mol = molecule(key)
        for atom in mol.GetAtoms():
            atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
        return identity(mol)

    by_product = defaultdict(list)
    for identifier, key in keys.items():
        by_product[chain_index(key)].append(identifier)
    found = defaultdict(dict)
    uncertain, incomplete, failed = set(), set(), set()

    def accept(identifier, parts):
        try:
            if join(canonical_core, parts, x_sites=x_sites, atom_choices=atom_choices,
                    input_key=keys[identifier]) != keys[identifier]:
                return
        except ChemicalExclusion:
            return
        except (ValueError, RuntimeError):
            failed.add(identifier)
            return
        found[identifier][combo_key(parts)] = parts

    trials = 0
    for lengths in product(*ranges):
        if not rows or trials >= max_trials:
            break
        trials += 1
        choices = {site: (length, degree) for (site, (_, _, degree)), length in zip(site_items, lengths)}
        concrete, chain_parts = instantiate_chain_sites(core, choices, layout)
        if concrete is None:
            continue
        if not any(a.GetAtomicNum() == 0 for a in concrete.GetAtoms()):
            for identifier in by_product.get(chain_index(identity(concrete)), ()):
                accept(identifier, list(chain_parts))
            continue
        # A regular substituent may absorb part of a variable carbon chain.
        # Even for a single length site, a first match is not sufficient.
        try:
            split = decompose(rows, serialize_draft_mol(concrete), name=name,
                              collect_choices=True, join=join, search=search)
        except CandidateSearchLimit:
            incomplete.update(keys)
            break
        except (ValueError, RuntimeError):
            failed.update(keys)
            break
        for part_group in split["groups"]:
            for identifier, other_parts in part_group["assignments"].items():
                accept(identifier, [*chain_parts, *other_parts])
        for item in split["pending"]:
            identifier = item["id"]
            if item.get("code") == "calculation_failed":
                failed.add(identifier)
            if item.get("candidates_truncated") or item.get("code") == "search_limited":
                incomplete.add(identifier)
            if item.get("candidate_groups") or item.get("atoms"):
                uncertain.add(identifier)
                for other_parts in item.get("candidate_groups", ()):
                    accept(identifier, [*chain_parts, *other_parts])
    limited = trials < prod(len(lengths) for lengths in ranges)
    assignments, pending = {}, []
    for identifier in keys:
        options = found[identifier]
        if identifier in failed:
            pending.append({"id":identifier, "code":"calculation_failed",
                            "reason":"碳链候选核算发生异常，尚未核完各处长度及取值。"})
        elif limited or identifier in incomplete:
            pending.append({"id":identifier, "code":"search_limited", "candidates_truncated":True,
                            "reason":"碳链组合搜索未完成或达到上限，尚不能判断唯一归属。"})
        elif len(options) == 1 and identifier not in uncertain:
            assignments[identifier] = next(iter(options.values()))
        elif options or identifier in uncertain:
            pending.append({"id":identifier, "code":"ambiguous_chain_length",
                            "reason":"碳链与取代位存在多种归属，请核对各位的长度及取值。",
                            "candidate_groups":[options[k] for k in sorted(options)]})
        else:
            pending.append({"id":identifier, "code":"template_mismatch",
                            "reason":"结构不符合指定骨架或碳链长度范围。"})
    groups = [{"name": name, "core": canonical_core, "assignments": assignments, "combinations": None}] if assignments else []
    return {"groups": groups, "pending": pending}


def _ring_query(bare, sites):
    """An exocyclic double bond to a placeholder can break aromatic perception.

    Search only the affected rings. Keep the original atom types, bond orders
    outside those rings and every stereo constraint. This query proposes
    placements only, never a replacement scaffold or a proof of identity.
    """
    anchors = {i for i, kind in sites if kind == Chem.BondType.DOUBLE and bare.GetAtomWithIdx(i).IsInRing()}
    if not anchors:
        return None
    query = Chem.RWMol(bare)
    changed = False
    for ring in Chem.GetSymmSSSR(bare):
        if not anchors.intersection(ring):
            continue
        indices = list(ring)
        for a, b in zip(indices, indices[1:]+indices[:1]):
            bond = bare.GetBondBetweenAtoms(a, b)
            if bond.GetStereo() != Chem.BondStereo.STEREONONE or bond.GetBondDir() != Chem.BondDir.NONE:
                continue
            kind = bond.GetBondType()
            if kind in (Chem.BondType.SINGLE, Chem.BondType.DOUBLE):
                pattern = "-,:" if kind == Chem.BondType.SINGLE else "=,:"
                query.ReplaceBond(bond.GetIdx(), Chem.BondFromSmarts(pattern))
                changed = True
    return query.GetMol() if changed else None


# A uniquely aligned, explicitly numbered terminal port has no label
# optimisation across molecules. Bound RDKit's accumulated search state.
_SINGLE_PORT_BLOCK = 32


@respect_search_policy
def decompose(records, core_text, name="系列", selected_ids=None, *, collect_choices=False, join=rebuild, search=None):
    core = draft_smiles_molecule(core_text, auto_number=True)
    if not core:
        raise InvalidInput("无法解析候选骨架 SMILES。请检查括号配对与键型，R 位可写作 [*:1]、[R1]、R1 或 *。")
    if chain_length_sites(core):
        return decompose_chain_length_core(records, serialize_draft_mol(core), name=name, selected_ids=selected_ids,
                                           collect_choices=collect_choices, join=join, search=search)
    if linked_r_layout(core):
        from markush.substituents.matching.linked_topology import UnsupportedLinkedTopology, linked_r_graph
        from markush.substituents.matching.linked_graph import decompose_linked_graph
        # Serialization can reorder bonds, which defines the internal port numbers.
        normalized = serialize_draft_mol(core)
        core = molecule(normalized)
        from .links import has_aromatic_port
        from markush.substituents.matching.linked_topology import variable_networks
        try:
            networks = variable_networks(linked_r_layout(core))
            from markush.formulas.network_check import search_order
            if search_order.get() or any(not n.graph.edges for n in networks) or has_aromatic_port(core):
                from markush.substituents.matching.standalone_sites import decompose_standalone
                return decompose_standalone(records, normalized, name, selected_ids, search=search)
            graph = linked_r_graph(core, strict=True)
        except UnsupportedLinkedTopology as error:
            return {"groups": [], "pending": [
                {"id": row["id"], "reason": str(error), "core": serialize_draft_mol(core)}
                for row in records if not row["problems"] and (selected_ids is None or row["id"] in selected_ids)
            ]}
        return decompose_linked_graph(records, core, graph, name, selected_ids, collect_choices=collect_choices, search=search)
    explicit = labels(core, core=True)
    if any(count != 1 for count in explicit.values()):
        raise InvalidInput("同一 R 位不可重复。")
    rows = [row for row in records if not row["problems"] and
            (selected_ids is None or row["id"] in selected_ids)]
    options = rgd.RGroupDecompositionParameters()
    options.timeout = 8
    options.removeAllHydrogenRGroups = False
    options.removeAllHydrogenRGroupsAndLabels = False
    options.allowMultipleRGroupsOnUnlabelled = True
    options.onlyMatchAtRGroups = bool(explicit)
    options.substructMatchParams.useChirality = True
    engine = rgd.RGroupDecomposition(core, options)
    independent = (collect_choices and len(explicit) == 1 and len(Chem.GetMolFrags(core)) == 1
                   and not any(a.GetAtomMapNum() and a.GetAtomicNum() for a in core.GetAtoms()))
    accepted, pieces = [], []

    def finish_block():
        if not engine.Process():
            raise ValueError("R 位分解失败或超时，可缩小分组后重试。")
        pieces.extend(engine.GetRGroupsAsRows())
    pending = []
    bare = Chem.DeleteSubstructs(core, Chem.MolFromSmarts("[#0]"))
    anchor_indexes = {atom.GetIdx(): index for index, atom in enumerate(a for a in core.GetAtoms() if a.GetAtomicNum())}
    site_indexes = [(anchor_indexes[a.GetNeighbors()[0].GetIdx()], a.GetBonds()[0].GetBondType())
                    for a in core.GetAtoms() if a.GetAtomicNum() == 0]
    canonical = serialize_draft_mol(core)
    ring_query = _ring_query(bare, site_indexes) if collect_choices else None
    resolved = {}

    def mismatch(identifier, target, reason):
        if collect_choices:
            from markush.substituents.matching.candidates import stereo_conflict
            if stereo_conflict(core, target, bare, site_indexes):
                return {"id": identifier, "code": "stereo_conflict",
                        "reason": "当前母核的立体标记与输入构型不一致，请核对手性及双键 E/Z，或另设通式。"}
        return {"id": identifier, "code": "template_mismatch", "reason": reason}

    for row in rows:
        mol = molecule(row["key"])
        if not site_indexes:
            matches = mol.GetSubstructMatches(bare, uniquify=True, useChirality=True, maxMatches=2)
            if len(matches) > 1:
                pending.append({"id": row["id"], "reason": "候选骨架有多处对齐，请选择骨架或手动映射。",
                                "atoms": [list(match) for match in matches]})
                continue
        else:
            orders = mol.GetSubstructMatches(bare, uniquify=False, useChirality=True, maxMatches=128)
            restore_ring = not orders and ring_query is not None
            if restore_ring:
                orders = mol.GetSubstructMatches(ring_query, uniquify=False, useChirality=True, maxMatches=128)
            ranks = Chem.CanonicalRankAtoms(mol, breakTies=False)
            matches, cut_forms = [], {}
            for order in orders:
                matched = set(order)
                available = Counter((order[index], kind) for index, kind in site_indexes)
                actual = Counter((index, bond.GetBondType()) for index in order
                                 for bond in mol.GetAtomWithIdx(index).GetBonds()
                                 if bond.GetOtherAtomIdx(index) not in matched)
                if not actual - available:
                    matches.append(order)
                elif any(kind == Chem.BondType.AROMATIC for _, kind in actual):
                    from markush.substituents.matching.aromatic_boundary import fused_boundary
                    form = fused_boundary(mol, matched, actual, available)
                    if form is not None:
                        matches.append(order)
                        cut_forms[order] = form
            # A single, verified annulation still needs the explicit cut and rejoin below.
            restore_ring = restore_ring or bool(cut_forms)
            distinct = {(frozenset(order), tuple(ranks[order[index]] for index, _ in site_indexes))
                        for order in matches}
            if not matches and len(orders) < 128:
                reason = ("未找到完整固定骨架，请核对母核中的固定原子和键型。"
                          if collect_choices and not orders else "结构外接键与已定义 R 位不一致。")
                pending.append(mismatch(row["id"], mol, reason))
                continue
            choices = []
            repeated = len(set(site_indexes)) != len(site_indexes)
            # Matching ranks of individual anchors cannot prove that complete
            # numbered bridge pairings coincide. Compare the full set of cuts.
            compare_cuts = len(distinct) > 1 or repeated or (len(matches) > 1 and len(site_indexes) > 1)
            # The ring query changes allowed bond orders, never the identity
            # of a uniquely landed sibling anchor. reduce() still rejects
            # ring, stereo and non-single cuts at the anchor itself.
            fixed = (search and len(distinct) == 1
                     and len({tuple(m[i] for i, _ in site_indexes) for m in matches}) == 1)
            if len(orders) < 128 and (restore_ring or (collect_choices and compare_cuts)):
                from markush.substituents.matching.candidates import aligned_terms
                choices = aligned_terms(core, mol, matches, site_indexes, key=row["id"], forms=cut_forms,
                                        search=search if fixed else None)
            limited = len(orders) >= 128 or choices is None
            factored = fixed and row["id"] in search.reduced
            if (restore_ring or factored) and not limited and len(distinct) == 1 and len(choices) == 1:
                try:
                    if join(canonical, choices[0], input_key=row["key"]) == row["key"]:
                        resolved[row["id"]] = choices[0]
                        continue
                except ChemicalExclusion:
                    pass
                except (ValueError, RuntimeError) as error:
                    if search and search.trace:
                        search.trace.error(row["id"], "decompose.join", error, stage="candidates")
                    pending.append({"id": row["id"], "code": "calculation_failed",
                                    "reason": "连接核对发生异常，请复核键型和立体信息。" if factored else "环上键型核对发生异常，请复核连接和立体信息。"})
                    continue
                pending.append(mismatch(row["id"], mol, "位点核对后未能还原原图。" if factored else "环上键型变化后未能按原图还原。"))
                continue
            if not limited and repeated and len(matches) == 1 and len(choices) > 1:
                # At a single fixed placement, specified stereochemistry can
                # distinguish two branches even when both bonds are single.
                exact = []
                for values in choices:
                    try:
                        if join(canonical, values) == row["key"]:
                            exact.append(values)
                    except ChemicalExclusion:
                        continue
                if len(exact) == 1:
                    resolved[row["id"]] = exact[0]
                    continue
            if restore_ring or limited or len(distinct) > 1 or len(choices) > 1 or (collect_choices and repeated and not choices):
                reason = ("骨架对齐达到搜索上限，尚未完成归属核对。" if limited else
                          "同一骨架可产生不同 R 位归属，请手动确认。")
                examples = list(dict.fromkeys(tuple(sorted(m)) for m in matches))
                pending.append({"id": row["id"], "reason": reason, "atoms": [list(order) for order in matches[:2]],
                                **({"code":"search_limited", "candidates_truncated": True} if limited else {}),
                                **({"alignments":examples[:4]} if collect_choices and len(examples)>1 else {}),
                                **({"candidate_groups":choices} if choices else {})})
                continue
        if independent and len(accepted)-len(pieces) >= _SINGLE_PORT_BLOCK:
            finish_block()
            engine = rgd.RGroupDecomposition(core, options)
        if engine.Add(mol) < 0:
            pending.append(mismatch(row["id"], mol, "无法匹配候选骨架或已标注 R 位。"))
            continue
        accepted.append(row)
    if not accepted and not resolved:
        return {"groups": [], "pending": pending}
    if len(accepted) > len(pieces):
        finish_block()
    result = {}
    if resolved:
        result[canonical] = {"name": f"{name} 1", "core":canonical, "assignments":resolved, "combinations":None}
    custom_labels = core_site_labels(core)
    for row, parts in zip(accepted, pieces, strict=True):
        part_core = parts["Core"]
        if custom_labels:
            for atom in part_core.GetAtoms():
                if atom.GetAtomicNum() == 0 and (label := custom_labels.get(atom.GetAtomMapNum())):
                    if label != f"R{atom.GetAtomMapNum()}":
                        atom.SetProp("atomLabel", label)
        core_text = serialize_draft_mol(part_core)
        fragments = sorted({Chem.MolToSmiles(part, isomericSmiles=True)
                            for key, part in parts.items() if key.startswith("R")})
        try:
            actual = join(core_text, fragments, input_key=row["key"])
        except ChemicalExclusion as exc:
            pending.append({"id": row["id"], "code":"chemical_exclusion", "reason":str(exc),
                            "core":core_text, "fragments":fragments})
            continue
        except (ValueError, RuntimeError):
            pending.append({"id":row["id"], "code":"calculation_failed", "core":core_text,
                            "reason":"拆分后的回拼核算发生异常，请复核连接和立体信息。"})
            continue
        if actual != row["key"]:
            pending.append({"id": row["id"], "code":"template_mismatch", "core":core_text,
                            "reason":"拆分后回拼不一致，请检查连接和立体信息。", "fragments":fragments})
            continue
        group = result.setdefault(core_text, {"name": f"{name} {len(result)+1}", "core": core_text,
                                              "assignments": {}, "combinations": None})
        group["assignments"][row["id"]] = fragments
    return {"groups": list(result.values()), "pending": pending}

"""Generate branch, cross-series, variable atom and bridge candidates."""
from collections import Counter, defaultdict
from itertools import combinations
from rdkit import Chem
from .chem_input import molecule, identity
from .chem_sites import (
    ATOM_VALUES, x1_atom, atom_variable_count, atom_variable_positions, set_x1_element, labels,
)
from .chem_rebuild import rebuild
from .chem_coverage import coverage
from .chem_decomposition import scaffold, decompose


MAX_CROSS_SERIES_TRIALS = 8
MAX_ATOM_VARIABLE_TRIALS = 4
MAX_BRANCH_TRIALS = 12
MAX_REFINEMENT_SEEDS = 12
MAX_BONDS_FOR_TWO_CUTS = 24
MAX_BRIDGE_TRIALS = 8
MAX_OPTIONAL_SITE_TRIALS = 8
PROBE_ISOTOPES = (65000, 65001)  # Alignment markers; never written to a draft.
DUMMY_ATOM = Chem.MolFromSmarts("[#0]")
POLAR_ATOM = Chem.MolFromSmarts("[#7,#8,#15,#16]")


def validate_candidates(records, candidates):
    """Check the chosen partition and the finite combinations written in it."""
    rows = {row["id"]: row for row in records if not row["problems"]}
    groups = [group for candidate in candidates for group in candidate["groups"]]
    assigned = Counter(number for group in groups for number in group["assignments"])
    if assigned != Counter(rows.keys()):
        raise ValueError("有效编号必须且只能分配一次。")
    if len({group["name"] for group in groups}) != len(groups):
        raise ValueError("候选分组名称重复。")
    for group in groups:
        assignments = group["assignments"]
        if not assignments:
            raise ValueError("候选分组没有有效编号。")
        if group.get("combinations") is not None:
            if not coverage([rows[number] for number in assignments], [group])["exact"]:
                raise ValueError("候选分组的已列组合回拼或覆盖不一致。")
            continue
        # Each assigned combination is also a listed combination. Exact per-ID
        # reconstruction proves the group ships the same finite structure set.
        for number, fragments in assignments.items():
            if rebuild(group["core"], fragments, x_sites=atom_variable_count(group),
                       atom_choices=group.get("atom_choices"), input_key=rows[number]["key"]) != rows[number]["key"]:
                raise ValueError("候选分组逐编号回拼不一致。")


def fixed_candidates(rows):
    return [{"id": f"C{index}", "core": row["key"], "input_ids": [row["id"]], "method": "fixed_structure",
             "search_limited": False, "alternatives": [], "pending": [],
             "groups": [{"name": f"固定结构 {index}", "core": row["key"],
                         "assignments": {row["id"]: []}, "combinations": None}]}
            for index, row in enumerate(rows, 1)]


def retain_verified_partition(rows, candidates):
    """Only separate explicitly pending IDs. A lost, duplicate or invalid ID still fails validation."""
    by_id = {row["id"]: row for row in rows}
    result = []
    for item in candidates:
        if not item["pending"] or not item["groups"]:
            result.append(item)
            continue
        assigned = [key for group in item["groups"] for key in group["assignments"]]
        pending = [entry["id"] for entry in item["pending"]]
        if (not assigned or len(set(assigned+pending)) != len(assigned)+len(pending)
                or Counter(assigned+pending) != Counter(item["input_ids"])
                or not set(assigned+pending) <= by_id.keys()):
            return candidates
        result.append({**item, "input_ids": assigned, "pending": [], "alternatives": []})
        for index, entry in enumerate(item["pending"], 1):
            row = by_id[entry["id"]]
            single, = fixed_candidates([row])
            single["id"] = f"{item['id']}.fixed{index}"
            single["groups"][0]["name"] = "单列结构 " + single["id"]
            single["separate_reason"] = entry.get("reason") or "未能按同一连接位置拆分，保留原结构。"
            result.append(single)
    return result


def ring_atom_systems(mol):
    rings = [set(ring) for ring in mol.GetRingInfo().AtomRings()]
    systems = []
    for ring in rings:
        joined = set(ring)
        separate = []
        for system in systems:
            if system & ring:
                joined.update(system)
            else:
                separate.append(system)
        systems = [*separate, joined]
    return systems


def ring_systems(mol):
    rings = [set(ring) for ring in mol.GetRingInfo().AtomRings()]
    for system in ring_atom_systems(mol):
        # A single carbocycle commonly occurs in unrelated series.
        if any(mol.GetAtomWithIdx(index).GetAtomicNum() != 6 for index in system) or sum(
                ring <= system for ring in rings) > 1:
            yield Chem.MolFragmentToSmiles(mol, sorted(system), isomericSmiles=False)


def mark_cut_sites(core, dummies=None):
    if dummies is None:
        dummies = [core.GetAtomWithIdx(index) for (index,) in core.GetSubstructMatches(DUMMY_ATOM)]
    for atom in dummies:
        atom.SetAtomMapNum(atom.GetIsotope())
        atom.SetIsotope(0)
    smiles = Chem.MolToSmiles(core, isomericSmiles=True)
    if len(dummies) == 2:
        for atom in dummies:
            atom.SetAtomMapNum(3 - atom.GetAtomMapNum())
        smiles = min(smiles, Chem.MolToSmiles(core, isomericSmiles=True))
    return smiles


def branch_cores(mol, cuts):
    """Keep an intact ring framework or a sufficiently distinctive acyclic fragment."""
    sites = list(range(1, len(cuts) + 1))
    marks = [(number, number) for number in sites]
    fragments = sorted(Chem.GetMolFrags(Chem.FragmentOnBonds(mol, cuts, dummyLabels=marks), asMols=True),
                       key=lambda part: -part.GetNumHeavyAtoms())
    for index, core in enumerate(fragments):
        size = core.GetNumHeavyAtoms()
        if size < 8:
            break
        dummies = [core.GetAtomWithIdx(atom) for (atom,) in core.GetSubstructMatches(DUMMY_ATOM, maxMatches=len(sites) + 1)]
        if sorted(atom.GetIsotope() for atom in dummies) != sites:
            continue  # The core needs a connection for each removed branch.
        rings = set().union(*map(set, core.GetRingInfo().AtomRings()))
        polar = len(core.GetSubstructMatches(POLAR_ATOM, maxMatches=4))
        if rings:
            context = size - len(rings)
            if index != 0 or context < 2:
                continue
            substantial_context = context >= 5 or (context >= 3 and polar >= 4)
            input_share, median_share = (0.50, 0.55) if substantial_context else (0.60, 0.65)
            distinct_frameworks, distinct_structures = 2, 3
        else:
            if polar < 3 or not any(atom.GetNeighbors()[0].GetAtomicNum() in (7, 8, 15, 16)
                                    for atom in dummies):
                continue
            input_share, median_share = 0.33, 0.36
            distinct_frameworks, distinct_structures = 3, 4
        if size >= input_share * mol.GetNumHeavyAtoms():
            yield mark_cut_sites(core, dummies), (size, median_share, distinct_frameworks, distinct_structures)


def branch_signatures(mol):
    if mol.GetNumHeavyAtoms() < 9 or not mol.GetRingInfo().NumRings():
        return {}
    bonds = [bond.GetIdx() for bond in mol.GetBonds()
             if not bond.IsInRing() and bond.GetBondType() == Chem.BondType.SINGLE
             and bond.GetBeginAtom().GetAtomicNum() > 1 and bond.GetEndAtom().GetAtomicNum() > 1]
    variants = {}
    for count in (1, 2) if len(bonds) <= MAX_BONDS_FOR_TWO_CUTS else (1,):
        for cuts in combinations(bonds, count):
            try:
                variants.update(branch_cores(mol, cuts))
            except (ValueError, RuntimeError):
                continue
    return variants


def branch_candidates(records, frameworks):
    if len(set(frameworks.values())) < 2:
        return [], set()
    by_key = defaultdict(list)
    for row in records:
        by_key[row["key"]].append(row)
    cohorts, measures, molecules = defaultdict(list), {}, {}
    for key in by_key:
        mol = molecule(key)
        molecules[key] = mol.GetNumHeavyAtoms()
        for core, profile in branch_signatures(mol).items():
            cohorts[core].append(key)
            measures[core] = profile

    chosen, used = [], set()
    attempts = 0
    for core in sorted((core for core in cohorts if len(cohorts[core]) >= 3),
                       key=lambda core: (-len(cohorts[core]), -measures[core][0], core)):
        keys = [key for key in cohorts[core] if key not in used]
        size, minimum_share, distinct_frameworks, distinct_structures = measures[core]
        if len(keys) < distinct_structures or len({frameworks[key] for key in keys}) < distinct_frameworks:
            continue
        if size < minimum_share * sorted(molecules[k] for k in keys)[len(keys) // 2]:
            continue
        if attempts >= MAX_BRANCH_TRIALS:
            break
        attempts += 1
        selected = [row for key in keys for row in by_key[key]]
        index = len(chosen) + 1
        try:
            result = decompose(selected, core, f"系列 {index}")
            if result["pending"] or len(result["groups"]) != 1 or not coverage(selected, result["groups"])["exact"]:
                continue
        except (ValueError, RuntimeError):
            continue
        used.update(keys)
        chosen.append({"id": f"C{index}", "core": core, "input_ids": [row["id"] for row in selected],
                       "method": "shared_branch_core", "search_limited": False, "alternatives": [], **result})
    return chosen, used


def cross_series_candidates(series, start_index=1):
    anchors = defaultdict(list)
    for core in series:
        if mol := molecule(core):
            for anchor in dict.fromkeys(ring_systems(mol)):
                anchors[anchor].append(core)
    ranked = sorted(
        (anchor for anchor, members in anchors.items() if len(members) > 1),
        key=lambda anchor: (-sum(len(series[core]) for core in anchors[anchor]), anchor),
    )
    candidates = []
    consumed = set()
    trials = 0
    for anchor in ranked:
        members = [core for core in anchors[anchor] if core not in consumed]
        if len(members) < 2:
            continue
        rows = [row for core in members for row in series[core]]
        keys = dict.fromkeys(row["key"] for row in rows)
        seed = molecule(anchor)
        if len(keys) < 3 or not seed:
            continue
        if trials >= MAX_CROSS_SERIES_TRIALS:
            break
        trials += 1
        mols = [molecule(key) for key in keys]
        index = start_index + len(candidates)
        try:
            core, limited = scaffold(mols, seed=anchor)
            shared = molecule(core)
            sizes = sorted(mol.GetNumHeavyAtoms() for mol in mols)
            # Require shared context beyond the anchoring ring and retain a substantial part of the series.
            if (not shared or not shared.HasSubstructMatch(seed) or
                    shared.GetNumHeavyAtoms() < max(seed.GetNumHeavyAtoms() + 2, (sizes[len(sizes) // 2] + 1) // 2)):
                continue
            result = decompose(rows, core, f"系列 {index}")
            if len(result["groups"]) != 1 or not coverage(rows, result["groups"])["exact"]:
                continue
        except (ValueError, RuntimeError):
            continue
        consumed.update(members)
        candidates.append({"id": f"C{index}", "core": core, "input_ids": [row["id"] for row in rows],
                           "method": "shared_ring_system", "search_limited": limited,
                           "alternatives": [], **result})
    return candidates, consumed


def probe_carbons(mol, indexes):
    carbon = Chem.Mol(mol)
    for isotope, index in zip(PROBE_ISOTOPES, indexes):
        atom = carbon.GetAtomWithIdx(index)
        set_x1_element(atom, 6)
        atom.SetIsotope(isotope)
    Chem.SanitizeMol(carbon)
    return carbon


def attachment_anchor_fragments(mol, system, fragments):
    # Mark where the ring continues outside the fragment without assuming
    # that the substituent on that bond is the same across the series.
    boundary = [(index, bond.GetOtherAtomIdx(index), bond.GetBondType())
                for index in sorted(system) for bond in mol.GetAtomWithIdx(index).GetBonds()
                if bond.GetOtherAtomIdx(index) not in system]
    marked = []
    for fragment in fragments:
        stubs = [mol.GetNumAtoms() + offset for offset, (_, neighbor, _) in enumerate(boundary)
                 if neighbor not in fragment]
        if stubs:
            marked.append((fragment + stubs, len(fragment)))
    return boundary, marked


def variable_anchors(mol, site_count):
    if any(atom.GetIsotope() in PROBE_ISOTOPES for atom in mol.GetAtoms()):
        return {}
    result = defaultdict(list)
    systems = ring_atom_systems(mol)
    attached_rings = {index: system for system in systems for index in system}
    for system in systems:
        eligible = [index for index in sorted(system) if x1_atom(mol.GetAtomWithIdx(index))]
        if len(eligible) < site_count:
            continue
        neighbors = sorted({neighbor.GetIdx() for index in system
                            for neighbor in mol.GetAtomWithIdx(index).GetNeighbors()
                            if neighbor.GetIdx() not in system})
        # A ring attached through a saturated carbon can also identify the
        # correct position when a variable side chain starts with carbon.
        context = {frozenset(attached_rings.get(index, {index})) for index in neighbors}
        contexts = {frozenset(system)}
        for size in (1, 2):
            for items in combinations(context, size):
                contexts.add(frozenset(system.union(*items)))
        fragments = sorted(sorted(indexes) for indexes in contexts)
        boundary, marked = attachment_anchor_fragments(mol, system, fragments)
        all_fragments = [(indexes, len(indexes)) for indexes in fragments] + marked
        for positions in combinations(eligible, site_count):
            carbon = probe_carbons(mol, positions)
            if marked:
                carbon = Chem.RWMol(carbon)
                # MolFragmentToSmiles writes each selected fragment, which contains
                # either the real neighbor or its stub, never both.
                for ring_index, _, bond_type in boundary:
                    stub = carbon.AddAtom(Chem.Atom(0))
                    carbon.AddBond(ring_index, stub, bond_type)
            anchors = [Chem.MolFragmentToSmiles(carbon, indexes, isomericSmiles=True)
                       for indexes, _ in all_fragments]
            reverse_keys = [None] * len(anchors)
            if site_count == 2:
                first, second = (carbon.GetAtomWithIdx(index) for index in positions)
                first.SetIsotope(PROBE_ISOTOPES[1])
                second.SetIsotope(PROBE_ISOTOPES[0])
                reverse_keys = [Chem.MolFragmentToSmiles(carbon, indexes, isomericSmiles=True)
                                for indexes, _ in all_fragments]
            values = tuple("CH" if mol.GetAtomWithIdx(index).GetAtomicNum() == 6 else "N"
                           for index in positions)
            for (_, size), anchor, reverse in zip(all_fragments, anchors, reverse_keys, strict=True):
                if reverse == anchor:
                    continue
                if reverse is not None and reverse < anchor:
                    result[reverse].append((values[::-1], positions[::-1], len(system), size))
                else:
                    result[anchor].append((values, positions, len(system), size))
    # A signature must refer to one set of positions in each input molecule.
    distinct = {anchor: set(variants) for anchor, variants in result.items()}
    return {anchor: next(iter(variants)) for anchor, variants in distinct.items() if len(variants) == 1}


def atom_variable_candidates(rows, candidates, site_count):
    by_id = {row["id"]: row for row in rows}
    anchor_cache, molecule_cache = {}, {}

    def anchors(number):
        key = by_id[number]["key"]
        if key not in anchor_cache:
            mol = molecule_cache.setdefault(key, molecule(key))
            anchor_cache[key] = variable_anchors(mol, site_count)
        return anchor_cache[key]

    indexed = defaultdict(list)
    anchor_sizes = {}
    for index, candidate in enumerate(candidates):
        if candidate["pending"] or len(candidate["groups"]) != 1:
            continue
        numbers = list(candidate["groups"][0]["assignments"])
        if not numbers or set(numbers) != set(candidate["input_ids"]):
            continue
        try:
            shared = set(anchors(numbers[0]))
            for number in numbers[1:]:
                shared.intersection_update(anchors(number))
                if not shared:
                    break
        except (ValueError, RuntimeError):
            continue
        for anchor in shared:
            indexed[anchor].append(index)
            anchor_sizes[anchor] = anchors(numbers[0])[anchor][3]

    def rank(anchor):
        indices = indexed[anchor]
        return (-sum(len(candidates[index]["input_ids"]) for index in indices), -anchor_sizes[anchor], anchor)

    consumed, merged = set(), {}
    tried_alignments = set()
    trials = 0
    for anchor in sorted(indexed, key=rank):
        indexes = [index for index in indexed[anchor] if index not in consumed]
        if not indexes:
            continue
        numbers = [number for index in indexes for number in candidates[index]["input_ids"]]
        selected = [by_id[number] for number in numbers]
        variants = [anchors(number)[anchor] for number in numbers]
        if len({row["key"] for row in selected}) < 3:
            continue
        if any({variant[0][site] for variant in variants} != ATOM_VALUES.keys()
               for site in range(site_count)):
            continue
        alignment = tuple((number, variant[1]) for number, variant in zip(numbers, variants, strict=True))
        if alignment in tried_alignments:
            continue
        seed = molecule(anchor)
        if not seed:
            continue
        if trials >= MAX_ATOM_VARIABLE_TRIALS:
            break
        tried_alignments.add(alignment)
        trials += 1
        try:
            # Attachment stubs are evidence for alignment only. The MCS and
            # round-trip verification still use the original molecular graphs.
            if "*" in anchor:
                seed = Chem.DeleteSubstructs(seed, Chem.MolFromSmarts("[#0]"))
                Chem.SanitizeMol(seed)
                seed_text = Chem.MolToSmiles(seed)
            else:
                seed_text = anchor
            mols = [probe_carbons(molecule_cache[row["key"]], variant[1])
                    for row, variant in zip(selected, variants, strict=True)]
            core_text, limited = scaffold(list({identity(mol): mol for mol in mols}.values()), seed=seed_text)
            core = molecule(core_text)
            sizes = sorted(mol.GetNumHeavyAtoms() for mol in mols)
            ring_size = variants[0][2]
            # A single ring needs more shared context to distinguish related structures.
            context = 2 if seed.GetRingInfo().NumRings() == 1 else 1
            if (not core or not core.HasSubstructMatch(seed) or
                    core.GetNumHeavyAtoms() < max(ring_size + context, (sizes[len(sizes) // 2] + 1) // 2)):
                continue
            anchor_candidate = candidates[indexes[0]]
            if len(indexes) == 1:
                previous_core = molecule(anchor_candidate["groups"][0]["core"])
                if (core.GetNumHeavyAtoms() < previous_core.GetNumHeavyAtoms() or
                        atom_variable_count(anchor_candidate["groups"][0]) >= site_count):
                    continue
            normalized = [{**row, "key": identity(mol)} for row, mol in zip(selected, mols, strict=True)]
            split = decompose(normalized, core_text)
            if split["pending"] or len(split["groups"]) != 1:
                continue
            group = split["groups"][0]
            mapped = molecule(group["core"])
            isotopes = PROBE_ISOTOPES[:site_count]
            probes = [atom for atom in mapped.GetAtoms() if atom.GetIsotope() in isotopes]
            if sorted(atom.GetIsotope() for atom in probes) != list(isotopes):
                continue
            for atom in probes:
                atom.SetAtomMapNum(isotopes.index(atom.GetIsotope()) + 1)
                atom.SetIsotope(0)
            atom_variable_positions(mapped, site_count)
            group["core"] = Chem.MolToSmiles(mapped, isomericSmiles=True)
            if site_count == 1:
                group["x1"] = True
            else:
                group["x_sites"] = site_count
            group["name"] = anchor_candidate["groups"][0]["name"]
            for number, (values, _, _, _) in zip(numbers, variants, strict=True):
                terms = [f"X{site}={value}" for site, value in enumerate(values, 1)]
                group["assignments"][number][:0] = terms
            if not coverage(selected, [group])["exact"]:
                continue
        except (ValueError, RuntimeError):
            continue
        consumed.update(indexes)
        merged[indexes[0]] = {"id": anchor_candidate["id"], "core": group["core"], "input_ids": numbers,
                              "method": f"shared_x{site_count}", "search_limited": limited,
                              "alternatives": [], **split}
    return [merged.get(index, candidate) for index, candidate in enumerate(candidates)
            if index in merged or index not in consumed]


def bridge_cut_pairs(mol):
    ring_info = mol.GetRingInfo()
    for ring in ring_info.BondRings():
        yield from combinations((index for index in ring
                                 if mol.GetBondWithIdx(index).GetBondType() == Chem.BondType.SINGLE), 2)
    if len(ring_atom_systems(mol)) >= 2:
        connecting = [bond.GetIdx() for bond in mol.GetBonds()
                      if not bond.IsInRing() and bond.GetBondType() == Chem.BondType.SINGLE
                      and bond.GetBeginAtom().GetDegree() > 1 and bond.GetEndAtom().GetDegree() > 1]
        if len(connecting) <= MAX_BONDS_FOR_TWO_CUTS:
            yield from combinations(connecting, 2)


def bridge_signatures(mol):
    """Look for either a path within a ring or a link between two fixed ring components."""
    if mol.GetNumHeavyAtoms() < 9 or not mol.GetRingInfo().NumRings():
        return {}
    signatures = {}
    for cuts in set(bridge_cut_pairs(mol)):
        try:
            split = Chem.FragmentOnBonds(mol, cuts, dummyLabels=[(1, 1), (2, 2)])
            parts = Chem.GetMolFrags(split, asMols=True)
        except (ValueError, RuntimeError):
            continue
        attachments = [{part.GetAtomWithIdx(index).GetIsotope() for (index,) in part.GetSubstructMatches(DUMMY_ATOM)}
                       for part in parts]
        if len(parts) == 2 and attachments == [{1, 2}, {1, 2}]:
            fixed = [part for part in parts if part.GetRingInfo().NumRings()]
            if len(fixed) != 1:
                continue
            core, = fixed
        elif len(parts) == 3:
            fixed = [part for part, marks in zip(parts, attachments, strict=True) if len(marks) == 1]
            if len(fixed) != 2 or not all(part.GetRingInfo().NumRings() for part in fixed):
                continue
            core = Chem.CombineMols(*fixed)
        else:
            continue
        size = core.GetNumHeavyAtoms()
        if size < max(8, 0.55 * mol.GetNumHeavyAtoms()):
            continue
        signatures[mark_cut_sites(core)] = size
    return signatures


def bridge_candidates(rows, candidates):
    """Compare the initial partition with one that permits bridges across ring families.

    A time-limited MCS pass can lock a subset into a ring series that cuts across
    several stronger two-port families. Only reopen automatic, unrestricted
    candidates. Retain the existing partition unless every reopened molecule
    fits a verified bridge and the number of groups strictly decreases.
    """
    signatures = {}
    best = merge_bridges(rows, candidates, signatures)
    if len(best) < 2:
        return best
    reopened = {item["id"] for item in best if item["method"] == "shared_ring_system"
                and len(item["groups"]) == 1 and not item["pending"] and not item.get("alternatives")
                and item["groups"][0].get("combinations") is None
                and not atom_variable_count(item["groups"][0])}
    if not reopened:
        return best
    by_id = {row["id"]: row for row in rows}
    trial, split_ids = [], set()
    for item in candidates:
        if item["id"] not in reopened:
            trial.append(item)
            continue
        members = [by_id[key] for key in item["input_ids"]]
        split_ids.update(item["input_ids"])
        for index, singleton in enumerate(fixed_candidates(members), 1):
            singleton["id"] = f"{item['id']}.B{index}"
            singleton["groups"][0]["name"] = f"{item['groups'][0]['name']}.{index}"
            trial.append(singleton)
    alternative = merge_bridges(rows, trial, signatures)
    if len(alternative) >= len(best):
        return best
    bridges = {key for item in alternative if item["method"] == "shared_bridge_core" for key in item["input_ids"]}
    if not split_ids <= bridges or any(item.get("alternatives") and item not in alternative for item in best):
        return best
    try:
        validate_candidates(rows, alternative)
    except ValueError:
        return best
    return alternative


def merge_bridges(rows, candidates, signatures):
    existing = {index: candidate["groups"][0]
                for index, candidate in enumerate(candidates)
                if len(candidate["groups"]) == 1 and not candidate["pending"]
                and not atom_variable_count(candidate["groups"][0])
                and set(candidate["groups"][0]["assignments"]) == set(candidate["input_ids"])}
    if sum(len(group["assignments"]) for group in existing.values()) < 3:
        return candidates
    by_id = {row["id"]: row for row in rows}
    cohorts = defaultdict(set)
    sizes = {}
    for group in existing.values():
        for number in group["assignments"]:
            key = by_id[number]["key"]
            if key not in signatures:
                signatures[key] = bridge_signatures(molecule(key))
            for core, size in signatures[key].items():
                cohorts[core].add(number)
                sizes[core] = size
    marked_sizes = {index: mol.GetNumHeavyAtoms() if labels(mol) else 0
                    for index, group in existing.items() if (mol := molecule(group["core"]))}
    indexed = {index: set(group["assignments"]) for index, group in existing.items()}
    consumed, merged = set(), {}
    trials = 0
    for core, ids in sorted(cohorts.items(), key=lambda item: (-len(item[1]), -sizes[item[0]], item[0])):
        if len(ids) < 3:
            break
        indexes = [index for index, numbers in indexed.items() if index not in consumed and numbers <= ids]
        if not indexes or (len(indexes) == 1 and marked_sizes[indexes[0]] >= sizes[core]):
            continue
        selected_ids = {number for index in indexes for number in indexed[index]}
        selected = [row for row in rows if row["id"] in selected_ids]
        if len({row["key"] for row in selected}) < 3:
            continue
        if trials >= MAX_BRIDGE_TRIALS:
            break
        trials += 1
        try:
            result = decompose(selected, core)
            if result["pending"] or len(result["groups"]) != 1:
                continue
            group, = result["groups"]
            if not all(len(combo) == 1 and labels(molecule(combo[0])) == {1: 1, 2: 1}
                       for combo in group["assignments"].values()):
                continue
            if not coverage(selected, [group])["exact"]:
                continue
        except (ValueError, RuntimeError):
            continue
        first = indexes[0]
        group["name"] = existing[first]["name"]
        consumed.update(indexes)
        merged[first] = {"id": candidates[first]["id"], "core": core,
                         "input_ids": [row["id"] for row in selected], "method": "shared_bridge_core",
                         "search_limited": False, "alternatives": [], **result}
    return [merged.get(index, candidate) for index, candidate in enumerate(candidates)
            if index in merged or index not in consumed]

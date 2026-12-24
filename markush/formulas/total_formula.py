"""Find a separately reviewable, finite, one-formula candidate for a whole batch."""

import time
from hashlib import sha256
from collections import Counter, defaultdict
from itertools import combinations_with_replacement

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFMCS, rdFingerprintGenerator

from markush.chem.term_semantics import vacant_target
from markush.chemistry import (
    ATOM_VALUES, ELEMENT_VALUES, LINKED_R_VALUE, atom_variable_count, chain_length_sites, coverage, draft_attachment_atoms,
    fold_constant_substituents, is_atom_variable, labels, linked_r_layout, molecule, rebuild,
    ring_atom_systems, scaffold,
)


MAX_SITES = 12
MAX_MATCHES = 256
MAX_TEMPLATES = 32
ALIGNMENT_VERSION = 13
SINGLE = Chem.BondType.SINGLE
BOND_TYPES = {str(kind): kind for kind in (SINGLE, Chem.BondType.DOUBLE, Chem.BondType.TRIPLE)}


class AlignmentBudget(rdFMCS.MCSProgress):
    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def __call__(self, statistics, parameters):
        return time.monotonic() < self.deadline


class CorrespondingAtoms(rdFMCS.MCSAtomCompare):
    def __call__(self, parameters, first, i, second, j):
        a, b = first.GetAtomWithIdx(i), second.GetAtomWithIdx(j)
        if (a.GetFormalCharge() != b.GetFormalCharge() or a.GetIsAromatic() != b.GetIsAromatic()
                or not self.CheckAtomRingMatch(parameters, first, i, second, j)):
            return False
        numbers = {a.GetAtomicNum(), b.GetAtomicNum()}
        if len(numbers) == 1:
            return a.GetIsotope() == b.GetIsotope()
        if a.GetIsotope() or b.GetIsotope() or a.GetFormalCharge():
            return False
        if numbers == {6, 7}:
            return True
        if numbers == {8, 16}:
            return a.GetDegree() == b.GetDegree() and a.GetDegree() <= 2
        return (numbers == {6, 8} and not a.GetIsAromatic() and a.IsInRing() and b.IsInRing()
                and a.GetDegree() == b.GetDegree() == 2)


def reference_alignment(rows, mols, deadline, *, deep=False, previous=None, preview=False):
    """Use the whole molecular environment to distinguish repeated small anchors."""
    generator = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    fingerprints = [generator.GetFingerprint(mol) for mol in mols]
    scores = [sum(DataStructs.BulkTanimotoSimilarity(fp, fingerprints)) for fp in fingerprints]
    reference_index = max(range(len(mols)), key=lambda index: (scores[index], -index))
    reference = mols[reference_index]
    atom_maps, states, reused = [], [], 0
    cache = previous if previous and previous.get("reference_id") == rows[reference_index]["id"] else {}
    limit = 48 if deep else 16
    remaining_pairs = 1000000
    # Continue with previously untouched rows before spending another full
    # slice on difficult rows. Restore source order before scoring layouts.
    pending = set(cache.get("not_started", ()))
    schedule = sorted(range(len(mols)), key=lambda i: (rows[i]["id"] not in pending, i))
    # Only a continued interactive search needs to fit the remaining rows
    # into a shared preview window. Never count the reference or a cached row
    # twice, even when the next cache hit is near the end of the schedule.
    paced = bool(preview and cache and not deep)
    outstanding = sum(i != reference_index and not cache.get("rows", {}).get(row["id"])
                      for i, row in enumerate(rows)) if paced else 0
    previous_by_key = {}
    duplicate_reuse = 0
    for index in schedule:
        mol = mols[index]
        if index == reference_index:
            states.append("reference")
            atom_maps.append([{i: i for i in range(mol.GetNumAtoms())}])
            continue
        key = rows[index].get("key") if not previous else None
        prior_index = previous_by_key.get(key) if key else None
        if prior_index is not None and states[prior_index] == "matched":
            atom_maps.append(atom_maps[prior_index])
            states.append("matched")
            duplicate_reuse += 1
            continue
        if key:
            previous_by_key[key] = len(states)
        cached = cache.get("rows", {}).get(rows[index]["id"])
        if cached:
            atom_maps.append([dict(pairs) for pairs in cached])
            remaining_pairs -= sum(map(len, cached))
            reused += 1
            states.append("matched")
            continue
        if time.monotonic() >= deadline:
            states.append("not_started")
            atom_maps.append([])
            continue
        params = rdFMCS.MCSParameters()
        params.Timeout = 2 if deep else 1
        params.AtomTyper = CorrespondingAtoms()
        params.BondTyper = rdFMCS.BondCompare.CompareOrderExact
        params.AtomCompareParameters.RingMatchesRingOnly = True
        params.BondCompareParameters.RingMatchesRingOnly = True
        complexity = mol.GetNumHeavyAtoms() + 5 * mol.GetRingInfo().NumRings()
        allowance = (min(1.6, .6 + max(0, complexity - 32) / 80) if deep else
                     min(.2, .12 + max(0, complexity - 45) / (400 if len(rows)<20 else 1800)))
        # A single hard row should not starve the tail of a large batch.
        instant = time.monotonic()
        if paced:
            # Leave room for match extraction and callback latency. Recompute
            # after each molecule so easy cases release time to harder ones.
            window = .8 * (deadline-instant) / max(1, outstanding)
            outstanding -= 1
        else:
            share = (deadline-instant) / max(1, len(rows)-len(states)-len(cache.get("rows", {})))
            window = max(.12, 2*share)
        params.ProgressCallback = AlignmentBudget(min(deadline, instant + min(allowance, window)))
        common = rdFMCS.FindMCS([reference, mol], params)
        query = Chem.MolFromSmarts(common.smartsString) if common.smartsString else None
        if query is None:
            states.append("timeout" if common.canceled else "no_match")
            atom_maps.append([])
            continue
        matches = []
        references = reference.GetSubstructMatches(query, uniquify=False, maxMatches=limit+1)
        orders = mol.GetSubstructMatches(query, uniquify=False, maxMatches=limit+1)
        states.append("timeout" if common.canceled else "match_limit" if max(len(references), len(orders)) > limit
                      else "matched" if references and orders else "no_match")
        for ref_order in references[:limit]:
            for order in orders[:limit]:
                exact = sum(reference.GetAtomWithIdx(a).GetAtomicNum() == mol.GetAtomWithIdx(b).GetAtomicNum()
                            for a, b in zip(ref_order, order, strict=True))
                matches.append((exact, tuple(sorted(zip(ref_order, order, strict=True)))))
        best = max((score for score, _ in matches), default=0)
        unique = sorted({pairs for score, pairs in matches if score == best})
        size = sum(map(len, unique))
        if size > remaining_pairs:
            states[-1] = "match_limit"
            atom_maps.append([])
        else:
            remaining_pairs -= size
            atom_maps.append([dict(pairs) for pairs in unique])
    restore = sorted(range(len(schedule)), key=schedule.__getitem__)
    return {"reference_index": reference_index, "reference_id": rows[reference_index]["id"],
            "maps": [atom_maps[i] for i in restore], "states": [states[i] for i in restore],
            "reused": reused, "duplicate_reuse": duplicate_reuse}


def aligned_placements(options, alignment, deadline):
    orders = [{order for placements in row.values() for order, _ in placements} for row in options]
    best = None
    reference_orders = {}
    for order in sorted(orders[alignment["reference_index"]]):
        # Symmetric rotations use the same fixed atoms. One orientation defines
        # the R numbering; every molecule is subsequently aligned to it.
        reference_orders.setdefault(frozenset(order), order)
    for reference_order in reference_orders.values():
        if time.monotonic() >= deadline:
            break
        scores = []
        for choices, maps in zip(orders, alignment["maps"], strict=True):
            expected = {tuple(mapping.get(atom, -1) for atom in reference_order) for mapping in maps}
            scores.append({order: max((
                (sum(a == b for a, b in zip(order, target, strict=True)), sum(i >= 0 for i in target))
                for target in expected), default=(0, 0)) for order in choices})
        rank = tuple(sum(max(row.values(), default=(0, 0))[i] for row in scores) for i in (0, 1))
        if best is None or rank > best[0]:
            best = rank, scores
    return best[1] if best else [{order: (0, 0) for order in choices} for choices in orders]


def alignment_summary(rows, selected, alignment, size):
    review = [row["id"] for row, (matched, compared) in zip(rows, selected, strict=True) if matched < compared]
    states = alignment.get("states", ["matched"] * len(rows))
    unassessed = [row["id"] for row, (_, compared), state in zip(rows, selected, states, strict=True)
                  if compared < size or state not in {"reference", "matched"}]
    provisional = [row["id"] for row, (matched, compared), state in zip(rows, selected, states, strict=True)
                   if matched == compared == size and state == "timeout"]
    if review:
        message = f"参考位置对齐待复核：{len(review)} 个分子的固定部分与共同参考的位置对应不一致。"
    elif unassessed:
        message = f"参考位置对齐尚未完整核对：{len(unassessed)} 个分子的共同环境匹配不足。"
    else:
        message = "参考位置对齐通过：固定部分在整批中与共同参考的位置对应一致。"
    return {"status": "review" if review else "incomplete" if unassessed else "consistent",
            "reference_id": alignment["reference_id"], "review_ids": review,
            "unassessed_ids": unassessed, "message": message,
            **({"provisional_ids": provisional} if provisional else {})}


def shared_ring_anchors(mols):
    reference = mols[0]
    rings = [*ring_atom_systems(reference), *map(set, reference.GetRingInfo().AtomRings())]
    candidates = {}
    for indexes in rings:
        text = Chem.MolFragmentToSmiles(reference, sorted(indexes), isomericSmiles=True)
        mol = molecule(text)
        if mol and mol.GetRingInfo().NumRings() and all(m.HasSubstructMatch(mol, useChirality=True) for m in mols):
            candidates[text] = mol.GetNumHeavyAtoms()
    return sorted(candidates, key=lambda text: (-candidates[text], text))[:6]


def nonaromatic_anchors(mols):
    reduced = []
    for mol in mols:
        part = Chem.RWMol(mol)
        for atom in reversed(list(mol.GetAtoms())):
            if atom.GetIsAromatic():
                part.RemoveAtom(atom.GetIdx())
        reduced.append(molecule(Chem.MolToSmiles(part)))
    if not all(reduced):
        return []
    params = rdFMCS.MCSParameters()
    params.Timeout = 3
    params.AtomCompareParameters.RingMatchesRingOnly = True
    params.BondCompareParameters.RingMatchesRingOnly = True
    params.BondTyper = rdFMCS.BondCompare.CompareOrderExact
    found = rdFMCS.FindMCS(reduced, params)
    query = Chem.MolFromSmarts(found.smartsString) if found.smartsString else None
    if query is None or found.numAtoms < 4:
        return []
    reference = reduced[0]
    indexes = frozenset(reference.GetSubstructMatch(query))
    result = set()
    frontier = [indexes]
    visited = {indexes}
    # Removing a few terminal atoms lets an open chain match where the larger
    # path would include an extra bond between the proposed fixed pieces.
    while frontier and len(visited) < 24:
        chosen = frontier.pop(0)
        if len(chosen) < 4:
            continue
        text = Chem.MolFragmentToSmiles(reference, sorted(chosen), isomericSmiles=True)
        if "." in text or not molecule(text):
            continue
        result.add(text)
        for index in sorted(chosen):
            degree = sum(a.GetIdx() in chosen for a in reference.GetAtomWithIdx(index).GetNeighbors())
            if degree <= 1 and (child := chosen - {index}) not in visited:
                frontier.append(child)
                visited.add(child)
                if len(visited) == 24:
                    break
    return sorted(result, key=lambda text: (-molecule(text).GetNumHeavyAtoms(), text))


def variable_template(template):
    query = Chem.RWMol(template)
    for atom in template.GetAtoms():
        if atom.GetIsotope() or atom.GetFormalCharge():
            continue
        if atom.GetIsAromatic() and atom.GetAtomicNum() in (6, 7):
            query.ReplaceAtom(atom.GetIdx(), Chem.AtomFromSmarts("[c,n]"))
        elif atom.GetIsAromatic() and atom.GetAtomicNum() in (8, 16):
            query.ReplaceAtom(atom.GetIdx(), Chem.AtomFromSmarts("[o,s]"))
        elif atom.IsInRing() and atom.GetDegree() == 2 and atom.GetAtomicNum() in (6, 8):
            pattern = "[C,N,O;R]" if atom.GetAtomicNum() == 6 else "[C,O,S;R]"
            query.ReplaceAtom(atom.GetIdx(), Chem.AtomFromSmarts(pattern))
        elif atom.GetAtomicNum() in (6, 7) and all(b.GetBondType() == SINGLE for b in atom.GetBonds()):
            query.ReplaceAtom(atom.GetIdx(), Chem.AtomFromSmarts("[C,N]"))
        elif atom.GetAtomicNum() in (8, 16) and atom.GetDegree() <= 2:
            query.ReplaceAtom(atom.GetIdx(), Chem.AtomFromSmarts("[O,S;D1,D2]"))
    return query.GetMol()


def grown_reference_templates(mols, alignment, deadline, min_atoms=8, *, exclude_stereo=False,
                              require_alignment=True, include_constituent_rings=False):
    reference = mols[alignment["reference_index"]]
    systems = ring_atom_systems(reference)
    blocked = {atom.GetIdx() for atom in reference.GetAtoms() if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED}
    checks = {}
    if exclude_stereo:
        for mol, maps in zip(mols, alignment["maps"], strict=True):
            stereo_atoms = {atom.GetIdx() for atom in mol.GetAtoms()
                            if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED}
            stereo_atoms.update(index for bond in mol.GetBonds() if bond.GetStereo() != Chem.BondStereo.STEREONONE
                                for index in (bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()))
            if require_alignment:
                blocked.update(source for mapping in maps for source, target in mapping.items() if target in stereo_atoms)
            elif stereo_atoms:
                # The independent pass must not inherit exclusions from partial
                # MCS mappings. Check the stereo atoms of each actual placement.
                if mol is reference:
                    blocked.update(stereo_atoms)
                params = Chem.SubstructMatchParameters()
                params.useChirality = True
                params.setExtraFinalCheck(lambda _, match, avoided=stereo_atoms: avoided.isdisjoint(match))
                checks[mol] = params

    def extract(indexes):
        selected = Chem.RWMol(reference)
        for index in reversed(range(reference.GetNumAtoms())):
            if index not in indexes:
                selected.RemoveAtom(index)
        return selected.GetMol()

    def corresponds(indexes):
        ordered = sorted(indexes)
        query = variable_template(extract(indexes))
        for mol, maps in zip(mols, alignment["maps"], strict=True):
            if time.monotonic() >= deadline:
                return False
            if not require_alignment:
                if mol in checks:
                    if not mol.HasSubstructMatch(query, checks[mol]):
                        return False
                elif not mol.HasSubstructMatch(query, useChirality=True):
                    return False
                continue
            matches = mol.GetSubstructMatches(query, uniquify=False, maxMatches=1024)
            if not any(all(mapping.get(index) == target for index, target in zip(ordered, match, strict=True))
                       for mapping in maps for match in matches):
                return False
        return True

    templates = []
    seen = set()
    seeds = list(systems)
    if include_constituent_rings:
        seeds.extend(set(ring) for ring in reference.GetRingInfo().AtomRings() if len(ring) >= 5)
    for seed in seeds:
        indexes = set(seed)
        if indexes & blocked:
            continue
        if not corresponds(indexes):
            continue
        changed = True
        while changed and time.monotonic() < deadline:
            changed = False
            neighbors = sorted({a.GetIdx() for i in indexes for a in reference.GetAtomWithIdx(i).GetNeighbors()} - indexes)
            for index in neighbors:
                if index in blocked:
                    continue
                expanded = indexes | {index}
                for system in systems:
                    if index in system:
                        if not system & blocked:
                            expanded.update(system)
                        elif reference.GetAtomWithIdx(index).GetIsAromatic():
                            expanded = indexes
                if expanded != indexes and corresponds(expanded):
                    indexes = expanded
                    changed = True
        final_sets = (indexes, seed) if include_constituent_rings else (indexes,)
        for fixed in final_sets:
            signature = frozenset(fixed)
            if len(fixed) < min_atoms or signature in seen:
                continue
            core = extract(fixed)
            if include_constituent_rings:
                try:
                    with rdBase.BlockLogs():
                        Chem.SanitizeMol(core)
                except (ValueError, RuntimeError):
                    continue
            templates.append(core)
            seen.add(signature)
    return sorted(templates, key=lambda core: -core.GetNumHeavyAtoms())


def find_placements(target, kekule, template, deadline, max_matches=MAX_MATCHES, allow_empty=False, *,
                    diagnostics=None):
    def finish(reason, result=None):
        if diagnostics is not None:
            diagnostics["reason"] = reason
        return result or {}

    if time.monotonic() >= deadline:
        return finish("timeout")
    core_atoms = [(a.GetFormalCharge(), a.GetIsotope()) for a in template.GetAtoms()]
    matches = target.GetSubstructMatches(template, uniquify=False, useChirality=True, maxMatches=max_matches)
    if time.monotonic() >= deadline:
        return finish("timeout")
    if len(matches) >= max_matches:
        return finish("match_limit")
    if not matches:
        return finish("no_match")
    ranks = Chem.CanonicalRankAtoms(target)
    options = defaultdict(list)
    for order in matches:
        if time.monotonic() >= deadline:
            return finish("timeout")
        selected = {index: pos for pos, index in enumerate(order)}
        cuts = {}
        for i, index in enumerate(order):
            atom = target.GetAtomWithIdx(index)
            if core_atoms[i] != (atom.GetFormalCharge(), atom.GetIsotope()):
                break
            boundary = []
            for bond in atom.GetBonds():
                neighbor = bond.GetOtherAtomIdx(index)
                if neighbor in selected:
                    if template.GetBondBetweenAtoms(i, selected[neighbor]) is None:
                        break
                else:
                    # A fused ring can share the fixed aromatic ring if the
                    # bonds leaving that ring are single in the Kekulé graph.
                    kind = str(kekule.GetBondWithIdx(bond.GetIdx()).GetBondType())
                    if kind not in BOND_TYPES:
                        break
                    if bond.GetIsAromatic() and kind != "SINGLE":
                        break
                    boundary.append((kind, ranks[neighbor], bond.GetIdx()))
            else:
                counts = Counter()
                for kind, _, bond_id in sorted(boundary):
                    cuts[(i, kind, counts[kind])] = bond_id
                    counts[kind] += 1
                continue
            break
        else:
            if len(cuts) <= MAX_SITES and (cuts or allow_empty):
                options[frozenset(cuts)].append((order, cuts))
    return finish("matched" if options else "invalid_boundary", options)


def choose_site_layouts(all_options, deadline):
    frequency = Counter(pattern for options in all_options for pattern in options)
    layouts = set()
    seeds = sorted(frequency, key=lambda pattern: (-frequency[pattern], len(pattern), sorted(pattern)))[:16]
    for seed in seeds:
        if time.monotonic() >= deadline:
            break
        sites = seed
        # An unused site can take H only on a single-bond connection.
        mandatory = {site for site in sites if site[1] != "SINGLE"}
        possible = [[pattern for pattern in options if mandatory == {site for site in pattern if site[1] != "SINGLE"}]
                    for options in all_options]
        if not all(possible):
            continue
        while len(sites) <= MAX_SITES and time.monotonic() < deadline:
            remaining = [options for options in possible if not any(pattern <= sites for pattern in options)]
            if not remaining:
                layouts.add(sites)
                break
            additions = Counter(diff for options in remaining for diff in {p - sites for p in options})
            extra = min(additions, key=lambda diff: (len(diff), -additions[diff], sorted(diff)))
            sites |= extra
    return sorted(layouts, key=lambda pattern: (len(pattern), sorted(pattern)))


def cut_fragments(target, order, cuts, site_labels, absent_sites=()):
    fragments = [(f"[*:{label}]" if site in absent_sites else f"[H][*:{label}]")
                 for site, label in site_labels.items() if site not in cuts]
    if cuts:
        pairs = [(site_labels[site], site_labels[site]) for site in cuts]
        cut = Chem.FragmentOnBonds(target, list(cuts.values()), dummyLabels=pairs)
        maps = []
        pieces = Chem.GetMolFrags(cut, asMols=True, fragsMolAtomMapping=maps)
        fixed = set(order)
        for part, indexes in zip(pieces, maps, strict=True):
            if fixed.intersection(indexes):
                continue
            for atom in part.GetAtoms():
                if atom.GetAtomicNum() == 0:
                    atom.SetAtomMapNum(atom.GetIsotope())
                    atom.SetIsotope(0)
            fragments.append(Chem.MolToSmiles(part))
    return sorted(fragments)


def common_bridge_options(options, mols, template, deadline):
    """Keep only placements that describe the bridge at the same core positions."""
    template_groups = Chem.GetMolFrags(template)
    component_of = {atom: i for i, group in enumerate(template_groups) for atom in group}
    selected = []
    possible = None
    for mol, placements in zip(mols, options, strict=True):
        found = defaultdict(lambda: defaultdict(list))
        for pattern, descriptions in placements.items():
            for order, cuts in descriptions:
                if time.monotonic() >= deadline:
                    return None
                outside = set(range(mol.GetNumAtoms())) - set(order)
                parts = {}
                while outside:
                    start = outside.pop()
                    stack = [start]
                    parts[start] = start
                    while stack:
                        for neighbor in mol.GetAtomWithIdx(stack.pop()).GetNeighbors():
                            index = neighbor.GetIdx()
                            if index in outside:
                                outside.remove(index)
                                parts[index] = start
                                stack.append(index)
                attachments = defaultdict(list)
                for site, bond in cuts.items():
                    outside_atom = mol.GetBondWithIdx(bond).GetOtherAtomIdx(order[site[0]])
                    attachments[parts[outside_atom]].append(site)
                for sites in attachments.values():
                    if len(sites) >= 2 and len({component_of[site[0]] for site in sites}) == len(template_groups):
                        key = tuple(sorted(sites))
                        if possible is None or key in possible:
                            found[key][pattern].append((order, cuts))
        possible = set(found) if possible is None else possible & found.keys()
        if not possible:
            return None
        selected.append(found)
    # Symmetric templates can express the same bridge at equivalent numbered
    # positions. Pick an orientation with the fewest additional boundary sites.
    key = min(possible, key=lambda sites: (-len(sites), sum(min(map(len, found[sites])) for found in selected), sites))
    return [found[key] for found in selected]


def fit_explicit_layout(rows, mols, template, deadline, alignment, atom_variants=False, keep_bridge=False, *,
                        diagnostics=None, deep=False):
    options = []
    kekules = []
    query = variable_template(template) if atom_variants else template
    for row, mol in zip(rows, mols, strict=True):
        kekule = Chem.Mol(mol)
        Chem.Kekulize(kekule, clearAromaticFlags=True)
        bound = MAX_MATCHES * (4 if atom_variants else 1) * (2 if deep else 1)
        placements = find_placements(mol, kekule, query, deadline, bound,
                                     allow_empty=atom_variants, diagnostics=diagnostics)
        if not placements:
            if diagnostics is not None:
                diagnostics["id"] = row["id"]
            return None
        options.append(placements)
        kekules.append(kekule)
    if keep_bridge:
        options = common_bridge_options(options, mols, template, deadline)
        if options is None:
            return None
    placement_scores = aligned_placements(options, alignment, deadline)
    layouts = choose_site_layouts(options, deadline)
    aligned_sites = set()
    for index, row in enumerate(options):
        choices = [(placement_scores[index][order], pattern) for pattern, matches in row.items()
                   for order, _ in matches]
        _, pattern = min(choices, key=lambda item: (-item[0][0], -item[0][1], len(item[1]), sorted(item[1])))
        aligned_sites.update(pattern)
    if len(aligned_sites) <= MAX_SITES:
        layouts.append(frozenset(aligned_sites))

    def layout_rank(sites):
        score = sum(max((placement_scores[index][order][0] for pattern, choices in row.items()
                         if pattern <= sites for order, _ in choices), default=0)
                    for index, row in enumerate(options))
        return -score, len(sites), sorted(sites)

    for sites in sorted(layouts, key=layout_rank):
        site_labels = {site: index for index, site in enumerate(sorted(sites), 1)}
        atom_values = defaultdict(set)
        if atom_variants:
            for index, row in enumerate(options):
                choices = [(placement_scores[index][order], order) for pattern, items in row.items()
                           if pattern <= sites for order, _ in items]
                best_score = max((score for score, _ in choices), default=None)
                for score, order in choices:
                    if score == best_score:
                        for position, target in enumerate(order):
                            atom_values[position].add(mols[index].GetAtomWithIdx(target).GetSymbol())
        variable_positions = [position for position, values in sorted(atom_values.items()) if len(values) > 1]
        if len(variable_positions) > 12:
            continue
        atom_choices = {f"X{i}": sorted(atom_values[position]) for i, position in enumerate(variable_positions, 1)}
        marked = Chem.RWMol(template)
        for index, position in enumerate(variable_positions, 1):
            atom = marked.GetAtomWithIdx(position)
            atom.SetAtomMapNum(index)
            choices = atom_choices[f"X{index}"]
            value = "C" if atom.GetIsAromatic() and "C" in choices else atom.GetSymbol()
            if value not in choices:
                value = choices[0]
            atom.SetAtomicNum(ELEMENT_VALUES[value])
            atom.SetNumExplicitHs(0)
            atom.SetNoImplicit(False)
        for (index, kind, _), label in site_labels.items():
            dummy = Chem.Atom(0)
            dummy.SetAtomMapNum(label)
            marked.AddBond(index, marked.AddAtom(dummy), BOND_TYPES[kind])
        try:
            with rdBase.BlockLogs():
                Chem.SanitizeMol(marked)
            core = Chem.MolToSmiles(marked)
        except (ValueError, RuntimeError):
            continue
        assignments = {}
        selected = []
        for index, (row, mol, placements) in enumerate(zip(rows, kekules, options, strict=True)):
            matches = []
            choices = [(placement_scores[index][order], len(sites)-len(cuts), order, cuts)
                       for pattern, items in placements.items() if pattern <= sites for order, cuts in items]
            choices.sort(key=lambda item: (-item[0][0], -item[0][1], item[1], item[2]))
            successful_rank = None
            for score, unused, order, cuts in choices:
                if successful_rank is not None and (score, unused) != successful_rank:
                    break
                if time.monotonic() >= deadline:
                    return None
                try:
                    with rdBase.BlockLogs():
                        if atom_variants and any(
                            i not in variable_positions
                            and template.GetAtomWithIdx(i).GetAtomicNum()
                            != mols[index].GetAtomWithIdx(target).GetAtomicNum()
                            for i, target in enumerate(order)
                        ):
                            continue
                        absent = {site for site in sites if atom_choices
                                  and vacant_target(mols[index].GetAtomWithIdx(order[site[0]]))}
                        fragments = cut_fragments(mol, order, cuts, site_labels, absent)
                        fragments += [f"X{i}={mols[index].GetAtomWithIdx(order[position]).GetSymbol()}"
                                      for i, position in enumerate(variable_positions, 1)]
                        if rebuild(core, fragments, x_sites=len(variable_positions), atom_choices=atom_choices or None) == row["key"]:
                            matches.append((score, fragments))
                            successful_rank = score, unused
                except (ValueError, RuntimeError):
                    continue
            if not matches:
                break
            score, parts = min(matches, key=lambda item: (-item[0][0], -item[0][1],
                              sum(p.startswith("[H]") for p in item[1]), item[1]))
            assignments[row["id"]] = parts
            selected.append(score)
        if len(assignments) == len(rows):
            group = {"name": "总通式", "core": core, "assignments": assignments, "combinations": None}
            if atom_choices:
                group.update(x_sites=len(variable_positions), atom_choices=atom_choices)
            summary = alignment_summary(rows, selected, alignment, template.GetNumHeavyAtoms())
            components = Chem.GetMolFrags(template)
            if keep_bridge and len(components) == 2 and summary["status"] == "incomplete" and all(
                len({tuple(frozenset(order[i] for i in part) for part in components)
                     for items in placements.values() for order, _ in items}) == 1
                for placements in options
            ):
                # Connected MCS can stop at a changing linker. The common
                # bridge footprint plus uniquely matched fixed components
                # independently establishes the positions on both sides.
                summary.update(status="consistent", unassessed_ids=[], message=
                               "参考位置对齐通过：整批的两段固定结构分别有唯一归属，桥接使用同一组连接端。")
            return group, summary
    return None


def formula_metrics(groups):
    sizes, formulas, total_sites, combination_count = [], 0, 0, 0
    for group in groups:
        combos = group.get("combinations")
        combos = combos if combos is not None else group["assignments"].values()
        if not combos:
            continue
        core = molecule(group["core"])
        sites = len(draft_attachment_atoms(core))
        formulas += bool(sites or group.get("x1") or group.get("x_sites"))
        sizes.append(core.GetNumHeavyAtoms())
        total_sites += sites
        combination_count += len({tuple(sorted(parts)) for parts in combos})
    return {"formulas": formulas, "groups": len(sizes), "fixed_atoms": sizes, "r_sites": total_sites,
            "combinations": combination_count}


def same_formula(first, second):
    """Compare two finite drawings with their grouped values, allowing renumbering."""
    cores = [molecule(group["core"]) for group in (first, second)]
    a, b = cores
    if a.GetNumAtoms() != b.GetNumAtoms() or a.GetNumBonds() != b.GetNumBonds():
        return False
    if linked_r_layout(a) or linked_r_layout(b) or chain_length_sites(a) or chain_length_sites(b):
        from markush.revisions.mutations import combo_key
        if (first["core"] != second["core"] or atom_variable_count(first) != atom_variable_count(second)
                or first.get("atom_choices") != second.get("atom_choices")):
            return False
        combinations = []
        for group in (first, second):
            allowed = group.get("combinations")
            if allowed is None:
                allowed = group["assignments"].values()
            combinations.append({combo_key(parts) for parts in allowed})
        return combinations[0] == combinations[1]

    def terms(group, r_sites, x_sites):
        result = set()
        combos = group.get("combinations")
        for combo in group["assignments"].values() if combos is None else combos:
            normalized = []
            for part in combo:
                if is_atom_variable(part):
                    site, value = part.split("=", 1)
                    normalized.append(f"X{x_sites[int(site[1:])]}={ELEMENT_VALUES[value]}")
                    continue
                fragment = molecule(part)
                for atom in fragment.GetAtoms():
                    if not atom.GetAtomicNum():
                        atom.SetAtomMapNum(r_sites[atom.GetAtomMapNum()])
                normalized.append(Chem.MolToSmiles(fragment))
            result.add(tuple(sorted(normalized)))
        return result

    expected = terms(second, {site: site for site in labels(b)},
                     {site: site for site in range(1, atom_variable_count(second) + 1)})
    choices = [group.get("atom_choices") or {f"X{i}": ATOM_VALUES.keys()
               for i in range(1, atom_variable_count(group) + 1)} for group in (first, second)]
    element_choices = [{site: {ELEMENT_VALUES[value] for value in values}
                        for site, values in mapping.items()} for mapping in choices]
    for match in b.GetSubstructMatches(a, uniquify=False, useChirality=True, maxMatches=128):
        r_sites, x_sites = {}, {}
        valid = True
        for source, target in zip(a.GetAtoms(), match, strict=True):
            matched = b.GetAtomWithIdx(target)
            if source.GetAtomicNum() != matched.GetAtomicNum() or source.GetIsotope() != matched.GetIsotope():
                valid = False
                break
            source_site = source.GetAtomMapNum()
            target_site = matched.GetAtomMapNum()
            if bool(source_site) != bool(target_site):
                valid = False
                break
            if source_site:
                if not source.GetAtomicNum():
                    r_sites[source_site] = target_site
                elif element_choices[0].get(f"X{source_site}") == element_choices[1].get(f"X{target_site}"):
                    x_sites[source_site] = target_site
                else:
                    valid = False
                    break
        if valid and terms(first, r_sites, x_sites) == expected:
            return True
    return False


def checked_total_candidate(records, group, alignment):
    labelled = any(LINKED_R_VALUE.fullmatch(part) for parts in group["assignments"].values() for part in parts)
    if labelled:
        # Renumbering a variable can reallocate its internal ports. Start with
        # the same canonical traversal used when the old numbers are restored.
        from markush.revisions.mutations import term_key
        group = {**group, "assignments": {key: [term_key(p) if LINKED_R_VALUE.fullmatch(p) else p for p in parts]
                                          for key, parts in group["assignments"].items()}}
    compact = group if labelled else fold_constant_substituents(group)
    result = coverage(records, [compact])
    if not result["exact"] and compact is not group:
        result = coverage(records, [group])
    else:
        group = compact
    if not result["exact"] or len(result["verified_ids"]) != len(records):
        return None
    metrics = formula_metrics([group])
    metrics["fixed_parts"] = len(Chem.GetMolFrags(molecule(group["core"])))
    metrics["x_sites"] = group.get("x_sites", 0)
    fragments = {part for combo in group["assignments"].values() for part in combo if not is_atom_variable(part)}
    sizes = []
    for part in fragments:
        linked = LINKED_R_VALUE.fullmatch(part)
        fragment = molecule(linked[2] if linked else part)
        if fragment is None:
            return None
        sizes.append(fragment.GetNumHeavyAtoms())
    metrics["max_fragment_atoms"] = max(sizes, default=0)
    return {"status": "verified", "group": group, "metrics": metrics,
            "algorithm_version": ALIGNMENT_VERSION, "alignment": alignment,
            "check": {"verified": len(result["verified_ids"]), "missing": len(result["missing_ids"]),
                      "extra": len(result["extras"]), "stereo_warnings": len(result["unspecified_stereo_ids"])}}


def propose_total_formula(records, progress=lambda *args, **kwargs: None, *, time_limit=None,
                          deep=False, groups=(), limits=False, previous=None, preview=False):
    from .design import design_formulas
    return design_formulas(records, progress, time_limit=time_limit, deep=deep, groups=groups,
                           limits=limits, previous=previous, preview=preview)


def search_templates(records, progress, *, deadline, deep=False, trace=None, previous=None, collect=None):
    from .shared_layout import bridge_frameworks, ring_frameworks

    if any(row["problems"] for row in records):
        return {"status": "pending_input", "message": "请先处理本批待确认的输入，再生成单一通式。"}
    if len(records) < 2:
        return {"status": "no_candidate", "message": "当前批次的结构不足以比较单一通式。"}
    ordered = sorted(records, key=lambda row: (molecule(row["key"]).GetNumHeavyAtoms(), row["key"], row["id"]))
    mols = [molecule(row["key"]) for row in ordered]
    if len({row["key"] for row in ordered}) == 1:
        return {"status": "no_candidate", "message": "本批只有一种具体结构。"}

    progress("寻找整批共同结构", completed=0, total=3)
    started = time.monotonic()
    trace = {} if trace is None else trace
    complexity = max(m.GetRingInfo().NumRings() for m in mols)
    cap = (MAX_TEMPLATES + min(32, max(0, complexity-2)*4 + len(mols)//50)) * (3 if deep else 1)
    trace["template_cap"] = cap
    progress("按整批共同参考核对结构位置", completed=0, total=3)
    allowance = min(38, 12 + len(ordered) / 16) * (2 if deep else 1)
    # Preserve a window for template fitting even when every reference match is hard.
    allowance = min(allowance, trace.get("alignment_seconds", allowance))
    alignment = reference_alignment(ordered, mols, min(deadline, started + allowance),
                                    deep=deep, previous=previous, preview="alignment_seconds" in trace)
    trace["alignment_ms"] = round(1000 * (time.monotonic() - started))
    trace["reused_rows"] = alignment["reused"]
    trace["reused_duplicates"] = alignment.get("duplicate_reuse", 0)
    trace["reference"] = {state: [row["id"] for row, actual in zip(ordered, alignment["states"], strict=True)
                                  if state == actual] for state in sorted(set(alignment["states"]))}
    # This bounded index is private to the originating job. Incomplete rows are always retried.
    known_misses = dict((previous or {}).get("no_match", {}))
    completed = set((previous or {}).get("attempted", ()))
    attempted = []
    if collect is not None:
        cache = {}
        remaining = 100000
        for row, state, maps in zip(ordered, alignment["states"], alignment["maps"], strict=True):
            if state == "matched" and maps:
                size = sum(map(len, maps))
                if size <= remaining:
                    cache[row["id"]] = [list(mapping.items()) for mapping in maps]
                    remaining -= size
        trace["_cache"] = {"reference_id": alignment["reference_id"], "rows": cache,
                           "not_started": trace["reference"].get("not_started", []),
                           "no_match": known_misses, "attempted": attempted}
    if time.monotonic() >= deadline:
        return {"status": "search_limited", "message": "本次未找到能还原全部分子的单一通式。"}
    common, limited = scaffold(mols)
    trace["scaffold_timeout"] = bool(limited)
    anchors = shared_ring_anchors(mols)
    templates = set()
    context = molecule(common)
    if context and context.GetRingInfo().NumRings():
        size = context.GetNumHeavyAtoms()
        if size >= 8 or (size == 7 and any(atom.IsInRing() and atom.GetAtomicNum() != 6
                                          for atom in context.GetAtoms())):
            templates.add(common)
    templates.update(anchors[i] + "." + anchors[j] for i, j in combinations_with_replacement(range(len(anchors)), 2))
    if anchors:
        templates.update(ring + "." + chain for ring in anchors[:2] for chain in nonaromatic_anchors(mols))
    bridges = set(bridge_frameworks(mols[0], ring_frameworks(mols[0])))
    for mol in mols[1:]:
        if not bridges or time.monotonic() >= deadline:
            break
        bridges.intersection_update(bridge_frameworks(mol, ring_frameworks(mol)))

    # A bare ring is useful when a common ordered bridge attaches to it or
    # when a larger observed context has to move to fragments to retain stereo.
    if anchors and context and context.GetNumHeavyAtoms() >= 8:
        templates.update(ring for ring in anchors
                         if context.HasSubstructMatch(molecule(ring))
                         and context.GetNumHeavyAtoms() >= molecule(ring).GetNumHeavyAtoms() + 2)
    expanded = grown_reference_templates(mols, alignment, deadline, min_atoms=7, exclude_stereo=True)
    candidates = {(text, "literal"): molecule(text) for text in templates}
    candidates.update({(text, "bridge"): molecule(text) for text in bridges})
    candidates.update({(Chem.MolToSmiles(core), "variable"): core for core in expanded})
    if collect is not None and time.monotonic() < deadline:
        from .scaffold_network import shared_scaffolds

        info = {}
        try:
            network_deadline = deadline
            if "alignment_seconds" in trace:
                network_deadline = min(deadline, time.monotonic() + .08 * trace["seconds"])
            hypotheses = shared_scaffolds(mols, network_deadline, info, deep=deep)
            for text in hypotheses:
                if text not in templates and text not in bridges:
                    candidates[text, "network"] = molecule(text)
                    info["added"] = info.get("added", 0) + 1
        except (RuntimeError, ValueError):
            info["failed"] = True
            trace["calculation_failed"] = trace.get("calculation_failed", 0) + 1
        if info:
            trace["network"] = info
    ranked = sorted(((kind, text, core) for (text, kind), core in candidates.items() if core),
                    key=lambda item: (-item[2].GetNumHeavyAtoms(), item[0] != "bridge", item[1], item[0]))

    progress("对齐整批连接位并提取片段", completed=1, total=3)
    best, score = None, None

    seen = set()

    def search(layouts):
        nonlocal best, score
        remaining = []
        for item in layouts:
            if item[:2] in seen:
                continue
            identity = sha256((item[0]+"\n"+item[1]).encode()).hexdigest()
            # Only a zero-match result is conclusive. Deadlines, placement
            # limits and rejected cuts must remain eligible for a deeper pass.
            if identity in known_misses:
                trace["reused_misses"] = trace.get("reused_misses", 0) + 1
                seen.add(item[:2])
                continue
            remaining.append((identity, item))
        layouts = sorted(remaining, key=lambda pair: pair[0] in completed)
        trace["templates"] = trace.get("templates", 0) + len(layouts)
        slots = cap + sum(item[0] == "network" for _, item in layouts)
        trace["truncated"] = trace.get("truncated", 0) + max(0, len(layouts) - slots)
        for signature, (kind, text, core) in layouts[:slots]:
            if time.monotonic() >= deadline:
                break
            seen.add((kind, text))
            if kind == "literal" and core.GetNumHeavyAtoms() < 10 and "." in text:
                trace["filtered"] = trace.get("filtered", 0) + 1
                continue
            trace["attempted"] = trace.get("attempted", 0) + 1
            diag = {}
            try:
                fitted = fit_explicit_layout(ordered, mols, core, deadline, alignment,
                                             atom_variants=kind == "variable", keep_bridge=kind == "bridge",
                                             diagnostics=diag, deep=deep)
                # A timed-out fit has not had its turn. Keep its original
                # priority on resume instead of demoting it below smaller cores.
                if len(attempted) < 1024 and (fitted or time.monotonic() < deadline):
                    attempted.append(signature)
                if not fitted:
                    reason = "timeout" if time.monotonic() >= deadline else diag.get("reason")
                    if not reason or reason == "matched":
                        reason = "layout_rejected"
                    rejected = trace.setdefault("rejections", {})
                    rejected[reason] = rejected.get(reason, 0) + 1
                    if "id" in diag:
                        if reason == "no_match" and len(known_misses) < 1024:
                            known_misses[signature] = diag["id"]
                        ids = trace.setdefault("first_failure", {}).setdefault(reason, [])
                        if diag["id"] not in ids:
                            ids.append(diag["id"])
                    continue
                progress("逐编号回拼并核对整组组合", completed=2, total=3)
                candidate = checked_total_candidate(records, *fitted)
            except (ValueError, RuntimeError):
                trace["calculation_failed"] = trace.get("calculation_failed", 0) + 1
                continue
            if not candidate:
                trace["not_exact"] = trace.get("not_exact", 0) + 1
                continue
            if collect is not None:
                if kind == "network":
                    info["exact"] = info.get("exact", 0) + 1
                collect(kind, candidate)
            check = candidate["alignment"]
            metrics = candidate["metrics"]
            rank = (check["status"] == "consistent", -len(check["review_ids"]), -len(check["unassessed_ids"]),
                    sum(metrics["fixed_atoms"]), -metrics["max_fragment_atoms"], -metrics["r_sites"])
            if score is None or rank > score:
                best, score = candidate, rank

    search(ranked)
    if (deep or not (score and score[0])) and time.monotonic() < deadline:
        # A shared template can exist even if a connected MCS did not reach
        # all of its atoms. Use it for search, then independently fit and
        # record which positions are or are not supported by the alignment.
        extra = grown_reference_templates(mols, alignment, min(deadline, time.monotonic() + 1.5),
                                          min_atoms=7, exclude_stereo=True, require_alignment=False)
        search(("variable", text, core) for core in extra
               if (text := Chem.MolToSmiles(core), "variable") not in candidates)
    if (deep or not (score and score[0])) and time.monotonic() < deadline:
        # A corresponding position can be stereogenic in only some members.
        # Retaining it is allowed when the whole batch rebuilds with its
        # original stereochemistry and the fixed positions still align.
        aligned = grown_reference_templates(mols, alignment, deadline)
        search(("variable", text, core) for core in aligned
               if (text := Chem.MolToSmiles(core), "variable") not in candidates)
    if (deep or not (score and score[0])) and time.monotonic() < deadline:
        def extended_bridges(mol):
            rings = ring_frameworks(mol, include_constituent_rings=True)
            return bridge_frameworks(mol, rings, allow_long_bridge=True)

        shared = set(extended_bridges(mols[0]))
        for mol in mols[1:]:
            if not shared or time.monotonic() >= deadline:
                break
            shared.intersection_update(extended_bridges(mol))
        additions = [("bridge", text, molecule(text)) for text in shared - bridges]
        extra = grown_reference_templates(mols, alignment, min(deadline, time.monotonic() + 1.5),
                                          min_atoms=5, exclude_stereo=True, require_alignment=False,
                                          include_constituent_rings=True)
        additions.extend(("variable", text, core) for core in extra
                         if (text := Chem.MolToSmiles(core), "variable") not in candidates)
        additions.sort(key=lambda item: (-item[2].GetNumHeavyAtoms(), item[0] != "bridge", item[1]))
        search(additions)
    if best:
        return best
    if limited or trace.get("truncated") or time.monotonic() >= deadline:
        return {"status": "search_limited", "message": "本次未找到能还原全部分子的单一通式。"}
    return {"status": "no_candidate", "message": "未找到能明确拆分并还原全部分子的单一通式。"}

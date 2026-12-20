"""Refine candidate groups while preserving the verified partition."""
from collections import defaultdict
from rdkit import Chem
from .chem_input import molecule
from .chem_sites import atom_variable_count, labels
from .chem_rebuild import rebuild
from .chem_coverage import coverage
from .chem_decomposition import scaffold, decompose
from .chem_candidates import MAX_REFINEMENT_SEEDS, MAX_OPTIONAL_SITE_TRIALS, DUMMY_ATOM, branch_signatures


def split_at_consistent_sites(rows, core_text):
    """Preserve fixed aromatic N-H positions when R-group alignment chose different orientations."""
    core = molecule(core_text)
    fixed_hydrogens = {atom.GetIdx(): atom.GetTotalNumHs() for atom in core.GetAtoms()
                       if atom.GetIsAromatic() and atom.GetAtomicNum() == 7}
    if not fixed_hydrogens:
        return None
    matches, sites = [], set()
    for row in rows:
        target = molecule(row["key"])
        orders = target.GetSubstructMatches(core, uniquify=False, useChirality=True, maxMatches=128)
        precise = [order for order in orders if all(
            target.GetAtomWithIdx(order[index]).GetTotalNumHs() == hydrogens
            for index, hydrogens in fixed_hydrogens.items())]
        if len(orders) >= 128 or len(precise) != 1:
            return None
        order, = precise
        matched = set(order)
        cuts = {}
        for index, source in enumerate(order):
            outside = [bond for bond in target.GetAtomWithIdx(source).GetBonds()
                       if bond.GetOtherAtomIdx(source) not in matched]
            if not outside:
                continue
            if (len(outside) != 1 or outside[0].GetBondType() != Chem.BondType.SINGLE or
                    core.GetAtomWithIdx(index).GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED):
                return None
            cuts[index] = outside[0].GetIdx()
        sites.update(cuts)
        matches.append((row, target, matched, cuts))
    if not sites or len(sites) > 12:
        return None

    labels_by_index = {index: label for label, index in enumerate(sorted(sites), 1)}
    marked = Chem.RWMol(core)
    for index, label in labels_by_index.items():
        dummy = Chem.Atom(0)
        dummy.SetAtomMapNum(label)
        marked.AddBond(index, marked.AddAtom(dummy), Chem.BondType.SINGLE)
    core_text = Chem.MolToSmiles(marked)
    assignments = {}
    for row, target, matched, cuts in matches:
        fragments = [f"[H][*:{labels_by_index[index]}]" for index in sorted(sites - cuts.keys())]
        if cuts:
            cut_labels = [(labels_by_index[index], labels_by_index[index]) for index in cuts]
            cut = Chem.FragmentOnBonds(target, list(cuts.values()), dummyLabels=cut_labels)
            atom_indexes = []
            parts = Chem.GetMolFrags(cut, asMols=True, fragsMolAtomMapping=atom_indexes)
            for part, indexes in zip(parts, atom_indexes, strict=True):
                if matched.intersection(indexes):
                    continue
                for atom in part.GetAtoms():
                    if atom.GetAtomicNum() == 0:
                        atom.SetAtomMapNum(atom.GetIsotope())
                        atom.SetIsotope(0)
                fragments.append(Chem.MolToSmiles(part))
        if rebuild(core_text, fragments) != row["key"]:
            return None
        assignments[row["id"]] = fragments
    return {"groups": [{"name": "系列", "core": core_text, "assignments": assignments, "combinations": None}],
            "pending": []}


def optional_site_candidates(rows, candidates):
    # Use an already verified framework as a seed. Removing the labels lets
    # members with H or an extra substituent at these positions share the core.
    eligible = {}
    bare_cores = {}
    fixed_sizes = {}
    for index, candidate in enumerate(candidates):
        if candidate["pending"] or len(candidate["groups"]) != 1:
            continue
        group, = candidate["groups"]
        if atom_variable_count(group) or set(group["assignments"]) != set(candidate["input_ids"]):
            continue
        mol = molecule(group["core"])
        if not mol or len(Chem.GetMolFrags(mol)) != 1:
            continue
        eligible[index] = set(group["assignments"])
        sites = labels(mol)
        fixed_sizes[index] = mol.GetNumHeavyAtoms() if sites else 0
        if not sites or len(eligible[index]) < 3 or mol.GetNumHeavyAtoms() < 8 or not mol.GetRingInfo().NumRings():
            continue
        try:
            bare = rebuild(group["core"], [f"[H][*:{site}]" for site in sorted(sites)])
            bare_cores[bare] = molecule(bare)
        except ValueError:
            continue
    if len(eligible) < 2 or not bare_cores:
        return candidates

    mols = {row["id"]: molecule(row["key"]) for row in rows}
    proposals = []
    for text, core in bare_cores.items():
        size = core.GetNumHeavyAtoms()
        minimum_share = 0.45 if size >= 12 else 0.50
        matching = {number for number, mol in mols.items() if size >= minimum_share * mol.GetNumHeavyAtoms()
                    and mol.HasSubstructMatch(core, useChirality=True)}
        indexes = [index for index, members in eligible.items() if members <= matching
                   and fixed_sizes[index] <= size + 2]
        if len(indexes) > 1:
            proposals.append((-sum(len(eligible[index]) for index in indexes), -size, text, indexes))
    consumed, merged = set(), {}
    tries = 0
    for _, _, core, indexes in sorted(proposals):
        indexes = [index for index in indexes if index not in consumed]
        if len(indexes) < 2:
            continue
        if tries >= MAX_OPTIONAL_SITE_TRIALS:
            break
        tries += 1
        members = set().union(*(eligible[index] for index in indexes))
        selected = [row for row in rows if row["id"] in members]
        base = molecule(core)
        trials = [core]
        try:
            extended, _ = scaffold([mols[row["id"]] for row in selected], seed=core)
            detail = molecule(extended)
            if (detail and detail.GetNumHeavyAtoms() > base.GetNumHeavyAtoms()
                    and detail.HasSubstructMatch(base, useChirality=True)):
                trials.insert(0, extended)
        except (ValueError, RuntimeError):
            pass
        split = None
        for trial in trials:
            try:
                result = decompose(selected, trial)
                if result["pending"] or len(result["groups"]) != 1:
                    result = split_at_consistent_sites(selected, trial)
                if result and coverage(selected, result["groups"])["exact"]:
                    split, core = result, trial
                    break
            except (ValueError, RuntimeError):
                continue
        if not split:
            continue
        first = indexes[0]
        split["groups"][0]["name"] = candidates[first]["groups"][0]["name"]
        consumed.update(indexes)
        merged[first] = {"id": candidates[first]["id"], "core": core,
                         "input_ids": [row["id"] for row in selected], "method": "shared_optional_sites",
                         "search_limited": False, "alternatives": [], **split}
    return [merged.get(index, candidate) for index, candidate in enumerate(candidates)
            if index in merged or index not in consumed]


def shortened_ring_cores(core):
    alternatives = set()
    for bond in core.GetBonds():
        if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
            continue
        try:
            cut = Chem.FragmentOnBonds(core, [bond.GetIdx()], addDummies=False)
            retained = [part for part in Chem.GetMolFrags(cut, asMols=True) if part.GetRingInfo().NumRings()]
        except (ValueError, RuntimeError):
            continue
        if len(retained) == 1 and retained[0].GetNumHeavyAtoms() >= 8:
            alternatives.add(Chem.MolToSmiles(retained[0]))
    return sorted(alternatives, key=lambda smiles: (-molecule(smiles).GetNumHeavyAtoms(), smiles))


def refine_weak_ring_groups(rows, candidates):
    # Revisit a bare-ring group only when a longer shared fragment also
    # explains a separate molecule. Keep the longer motif as the grouping
    # criterion if variable stereochemistry needs to move into a side chain.
    singles = {candidate["input_ids"][0]: index
               for index, candidate in enumerate(candidates)
               if candidate["method"] == "fixed_structure" and len(candidate["input_ids"]) == 1
               and not candidate["pending"]}
    if not singles:
        return candidates
    by_id = {row["id"]: row for row in rows}
    replacements = {}
    moved = set()
    for index, candidate in enumerate(candidates):
        if len(candidate["groups"]) != 1 or candidate["pending"]:
            continue
        original, = candidate["groups"]
        present = set(original["assignments"])
        mol = molecule(original["core"])
        if (len(present) < 4 or atom_variable_count(original) or mol.GetNumHeavyAtoms() > 7
                or mol.GetRingInfo().NumRings() != 1):
            continue
        pool = {number: molecule(by_id[number]["key"]) for number in (present | (singles.keys() - moved))}
        seeds = defaultdict(set)
        for number in present:
            for marked, profile in branch_signatures(pool[number]).items():
                if profile[0] < 10:
                    continue
                try:
                    bare = rebuild(marked, [f"[H][*:{site}]" for site in sorted(labels(molecule(marked)))])
                except ValueError:
                    continue
                seeds[bare].add(number)
        attempts = []
        for text, support in seeds.items():
            if len(support) < 2:
                continue
            core = molecule(text)
            size = core.GetNumHeavyAtoms()
            members = {number for number, source in pool.items() if size >= 0.48 * source.GetNumHeavyAtoms()
                       and source.HasSubstructMatch(core, useChirality=True)}
            if members - present and len(members & present) >= max(3, (len(present) + 1) // 2):
                attempts.append((-len(members), -size, text, members))
        for _, _, text, members in sorted(attempts)[:MAX_REFINEMENT_SEEDS]:
            selected = [row for row in rows if row["id"] in members]
            trials = [text, *shortened_ring_cores(molecule(text))]
            accepted = None
            for core in trials:
                try:
                    split = decompose(selected, core)
                    if not split["pending"] and len(split["groups"]) == 1 and coverage(selected, split["groups"])["exact"]:
                        accepted = split["groups"][0]
                        break
                except (ValueError, RuntimeError):
                    continue
            if not accepted:
                continue
            accepted["name"] = original["name"]
            replacements[index] = [{**candidate, "core": accepted["core"], "method": "shared_context",
                                    "input_ids": list(accepted["assignments"]), "groups": [accepted],
                                    "alternatives": [], "search_limited": False}]
            moved.update(members - present)
            remaining = {number: combo for number, combo in original["assignments"].items() if number not in members}
            if remaining:
                residual = {**original, "name": original["name"] + " 剩余", "assignments": remaining}
                method, core = candidate["method"], original["core"]
                if len(remaining) == 1:
                    number, = remaining
                    method, core = "fixed_structure", by_id[number]["key"]
                    residual.update(core=core, assignments={number: []})
                replacements[index].append({**candidate, "id": candidate["id"] + ".U", "core": core, "method": method,
                                            "input_ids": list(remaining), "groups": [residual], "alternatives": []})
            break
    consumed = {singles[number] for number in moved}
    return [result for index, candidate in enumerate(candidates) if index not in consumed
            for result in replacements.get(index, [candidate])]


def separate_verified_groups(candidates):
    result = []
    for candidate in candidates:
        groups = candidate["groups"]
        assigned = {number for group in groups for number in group["assignments"]}
        if len(groups) < 2 or candidate["pending"] or assigned != set(candidate["input_ids"]):
            result.append(candidate)
            continue
        for index, group in enumerate(groups):
            identifier = candidate["id"] if index == 0 else f"{candidate['id']}.{index + 1}"
            result.append({**candidate, "id": identifier, "core": group["core"],
                           "input_ids": list(group["assignments"]), "groups": [group], "alternatives": []})
    return result


def add_variable_branch(rows, candidates):
    """Revisit a single-R grouping when an additional member changes a previously fixed arm."""
    singles = {candidate["input_ids"][0]: index for index, candidate in enumerate(candidates)
               if candidate["method"] == "fixed_structure" and len(candidate["input_ids"]) == 1
               and not candidate["pending"]}
    if not singles:
        return candidates
    by_id = {row["id"]: row for row in rows}
    single_mols = {number: molecule(by_id[number]["key"]) for number in singles}
    consumed, replacement = set(), {}
    for index, candidate in enumerate(candidates):
        if candidate["pending"] or len(candidate["groups"]) != 1:
            continue
        group, = candidate["groups"]
        if atom_variable_count(group) or len(group["assignments"]) < 3:
            continue
        core = molecule(group["core"])
        sites = labels(core)
        if len(sites) != 1:
            continue
        existing, = sites
        new_label = existing + 1
        size = core.GetNumHeavyAtoms()
        trials = []
        for bond in core.GetBonds():
            if (bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE or
                    not (bond.GetBeginAtom().GetAtomicNum() and bond.GetEndAtom().GetAtomicNum())):
                continue
            try:
                cut = Chem.FragmentOnBonds(core, [bond.GetIdx()], dummyLabels=[(new_label, new_label)])
                kept = [part for part in Chem.GetMolFrags(cut, asMols=True)
                        if any(atom.GetAtomMapNum() == existing for atom in part.GetAtoms())]
                if len(kept) != 1:
                    continue
                fixed, = kept
                rings = set().union(*map(set, fixed.GetRingInfo().AtomRings()))
                heavy = fixed.GetNumHeavyAtoms()
                if len(rings) < 8 or heavy < max(len(rings) + 2, 0.65 * size):
                    continue
                for atom in fixed.GetAtoms():
                    if atom.GetAtomicNum() == 0 and atom.GetIsotope() == new_label:
                        atom.SetIsotope(0)
                        atom.SetAtomMapNum(new_label)
                text = Chem.MolToSmiles(fixed)
                bare = molecule(rebuild(text, [f"[H][*:{site}]" for site in (existing, new_label)]))
                extra = {number for number, mol in single_mols.items() if singles[number] not in consumed
                         and mol.HasSubstructMatch(bare, useChirality=True)}
                if extra:
                    trials.append((-len(extra), -heavy, text, extra))
            except (ValueError, RuntimeError):
                continue
        for _, _, core_text, extra in sorted(trials, key=lambda trial: trial[:3])[:MAX_REFINEMENT_SEEDS]:
            selected = [row for row in rows if row["id"] in extra or row["id"] in group["assignments"]]
            try:
                split = decompose(selected, core_text)
                if split["pending"] or len(split["groups"]) != 1:
                    continue
                updated, = split["groups"]
                if any(molecule(part).GetNumHeavyAtoms() == 0
                       for combo in updated["assignments"].values() for part in combo):
                    continue
                if not coverage(selected, [updated])["exact"]:
                    continue
            except (ValueError, RuntimeError):
                continue
            updated["name"] = group["name"]
            consumed.update(singles[number] for number in extra)
            replacement[index] = {**candidate, "core": core_text, "input_ids": list(updated["assignments"]),
                                  "groups": [updated], "method": "shared_variable_branch", "alternatives": []}
            break
    return [replacement.get(index, candidate) for index, candidate in enumerate(candidates) if index not in consumed]


def keep_distinct_aryl_structures(rows, candidates):
    """Keep large structures separate when the template retains just a small carbocycle."""
    keys = {row["id"]: row["key"] for row in rows}
    output = []
    for candidate in candidates:
        if candidate["pending"] or len(candidate["groups"]) != 1:
            output.append(candidate)
            continue
        group, = candidate["groups"]
        mol = molecule(group["core"])
        heavy = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum()]
        if (atom_variable_count(group) or len(group["assignments"]) < 2 or len(heavy) > 7
                or not all(atom.GetAtomicNum() == 6 and atom.GetIsAromatic() for atom in heavy)
                or len(labels(mol)) < 2
                or any(molecule(keys[number]).GetNumHeavyAtoms() <= 2 * len(heavy) for number in group["assignments"])):
            output.append(candidate)
            continue
        # A cyclic anchor can be where the R cut leaves a stereocentre in an
        # intact fragment. Require shared context in the original graphs
        # before discarding the exact grouping solely on the size of its core.
        mols = [molecule(key) for key in sorted({keys[number] for number in group["assignments"]})]
        if len(mols) >= 4:
            sizes = sorted(source.GetNumHeavyAtoms() for source in mols)
            for source in mols:
                Chem.RemoveStereochemistry(source)
            try:
                common, limited = scaffold(mols, seed=Chem.MolToSmiles(Chem.DeleteSubstructs(mol, DUMMY_ATOM)))
                context = molecule(common)
            except (RuntimeError, ValueError):
                context, limited = None, True
            if (context and not limited
                    and context.GetNumHeavyAtoms() >= max(len(heavy) + 3, 0.60 * sizes[len(sizes) // 2])
                    and all(source.HasSubstructMatch(context) for source in mols)):
                output.append(candidate)
                continue
        for index, number in enumerate(group["assignments"]):
            key = keys[number]
            identifier = candidate["id"] if index == 0 else f"{candidate['id']}.F{index + 1}"
            name = group["name"] if index == 0 else f"{group['name']} 分子 {index + 1}"
            output.append({"id": identifier, "core": key, "input_ids": [number], "method": "fixed_structure",
                           "search_limited": False, "alternatives": [], "pending": [],
                           "groups": [{"name": name, "core": key, "assignments": {number: []}, "combinations": None}]})
    return output

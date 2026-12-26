"""Refine weak defaults with an aligned shared framework or explicit bridge."""
import time
from collections import Counter, defaultdict
from itertools import combinations
from statistics import median

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFingerprintGenerator

from markush.chemistry import (
    atom_variable_count,
    coverage,
    fold_constant_substituents,
    is_atom_variable,
    labels,
    molecule,
    ring_atom_systems,
    scaffold,
)
from .total_formula import (
    fit_explicit_layout,
    grown_reference_templates,
    propose_total_formula,
    reference_alignment,
)

METHODS = {"bridge": "aligned_bridge", "element": "aligned_element", "literal": "aligned_shared_context"}


def absorb_fixed_structures(rows, groups):
    """Refit nearby series around fixed structures only when coverage and alignment both pass."""
    by_id = {row["id"]: row for row in rows if not row["problems"]}
    fixed, formulas = {}, {}
    for index, group in enumerate(groups):
        if (not group["assignments"] or not group["assignments"].keys() <= by_id.keys()
                or group.get("sub_definitions") or group.get("combinations") is not None):
            continue
        core = molecule(group["core"])
        if core is None:
            continue
        if atom_variable_count(group) or any(atom.GetAtomicNum() == 0 for atom in core.GetAtoms()):
            formulas[index] = core.GetNumHeavyAtoms()
        else:
            fixed[index] = core
    if not fixed or len(fixed) + len(formulas) < 2:
        return groups

    generator = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    fingerprints = {}
    series = {}
    for index in formulas:
        members = {by_id[number]["key"] for number in groups[index]["assignments"]}
        for key in members - fingerprints.keys():
            fingerprints[key] = generator.GetFingerprint(molecule(key))
        series[index] = [fingerprints[key] for key in members]

    fixed_fingerprints = {index: generator.GetFingerprint(core) for index, core in fixed.items()}
    ranked = []
    for fixed_index, fingerprint in fixed_fingerprints.items():
        for formula_index, members in series.items():
            similarity = median(DataStructs.BulkTanimotoSimilarity(fingerprint, members))
            if similarity >= .40:
                ranked.append((0, -similarity, len(members), fixed_index, formula_index))
    for left, right in combinations(fixed, 2):
        if groups[left]["core"] == groups[right]["core"]:
            continue
        similarity = DataStructs.TanimotoSimilarity(fixed_fingerprints[left], fixed_fingerprints[right])
        if similarity >= .62:
            ranked.append((1, -similarity, 2, right, left))

    deadline = time.monotonic() + 10
    absorbed, replacements = set(), {}
    for _, _, _, fixed_index, target in sorted(ranked):
        remaining = deadline - time.monotonic()
        if remaining < 1:
            break
        if fixed_index in absorbed or fixed_index in replacements or target in absorbed:
            continue
        existing = replacements.get(target, groups[target])
        fixed_ids = groups[fixed_index]["assignments"].keys()
        if fixed_ids & existing["assignments"].keys():
            continue
        members = [by_id[number] for number in (*existing["assignments"], *fixed_ids)]
        try:
            candidate = propose_total_formula(members, time_limit=min(remaining, 5))
        except (ValueError, RuntimeError):
            continue
        if candidate["status"] != "verified" or candidate["alignment"]["status"] != "consistent":
            continue
        metrics = candidate["metrics"]
        if target in replacements:
            minimum = molecule(existing["core"]).GetNumHeavyAtoms() - 2
        elif target in formulas:
            minimum = formulas[target] - 2
        else:
            minimum = max(8, .6 * min(fixed[target].GetNumHeavyAtoms(), fixed[fixed_index].GetNumHeavyAtoms()))
        if not (metrics["r_sites"] or metrics["x_sites"]) or sum(metrics["fixed_atoms"]) < minimum:
            continue
        replacements[target] = {**candidate["group"], "name": existing["name"]}
        absorbed.add(fixed_index)

    if not absorbed:
        return groups
    return [replacements.get(index, group) for index, group in enumerate(groups) if index not in absorbed]


def aromatic_parts(mol):
    pending = {atom.GetIdx() for atom in mol.GetAtoms() if atom.GetIsAromatic()}
    while pending:
        stack = [pending.pop()]
        system = set(stack)
        while stack:
            index = stack.pop()
            neighbors = {
                bond.GetOtherAtomIdx(index)
                for bond in mol.GetAtomWithIdx(index).GetBonds() if bond.GetIsAromatic()
            } & pending
            pending.difference_update(neighbors)
            stack.extend(neighbors)
            system.update(neighbors)
        yield system


def ring_frameworks(mol, *, include_constituent_rings=False):
    rings = {}
    sources = [*aromatic_parts(mol), *ring_atom_systems(mol)]
    if include_constituent_rings:
        sources.extend(map(set, mol.GetRingInfo().AtomRings()))
    for indexes in sources:
        if len(indexes) < 5 or len(indexes) > 22 or any(
            mol.GetAtomWithIdx(index).GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for index in indexes
        ):
            continue
        text = Chem.MolFragmentToSmiles(mol, sorted(indexes), isomericSmiles=True)
        with rdBase.BlockLogs():
            core = molecule(text)
        if core:
            rings[frozenset(indexes)] = text
    return rings


def bridge_frameworks(mol, rings, *, allow_long_bridge=False):
    """Index intact ring components that share an external multivalent fragment."""
    if not rings:
        return
    pieces = sorted(rings, key=lambda indexes: (-len(indexes), sorted(indexes)))[:8]
    templates = [(rings[part], part, None) for part in pieces]
    templates.extend(
        (".".join(sorted((rings[a], rings[b]))), a, b) for a, b in combinations(pieces, 2)
        if not a & b
    )
    atoms = set(range(mol.GetNumAtoms()))
    for core, first, second in templates:
        fixed = first | second if second else first
        minimum_fraction = 0.27
        if second:
            minimum_fraction = 0.35 if allow_long_bridge and rings[first] != rings[second] else 0.45
        if len(fixed) < minimum_fraction * len(atoms):
            continue
        outside = atoms - fixed
        while outside:
            stack = [outside.pop()]
            contacts = set()
            while stack:
                for bond in mol.GetAtomWithIdx(stack.pop()).GetBonds():
                    a, b = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
                    if a in fixed or b in fixed:
                        if bond.GetBondType() == Chem.BondType.SINGLE:
                            contacts.add(a if a in fixed else b)
                        continue
                    for index in (a, b):
                        if index in outside:
                            outside.remove(index)
                            stack.append(index)
            if len(contacts) >= 2 and (second is None or (contacts & first and contacts & second)):
                yield core
                break


def element_framework(smiles):
    """Signatures nominate cohorts. The original atoms are used to fit and verify the claim."""
    mol = molecule(smiles)
    if not mol or mol.GetNumHeavyAtoms() < 5:
        return None
    for atom in mol.GetAtoms():
        number = atom.GetAtomicNum()
        if atom.GetFormalCharge() or atom.GetIsotope():
            continue
        if atom.GetIsAromatic():
            if number in (6, 7) and not (number == 7 and atom.GetNumExplicitHs()):
                atom.SetAtomicNum(6)
            elif number in (8, 16):
                atom.SetAtomicNum(8)
        elif atom.IsInRing() and atom.GetDegree() == 2 and number in (6, 8, 16):
            atom.SetAtomicNum(6)
        elif atom.GetDegree() <= 2 and number in (8, 16):
            atom.SetAtomicNum(8)
        atom.SetNumExplicitHs(0)
    return Chem.MolToSmiles(mol, isomericSmiles=False)


def bridge_details(group):
    footprints = defaultdict(list)
    for combo in group["assignments"].values():
        for part in combo:
            if is_atom_variable(part):
                continue
            sites = labels(molecule(part))
            if len(sites) >= 2:
                footprints[tuple(sorted(sites))].append(part)
    return footprints


def compact_verified_layouts(rows, candidates, frameworks):
    """Attempt bounded merges of already verified, unmodified candidate groups."""
    if not candidates or len(rows) < 8:
        return candidates
    deadline = time.monotonic() + 7
    by_id = {row["id"]: row for row in rows}
    existing = {}
    for index, candidate in enumerate(candidates):
        if candidate["pending"] or len(candidate["groups"]) != 1:
            continue
        group, = candidate["groups"]
        numbers = set(candidate["input_ids"])
        if numbers and numbers == group["assignments"].keys():
            existing[index] = numbers
    mols = {number: molecule(by_id[number]["key"]) for numbers in existing.values() for number in numbers}
    cohorts = defaultdict(set)
    element_keys = {}
    for number, mol in mols.items():
        if time.monotonic() >= deadline:
            return candidates
        scaffold_text = frameworks[by_id[number]["key"]]
        rings = ring_frameworks(mol, include_constituent_rings=True)
        for text in {scaffold_text, *rings.values()}:
            if text not in element_keys:
                element_keys[text] = element_framework(text)
            if key := element_keys[text]:
                cohorts["element", key].add(number)
        for text in bridge_frameworks(mol, rings, allow_long_bridge=True):
            cohorts["bridge", text].add(number)
    ranked = []
    for (kind, template), support in cohorts.items():
        if len(support) < 8:
            continue
        indexes = tuple(index for index, numbers in existing.items() if numbers <= support)
        if len(indexes) < (3 if kind == "bridge" else 1):
            continue
        members = set().union(*(existing[index] for index in indexes))
        if len(members) < 8:
            continue
        heavy = molecule(template).GetNumHeavyAtoms() if kind == "bridge" else 0
        if kind == "bridge" and any(
            atom_variable_count(candidates[i]["groups"][0]) for i in indexes
        ):
            continue
        if kind == "element" and len(indexes) == 1 and atom_variable_count(candidates[indexes[0]]["groups"][0]):
            continue
        ranked.append((-len(members), -heavy, kind, template, indexes))
        if (kind == "element" and len(indexes) >= 2
                and any(candidates[i]["method"] == "fixed_structure" for i in indexes)
                and not any(atom_variable_count(candidates[i]["groups"][0]) for i in indexes)):
            ranked.append((-len(members), 0, "literal", template, indexes))

    checked = set()
    alignments = {}
    consumed, replacements = set(), {}
    bridge_reviews = {}
    for _, _, kind, template, indexes in sorted(ranked):
        if time.monotonic() >= deadline or len(checked) >= 10:
            break
        if consumed.intersection(indexes):
            continue
        signature = kind, indexes, template if kind == "bridge" else ""
        if signature in checked:
            continue
        checked.add(signature)
        selected = sorted(set().union(*(existing[index] for index in indexes)),
                          key=lambda number: (mols[number].GetNumHeavyAtoms(), by_id[number]["key"], number))
        if len({by_id[number]["key"] for number in selected}) < 5:
            continue
        selected_rows = [by_id[number] for number in selected]
        selected_mols = [mols[number] for number in selected]
        if kind == "element" and len({
            tuple(sorted(Counter(atom.GetAtomicNum() for atom in m.GetAtoms() if atom.IsInRing()).items()))
            for m in selected_mols
        }) == 1 and len({frameworks[row["key"]] for row in selected_rows}) == 1:
            # Acyclic O/S variation is still possible where a carbonyl or
            # ether is shared outside the Murcko framework.
            if all(atom.GetAtomicNum() != 16 for m in selected_mols for atom in m.GetAtoms()):
                continue
        group = None
        try:
            with rdBase.BlockLogs():
                if indexes not in alignments:
                    alignments[indexes] = reference_alignment(
                        selected_rows, selected_mols, min(deadline, time.monotonic() + 1.5)
                    )
                alignment = alignments[indexes]
                if kind == "bridge":
                    templates = [molecule(template)]
                elif kind == "element":
                    templates = grown_reference_templates(
                        selected_mols, alignment, min(deadline, time.monotonic() + 1.0), min_atoms=6,
                        include_constituent_rings=True,
                    )
                else:
                    same, limited = scaffold(selected_mols)
                    shared = molecule(same)
                    median_size = selected_mols[len(selected_mols) // 2].GetNumHeavyAtoms()
                    templates = [shared] if (shared and not limited and shared.GetRingInfo().NumRings()
                                             and shared.GetNumHeavyAtoms() >= max(9, .55 * median_size)) else []
                for core in templates:
                    fitted = fit_explicit_layout(
                        selected_rows, selected_mols, core, min(deadline, time.monotonic() + 1.35),
                        alignment, atom_variants=kind == "element", keep_bridge=kind == "bridge"
                    )
                    if not fitted:
                        continue
                    draft, positions = fitted
                    if kind == "bridge":
                        if positions.get("status") != "consistent" or positions.get("unassessed_ids") or positions.get("review_ids"):
                            # Keep verified assignments intact. A failed merge is not an unassigned input.
                            affected = set(positions.get("unassessed_ids", ())) | set(positions.get("review_ids", ()))
                            for index in indexes:
                                ids = sorted(existing[index] & affected) if affected else sorted(existing[index])
                                if ids:
                                    status = "review" if positions.get("status") == "review" else "incomplete"
                                    review = bridge_reviews.setdefault(index, dict(status=status, ids=[]))
                                    review["ids"] = sorted(set(review["ids"]).union(ids))
                            continue
                        # The same numbered ports must describe a genuine
                        # family of different paths, with broad cohort support.
                        if not any(len(parts) >= len(selected) and len(set(parts)) >= 3 for parts in
                                   bridge_details(draft).values()):
                            continue
                    elif kind == "element":
                        variables_count = atom_variable_count(draft)
                        previous = max(atom_variable_count(candidates[i]["groups"][0]) for i in indexes)
                        if (positions["status"] != "consistent" or not 1 <= variables_count <= 4
                                or variables_count < previous
                                or core.GetNumHeavyAtoms() < 0.48 * selected_mols[len(selected_mols) // 2].GetNumHeavyAtoms()):
                            continue
                    elif positions["status"] != "consistent":
                        continue
                    compact = fold_constant_substituents(draft)
                    if coverage(selected_rows, [compact])["exact"]:
                        group = compact
                        break
                    if compact is not draft and coverage(selected_rows, [draft])["exact"]:
                        group = draft
                        break
        except (ValueError, RuntimeError):
            continue
        if group is None:
            continue
        first = indexes[0]
        group["name"] = candidates[first]["groups"][0]["name"]
        replacements[first] = {"id": candidates[first]["id"], "core": group["core"],
                               "input_ids": list(group["assignments"]), "groups": [group],
                               "method": METHODS[kind], "search_limited": False, "alternatives": [], "pending": []}
        consumed.update(indexes)
    for index, review in bridge_reviews.items():
        if index not in consumed:
            replacements[index] = dict(candidates[index], alignment_review=review)
    return [replacements.get(i, item) for i, item in enumerate(candidates)
            if i not in consumed or i in replacements]

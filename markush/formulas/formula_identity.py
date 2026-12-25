"""Summarize observed finite formulas and test equality under site renumbering."""

from rdkit import Chem

from markush.chemistry import (
    ATOM_VALUES,
    ELEMENT_VALUES,
    atom_variable_count,
    chain_length_sites,
    draft_attachment_atoms,
    is_atom_variable,
    labels,
    linked_r_layout,
    molecule,
)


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
    return {
        "formulas": formulas,
        "groups": len(sizes),
        "fixed_atoms": sizes,
        "r_sites": total_sites,
        "combinations": combination_count,
    }


def same_formula(first, second):
    """Compare two finite drawings with their grouped values, allowing renumbering."""
    cores = [molecule(group["core"]) for group in (first, second)]
    a, b = cores
    if a.GetNumAtoms() != b.GetNumAtoms() or a.GetNumBonds() != b.GetNumBonds():
        return False
    if linked_r_layout(a) or linked_r_layout(b) or chain_length_sites(a) or chain_length_sites(b):
        from markush.revisions.mutations import combo_key

        if (
            first["core"] != second["core"]
            or atom_variable_count(first) != atom_variable_count(second)
            or first.get("atom_choices") != second.get("atom_choices")
        ):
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

    expected = terms(
        second,
        {site: site for site in labels(b)},
        {site: site for site in range(1, atom_variable_count(second) + 1)},
    )
    choices = [
        group.get("atom_choices")
        or {f"X{i}": ATOM_VALUES.keys() for i in range(1, atom_variable_count(group) + 1)}
        for group in (first, second)
    ]
    element_choices = [
        {site: {ELEMENT_VALUES[value] for value in values} for site, values in mapping.items()}
        for mapping in choices
    ]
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

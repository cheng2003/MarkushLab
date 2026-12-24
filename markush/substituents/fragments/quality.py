"""Descriptive costs of writing the concrete terms of a verified assignment table."""
from collections import Counter

from rdkit import Chem

from markush.chemistry import LINKED_R_VALUE, is_atom_variable, molecule
from markush.chem.term_semantics import absent_site


def fragment_profile(assignments):
    """Count each oriented, site-specific structure once, even if IDs repeat.

    X values, direct bonds, H and conditional absences do not cost a heavy
    fragment drawing. Count rows independently of structures and ports.
    """
    unique, sizes, by_site = {}, [], Counter()
    parsed = {}
    for parts in assignments.values():
        for term in parts:
            if is_atom_variable(term) or absent_site(term):
                continue
            if term not in parsed:
                named = LINKED_R_VALUE.fullmatch(term)
                mol = molecule(named[2] if named else term)
                if mol is None:
                    raise ValueError("无法核对具体片段。")
                ports = tuple(sorted(a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()))
                site = named[1] if named else ports
                token = site, Chem.MolToSmiles(mol, isomericSmiles=True)
                parsed[term] = token, mol.GetNumHeavyAtoms(), len(ports)
            token, heavy, ends = parsed[term]
            if not heavy:
                continue
            sizes.append(heavy)
            if token not in unique:
                unique[token] = heavy, ends
                by_site[token[0]] += 1
    return dict(rows=len(assignments), occurrences=len(sizes), distinct=len(unique),
                multi_end=sum(ends > 1 for _, ends in unique.values()),
                largest=max(sizes, default=0), max_per_site=max(by_site.values(), default=0),
                total_atoms=sum(heavy for heavy, _ in unique.values()))

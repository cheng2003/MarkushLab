"""Infer candidate drawings from observed boundary and atom-type differences."""

from collections import Counter, defaultdict

from rdkit import Chem, rdBase

from markush.formulas.total_formula import variable_template
from .series_frames import check


def environment(mol):
    return (
        mol,
        [a.GetSymbol() for a in mol.GetAtoms()],
        {a.GetIdx() for a in mol.GetAtoms() if a.GetChiralTag() or a.GetFormalCharge() or a.GetIsotope()},
        [[(b.GetOtherAtomIdx(a.GetIdx()), b.GetBondType()) for b in a.GetBonds()] for a in mol.GetAtoms()],
    )


def _placements(info, query, symbols, degrees):
    mol, values, blocked, neighbours = info
    # Truncated orientations must not influence even the estimated support.
    orders = mol.GetSubstructMatches(query, uniquify=False, maxMatches=65)
    if len(orders) > 64:
        return set()
    options = []
    for order in orders:
        if not blocked.isdisjoint(order):
            continue
        inside = set(order)
        cuts = []
        for i, h in enumerate(order):
            outer = [(j, k) for j, k in neighbours[h] if j not in inside]
            # Extra internal bonds, multiple substituents on one atom and
            # non-aromatic pi bonds require another hypothesis. An aromatic
            # boundary still has to pass the real Kekulé cut and rebuild.
            if len(neighbours[h]) - len(outer) != degrees[i] or len(outer) > 1:
                break
            if outer:
                if outer[0][1] not in (Chem.BondType.SINGLE, Chem.BondType.AROMATIC):
                    break
                cuts.append(i)
        else:
            changes = frozenset((i, values[h]) for i, h in enumerate(order) if values[h] != symbols[i])
            if 0 < len(cuts) <= 8 and len(changes) <= 5:
                options.append((frozenset(cuts), changes))
    return options


def _cost(pair):
    return len(pair[0]) + 2 * len(pair[1]), sorted(pair[0]), sorted(pair[1])


def _layouts(bags, deadline):
    counts = Counter(o for bag in bags for o in set(bag))
    seen = set()
    for seed in sorted(counts, key=lambda p: (-counts[p], _cost(p)))[:3]:
        sites, variants = seed
        while len(sites) <= 8 and len(variants) <= 5:
            check(deadline)
            if (sites, variants) in seen:
                break
            seen.add((sites, variants))
            remaining = []
            hits = unique = 0
            for bag in bags:
                n = sum(a <= sites and b <= variants for a, b in bag)
                if n:
                    hits += 1
                    unique += n == 1
                elif bag:
                    remaining.append(bag)
            if hits >= len(bags) * 0.32:
                yield hits, unique, sites, variants
            if not remaining:
                break
            additions = Counter(p for bag in remaining for p in {(a - sites, b - variants) for a, b in bag})
            extra, changes = min(additions, key=lambda p: (_cost(p)[0] / additions[p], _cost(p)))
            sites |= extra
            variants |= changes


def _draw(template, sites, variants):
    rw = Chem.RWMol(template)
    for j, i in enumerate(sorted(sites), 1):
        dummy = Chem.Atom(0)
        dummy.SetAtomMapNum(j)
        rw.AddBond(i, rw.AddAtom(dummy), Chem.BondType.SINGLE)
    values = defaultdict(set)
    for i, value in variants:
        values[i].add(value)
    domains = {}
    for j, i in enumerate(sorted(values), 1):
        atom = rw.GetAtomWithIdx(i)
        atom.SetAtomMapNum(j)
        choices = values[i] | {atom.GetSymbol()}
        if atom.GetIsAromatic() and "C" in choices:
            atom.SetAtomicNum(6)
        atom.SetNumExplicitHs(0)
        atom.SetNoImplicit(False)
        domains[f"X{j}"] = sorted(choices)
    Chem.SanitizeMol(rw)
    group = {"core": Chem.MolToSmiles(rw)}
    if domains:
        group.update(x_sites=len(domains), atom_choices=domains)
    return group


def drawings(template, panel, deadline):
    """Row support is a search heuristic, never a verified assignment."""
    symbols = [a.GetSymbol() for a in template.GetAtoms()]
    degrees = [a.GetDegree() for a in template.GetAtoms()]
    query = variable_template(template)
    bags = []
    for info in panel:
        check(deadline)
        bags.append(_placements(info, query, symbols, degrees))
    with rdBase.BlockLogs():
        for hits, unique, sites, variants in _layouts(bags, deadline):
            try:
                group = _draw(template, sites, variants)
            except (RuntimeError, ValueError):
                continue
            fixed = len(symbols) - group.get("x_sites", 0)
            if fixed >= 6:
                yield hits, unique, fixed, len(sites), group

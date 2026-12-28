"""Bounded connected subgraphs from recurring rings and their linkers.

Only hypotheses are sampled. No input numbers, assignment evidence or scores
from this stage are reused by inverse matching.
"""

from collections import defaultdict
from time import monotonic

from rdkit import Chem, rdBase

from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import ring_atom_systems
from markush.formulas.total_formula import variable_template


def spread(items, limit):
    """Deterministic systematic sample of an already sorted, distinct series."""
    if len(items) <= limit:
        return items
    return [items[i * (len(items) - 1) // (limit - 1)] for i in range(limit)]


def check(deadline):
    checkpoint()
    if monotonic() >= deadline:
        raise TimeoutError


def _fragment(mol, ids):
    return Chem.MolFragmentToSmiles(mol, sorted(ids), isomericSmiles=True)


def _neighbours(mol, ids):
    return {a.GetIdx() for i in ids for a in mol.GetAtomWithIdx(i).GetNeighbors()} - ids


def _blocks(mol):
    # A constituent ring may be shared even when the entire polycycle is not.
    # Grow through whole aromatic rings, never isolated aromatic atoms.
    rings = ring_atom_systems(mol) + [set(r) for r in mol.GetRingInfo().AtomRings()]
    forbidden = {a.GetIdx() for a in mol.GetAtoms() if a.GetChiralTag()}
    for bond in mol.GetBonds():
        if bond.GetStereo():
            forbidden.update((bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()))
    units = defaultdict(list)
    for ring in rings:
        if ring & forbidden or len(ring) > 48:
            continue
        for i in ring:
            units[i].append(ring)
    for atom in mol.GetAtoms():
        i = atom.GetIdx()
        if i not in forbidden and not atom.GetIsAromatic():
            units[i].append({i})
    return rings, forbidden, units


def _extensions(mol, ids, units):
    seen = set()
    for i in sorted(_neighbours(mol, ids)):
        for block in units.get(i, ()):
            more = frozenset(ids | block)
            if more not in seen and len(more) <= 48:
                seen.add(more)
                yield more


def _roots(mol, deadline):
    rings, forbidden, units = _blocks(mol)
    roots = {frozenset(r) for r in rings if 5 <= len(r) <= 48 and r.isdisjoint(forbidden)}
    for a in mol.GetAtoms():
        if a.IsInRing() or a.GetAtomicNum() == 6 or a.GetIdx() in forbidden:
            continue
        check(deadline)
        ids = {a.GetIdx()}
        for _ in range(3):
            ids.update(
                i
                for i in _neighbours(mol, ids)
                if i not in forbidden and not mol.GetAtomWithIdx(i).IsInRing()
            )
        if 5 <= len(ids) <= 24:
            roots.add(frozenset(ids))
    for root in sorted(roots, key=lambda r: (-len(r), sorted(r)))[:32]:
        yield root, units


def _support(text, panel, cache):
    if text not in cache:
        core = Chem.MolFromSmiles(text)
        if not core:
            return 0, 0
        variant = variable_template(core)
        exact = sum(m.HasSubstructMatch(core) for m in panel)
        possible = sum(m.HasSubstructMatch(variant) for m in panel)
        cache[text] = exact, possible
    return cache[text]


def _grow(mol, ids, units, panel, cache, flexible, deadline):
    initial = _support(_fragment(mol, ids), panel, cache)[flexible]
    if initial < len(panel) * 0.34:
        return
    for _ in range(12):
        check(deadline)
        yield _fragment(mol, ids), len(ids)
        choices = []
        for more in _extensions(mol, ids, units):
            check(deadline)
            key = _fragment(mol, more)
            exact, possible = _support(key, panel, cache)
            hits = possible if flexible else exact
            if hits >= max(initial * 0.80, len(panel) * 0.34):
                choices.append((hits, len(more), exact, key, sorted(more)))
        if not choices:
            break
        ids = frozenset(max(choices)[-1])


def frames(panel, deadline):
    """Keep frequent and larger hypotheses on separate shortlists."""
    roots = defaultdict(list)
    cache = {}
    with rdBase.BlockLogs():
        for mol in spread(panel, 28):
            seen = set()
            for ids, units in _roots(mol, deadline):
                text = _fragment(mol, ids)
                if text not in seen:
                    roots[text].append((mol, ids, units))
                    seen.add(text)
        keys = sorted(roots, key=lambda s: (-len(roots[s]), -len(roots[s][0][1]), s))
        result = {}
        for text in keys[:72]:
            check(deadline)
            if len(roots[text]) < 2:
                continue
            for mol, ids, units in spread(roots[text], 3):
                for flexible in (False, True):
                    for key, size in _grow(mol, ids, units, panel, cache, flexible, deadline):
                        exact, possible = cache[key]
                        result[key] = size, exact, possible
        scores = (
            lambda k: (-result[k][2], -result[k][0], -result[k][1], k),
            lambda k: (-result[k][0] * result[k][1], -result[k][1], k),
            lambda k: (-result[k][0] * result[k][2], -result[k][2], k),
            lambda k: (-result[k][1], -result[k][0], k),
        )
        seen = set()
        for group in zip(*(sorted(result, key=f)[:45] for f in scores), strict=True):
            for key in group:
                if key not in seen:
                    seen.add(key)
                    yield Chem.MolFromSmiles(key)

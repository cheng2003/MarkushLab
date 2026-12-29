"""Certify a single exchange of two simple saturated paths with fixed end atoms."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from rdkit import Chem

from .rebuild import ASSIGNMENT_TERM

_ORIGIN = "_lock_source_index"
# A standalone replay of a listed combination must also be able to verify it.
# Search scopes explicitly opt in or out, including when replaying an old job.
path_search = ContextVar("path_search", default=None)


@contextmanager
def path_policy(enabled):
    token = path_search.set(enabled)
    try:
        yield
    finally:
        path_search.reset(token)


def respect_search_policy(search):
    """Only an opted-in drawing may discover new assignments under this rule."""

    @wraps(search)
    def invoke(*args, **kwargs):
        if path_search.get() is not None:
            return search(*args, **kwargs)
        with path_policy(False):
            return search(*args, **kwargs)

    return invoke


def _step(atom):
    return (
        atom.GetDegree() == 2
        and not atom.GetIsAromatic()
        and not atom.GetFormalCharge()
        and not atom.GetNumRadicalElectrons()
        and not atom.GetChiralTag()
        and not atom.GetIsotope()
        and not atom.GetAtomMapNum()
        and all(b.GetBondType() == Chem.BondType.SINGLE and not b.GetStereo() for b in atom.GetBonds())
    )


def _arms(graph, start, end):
    for neighbor in graph.GetAtomWithIdx(start).GetNeighbors():
        path = []
        prev, current = start, neighbor.GetIdx()
        while current not in (start, end):
            atom = graph.GetAtomWithIdx(current)
            if not _step(atom):
                break
            path.append(current)
            prev, current = current, next(a.GetIdx() for a in atom.GetNeighbors() if a.GetIdx() != prev)
        if current == end and path:
            yield tuple(path)


def _role(graph, core, arm, ends):
    atoms = [graph.GetAtomWithIdx(i) for i in arm]
    if all(a.HasProp(_ORIGIN) and not a.HasProp(ASSIGNMENT_TERM) for a in atoms):
        for a in atoms:
            src = core.GetAtomWithIdx(a.GetIntProp(_ORIGIN))
            if not _step(src) or any(not n.GetAtomicNum() for n in src.GetNeighbors()):
                return None
        return "fixed"
    if not all(a.HasProp(ASSIGNMENT_TERM) and not a.HasProp(_ORIGIN) for a in atoms):
        return None
    term = atoms[0].GetProp(ASSIGNMENT_TERM)
    name, sep, _ = term.partition("=")
    if not sep or not name.startswith("R") or not name[1:].isdigit():
        return None
    # A *whole* two-port term directly joining these same scaffold atoms.
    if {
        a.GetIdx()
        for a in graph.GetAtoms()
        if a.HasProp(ASSIGNMENT_TERM) and a.GetProp(ASSIGNMENT_TERM) == term
    } != set(arm):
        return None
    ports = [a for a in core.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == int(name[1:])]
    if len(ports) == 1 and {n.GetIdx() for n in ports[0].GetNeighbors()} == ends:
        return name
    return None


def exchanged_paths(graph, core, proposals):
    """Prove a bijection of all observed mappings, leaving every other atom in place."""
    if len(proposals) != 2 or path_search.get() is False:
        return None
    first, second = proposals
    a, b = dict(first), dict(second)
    changed = {i for i in a if a[i] != b.get(i)}
    if a.keys() != b.keys() or len(changed) != 2:
        return None
    if any(core.GetAtomWithIdx(i).GetAtomMapNum() for i in changed):
        return None
    ends = [
        x.GetIdx()
        for x in graph.GetAtoms()
        if x.HasProp(_ORIGIN) and x.GetIntProp(_ORIGIN) in changed and not x.HasProp(ASSIGNMENT_TERM)
    ]
    if len(ends) != 2 or graph.GetBondBetweenAtoms(*ends):
        return None
    # Exchanging the arms must never also exchange their attachment atoms.
    if len({tuple(o[i] for i in ends) for orders in proposals.values() for o in orders}) != 1:
        return None
    arms = list(_arms(graph, *ends))
    if len(arms) != 2:
        return None
    left, right = arms
    if len(left) != len(right) or not set(left).isdisjoint(right):
        return None
    roles = {_role(graph, core, arm, changed) for arm in arms}
    if None in roles or "fixed" not in roles:
        return None
    swap = list(range(graph.GetNumAtoms()))
    for i, j in zip(left, right, strict=True):
        x, y = graph.GetAtomWithIdx(i), graph.GetAtomWithIdx(j)
        if (x.GetAtomicNum(), x.GetTotalNumHs()) != (y.GetAtomicNum(), y.GetTotalNumHs()):
            return None
        swap[i], swap[j] = j, i
    if {tuple(order[i] for i in swap) for order in proposals[first]} != proposals[second]:
        return None
    regions = {tuple(sorted(o[i] for i in left)) for orders in proposals.values() for o in orders}
    if len(regions) != 2 or len(set().union(*regions)) != 2 * len(left):
        return None
    return dict(site=next(iter(roles - {"fixed"}), None), arms=[list(r) for r in sorted(regions)])

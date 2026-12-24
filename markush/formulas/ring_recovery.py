"""Second pass for common rings hidden by different peripheral ring systems.

Inspired by SpaceExpander's strict/relaxed MCS search. Here an isotope is
only a temporary class ID on a copy. Neither the typed graph nor an MCS
mapping is allowed to supply assignments or a stereochemical decision.
"""
from time import monotonic

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFMCS
from rdkit.Chem.rdFingerprintGenerator import GetMorganGenerator

from markush.chemistry import molecule
from markush.revisions.validation import consistent_reference
from markush.chem.term_semantics import CandidateSearchLimit
from .topology_candidates import _columns, _draw, _element_class, _tick, _TrialLimit, _validate


class _Budget(rdFMCS.MCSProgress):
    def __init__(self, deadline):
        super().__init__()
        self.end = deadline

    def __call__(self, stats, parameters):
        return monotonic() < self.end


def _typed(mol, codes):
    graph = Chem.Mol(mol)
    for atom in graph.GetAtoms():
        # Ring/chain, aromaticity, charge, isotopes and protected centres
        # remain distinct. Only the existing supported atom families vary.
        key = (atom.IsInRing(), _element_class(atom))
        atom.SetIsotope(codes.setdefault(key, len(codes)+1))
    return graph


def _diverse_seeds(typed, limit, deadline):
    """MaxMin over typed neighbourhoods, starting with the smallest molecule.

    Size quantiles alone can miss a rare change of terminal ring size.
    Fingerprints guide this search only. Even collisions or identical
    fingerprints do not exempt any molecule from the full graph checks.
    """
    if len(typed) <= limit:
        return typed
    generator = GetMorganGenerator(radius=2, fpSize=2048)
    fps = []
    for graph in typed:
        _tick(deadline)
        fps.append(generator.GetFingerprint(
            graph, customAtomInvariants=[atom.GetIsotope() for atom in graph.GetAtoms()]))
    chosen = [min(range(len(typed)), key=lambda i: typed[i].GetNumAtoms())]
    distances = [1.0] * len(typed)
    while len(chosen) < limit:
        _tick(deadline)
        similarities = DataStructs.BulkTanimotoSimilarity(fps[chosen[-1]], fps)
        distances = [min(d, 1-s) for d, s in zip(distances, similarities, strict=True)]
        farthest = max(distances)
        if not farthest:
            break
        chosen.append(distances.index(farthest))
    return [typed[i] for i in chosen]


def _shared_atoms(mols, deadline, deep, trace):
    codes = {}
    typed = [_typed(m, codes) for m in mols]
    seeds = _diverse_seeds(typed, 32 if deep else 12, deadline)
    if len(seeds) < 2:
        return None
    params = rdFMCS.MCSParameters()
    params.AtomTyper = rdFMCS.AtomCompare.CompareIsotopes
    params.BondTyper = rdFMCS.BondCompare.CompareOrderExact
    for compare in (params.AtomCompareParameters, params.BondCompareParameters):
        compare.RingMatchesRingOnly = True
        compare.CompleteRingsOnly = True
    params.Timeout = 4 if deep else 1
    params.ProgressCallback = _Budget(deadline)
    trace["seeds"] = len(seeds)
    _tick(deadline)
    result = rdFMCS.FindMCS(seeds, params)
    if result.canceled:
        raise TimeoutError
    if not result.queryMol or result.numAtoms < 7:
        return None
    trace["atoms"] = result.numAtoms
    retained = {}
    for mol, graph in zip(mols, typed, strict=True):
        _tick(deadline)
        matches = graph.GetSubstructMatches(result.queryMol, uniquify=True, maxMatches=2)
        if len(matches) != 1:
            trace["ambiguous" if matches else "incompatible"] = True
            return None
        keep = set(matches[0])
        # A second ring sharing atoms with the MCS must never be cut open.
        if any(bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE
               for bond in mol.GetBonds() if (bond.GetBeginAtomIdx() in keep) != (bond.GetEndAtomIdx() in keep)):
            trace["boundary"] = True
            return None
        if not any(mol.GetAtomWithIdx(i).IsInRing() for i in keep):
            return None
        retained[mol] = keep
    return retained


def recover_core(records, candidates, deadline, *, deep, trace):
    """Try one supplementary intact-ring drawing, retaining the strict search."""
    from markush.chemistry import MAX_ROWS

    if (not 2 <= len(records) <= MAX_ROWS or any(r['problems'] or not r['key'] for r in records)
            or len({r["id"] for r in records}) != len(records)):
        return None
    try:
        by_key = {}
        for key in sorted({r['key'] for r in records}):
            _tick(deadline)
            mol = molecule(key)
            if not mol or mol.GetRingInfo().NumRings() < 2 or len(Chem.GetMolFrags(mol)) != 1:
                return None
            by_key[key] = mol
        if len(by_key) < 2:
            return None
        if any(m.GetNumAtoms() > (200 if deep else 128) for m in by_key.values()):
            trace["size_limit"] = True
            return None
        minimum = min(sum(a.IsInRing() for a in mol.GetAtoms()) for mol in by_key.values())
        current = max((sum(a.IsInRing() and a.GetAtomicNum() > 0
                           for a in molecule(c['group']['core']).GetAtoms())
                       for c in candidates if consistent_reference(c['alignment'])), default=0)
        if minimum <= current:
            return None
        ordered = sorted(records, key=lambda r: (-by_key[r['key']].GetNumHeavyAtoms(), r['key'], r['id']))
        mols = list(dict.fromkeys(by_key[r['key']] for r in ordered))
        with rdBase.BlockLogs():
            retained = _shared_atoms(mols, deadline, deep, trace)
            if not retained:
                return None
            columns = _columns(mols, "atoms", False, 512 if deep else 128, deadline, retained=retained)
            proposal = columns and _draw(*columns, "atoms")
        if not proposal:
            return None
        _, group = proposal
        if any(c["group"]["core"] == group["core"] and consistent_reference(c["alignment"])
               for c in candidates):
            return None
        alignment = _validate(group, ordered, deadline, trace, ordered[0]['id'])
        _tick(deadline)
        if alignment:
            trace["refitted"] = len(ordered)
            return group, alignment
    except TimeoutError:
        trace["timeout"] = True
    except _TrialLimit as error:
        trace[str(error)] = True
    except CandidateSearchLimit:
        trace["search_limited"] = True
    except (ValueError, RuntimeError):
        trace["calculation_failed"] = True
    return None

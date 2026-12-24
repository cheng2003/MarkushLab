"""Suggest intact, literal ring systems from RDKit's Scaffold Network.

A network edge removes one peripheral ring. A node found in a sample
is only a proposal. search_templates still fits the entire input, then
checks assignments, reconstruction, stereochemistry and claim scope.
"""
from time import monotonic

from rdkit import Chem
from rdkit.Chem.Scaffolds import rdScaffoldNetwork as network


def shared_scaffolds(mols, deadline, trace, *, deep=False):
    if not mols or any(m.GetRingInfo().NumRings() < 2 for m in mols):
        return []
    # Limit work before entering C++ (no progress callback). The input
    # order here is deterministic, sorted by size and canonical key.
    seeds = {}
    for mol in mols:
        if monotonic() >= deadline:
            trace["timeout"] = True
            return []
        if mol.GetRingInfo().NumRings() <= 6 and mol.GetNumHeavyAtoms() <= 90:
            seeds.setdefault(Chem.MolToSmiles(mol), mol)
            if len(seeds) >= (32 if deep else 12):
                break
    if not seeds:
        trace["skipped_size"] = True
        return []
    params = network.ScaffoldNetworkParams()
    params.flattenChirality = False
    params.flattenIsotopes = False
    params.flattenKeepLargest = False
    params.includeGenericScaffolds = False
    params.includeScaffoldsWithAttachments = False
    params.includeScaffoldsWithoutAttachments = True
    params.collectMolCounts = True
    trace["seeds"] = len(seeds)
    graph = network.CreateScaffoldNetwork(list(seeds.values()), params)
    trace["nodes"] = len(graph.nodes)
    hits = []
    for text, support in zip(graph.nodes, graph.molCounts, strict=True):
        if monotonic() >= deadline:
            trace["timeout"] = True
            break
        if support != len(seeds) or "." in text or "*" in text:
            continue
        core = Chem.MolFromSmiles(text)
        if core and core.GetNumHeavyAtoms() >= 7 and core.GetRingInfo().NumRings() >= 2:
            hits.append((-core.GetNumHeavyAtoms(), text))
    # Only intact multi-ring cores are new here. Retain the legacy budget
    # for all other sources, including fused and stereogenic alternatives.
    limit = 8 if deep else 4
    trace["truncated"] = max(0, len(hits)-limit)
    return [text for _, text in sorted(hits)[:limit]]

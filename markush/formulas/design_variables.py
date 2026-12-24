"""Lossless annotations on audited drawings. No new combinations are licensed here."""
from collections import defaultdict
from functools import lru_cache

from rdkit import Chem

from markush.chemistry import (ATOM_VARIABLE, LINKED_R_VALUE, atom_variable_count, chain_length_sites,
                        core_site_labels, molecule, validated_formula_smiles)


def _values(group):
    """Index ordinary terminal fragments without conflating H, a vacancy and a bond."""
    @lru_cache(maxsize=512)
    def terminal(term):
        if ATOM_VARIABLE.fullmatch(term) or LINKED_R_VALUE.fullmatch(term):
            return None
        mol = molecule(term)
        if not mol:
            return None
        ports = [atom for atom in mol.GetAtoms() if not atom.GetAtomicNum()]
        if len(ports) != 1 or ports[0].GetDegree() != 1:
            return None
        port = ports[0]
        index = port.GetAtomMapNum()
        neighbour = port.GetNeighbors()[0]
        if not mol.GetNumHeavyAtoms():
            if neighbour.GetAtomicNum() != 1 or neighbour.GetIsotope() or mol.GetNumAtoms() != 2:
                return None
            return index, None, False
        port.SetAtomMapNum(0)
        # A fragment attached through a ring may include extra side chains.
        # Preserve its R label and existing split references in that case.
        whole_ring = neighbour.IsInRing() and all(a.IsInRing() for a in mol.GetAtoms() if a.GetAtomicNum())
        return index, Chem.MolToSmiles(mol, isomericSmiles=True), whole_ring

    columns = defaultdict(dict)
    for key, parts in group["assignments"].items():
        for term in parts:
            data = terminal(term)
            if data is not None:
                slot, value, cyclic = data
                columns[slot][key] = (value, cyclic)
    return {slot: rows for slot, rows in columns.items() if len(rows) == len(group["assignments"])}


def pendant_rings(group):
    """Name only single-bonded positions consisting exclusively of ring atoms."""
    if group.get("sub_definitions") or group.get("partial_evidence"):
        return None
    graph = molecule(group["core"])
    labels = core_site_labels(graph)
    if not labels:
        return None
    slots = {a.GetAtomMapNum(): a for a in graph.GetAtoms()
             if not a.GetAtomicNum() and a.GetDegree() == 1 and a.GetBonds()[0].GetBondType() == Chem.BondType.SINGLE}
    if not slots:
        return None
    named = []
    available = iter(f"环{letter}" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if "环"+letter not in labels.values())
    for index, rows in sorted(_values(group).items()):
        if (index not in slots or labels[index] != f"R{index}" or not all(v[1] for v in rows.values())
                or len(set(rows.values())) < 2):
            continue
        label = next(available, None)
        if not label:
            break
        slots[index].SetProp("atomLabel", label)
        named.append(label)
    if named:
        return {**group, "core": validated_formula_smiles(graph, atom_variable_count(group))}


def observed_patterns(group):
    """Describe the exact observed (R)m masks, never turn a sparse set into an interval."""
    graph = molecule(group["core"])
    labels = core_site_labels(graph)
    attached = {a.GetAtomMapNum(): a.GetNeighbors()[0].GetIdx() for a in graph.GetAtoms()
                if not a.GetAtomicNum() and a.GetDegree() == 1 and a.GetNeighbors()[0].IsInRing()
                and a.GetBonds()[0].GetBondType() == Chem.BondType.SINGLE
                and labels.get(a.GetAtomMapNum()) == f"R{a.GetAtomMapNum()}"}
    if len(attached) < 2:
        return []
    columns = _values(group)
    found = []
    seen = set()
    for ring in graph.GetRingInfo().AtomRings():
        domains = defaultdict(list)
        for number, anchor in sorted(attached.items()):
            if anchor not in ring or number not in columns:
                continue
            values = {value for value, _ in columns[number].values()}
            if None not in values or len(values) < 2:
                continue
            domains[tuple(sorted(values-{None}))].append(number)
        for values, sites in domains.items():
            if len(sites) < 2 or len({attached[i] for i in sites}) != len(sites) or tuple(sites) in seen:
                continue
            seen.add(tuple(sites))
            examples = defaultdict(list)
            for key in group["assignments"]:
                occupied = tuple(labels[i] for i in sites if columns[i][key][0] is not None)
                examples[occupied].append(key)
            masks = sorted(examples, key=lambda mask: (len(mask), mask))
            found.append(dict(sites=[labels[i] for i in sites], counts=sorted({len(m) for m in masks}),
                              values=list(values[:8]), value_count=len(values), mask_count=len(masks),
                              masks=[dict(positions=list(m), n=len(examples[m]), ids=examples[m][:5])
                                     for m in masks[:16]]))
    return found


def annotated_scope(summary, group):
    labels = core_site_labels(group["core"])
    rings = sorted(v for v in labels.values() if v.startswith("环"))
    if rings:
        summary["ring_variables"] = rings
    chains = chain_length_sites(molecule(group["core"]))
    if chains:
        summary["repeats"] = [dict(label=labels[i], lower=a, upper=b) for i,(a,b,_) in sorted(chains.items())]
    if patterns := observed_patterns(group):
        summary["position_patterns"] = patterns


def mapping_differences(records, group, alignment):
    """Offer local source projections for review without selecting an orientation."""
    from markush.substituents.review.assignment_trace import input_assignment_trace

    flagged = set(alignment["review_ids"])
    examples = []
    for row in records:
        if row["id"] not in flagged:
            continue
        assignment, = input_assignment_trace(row, {"groups":[group]})["assignments"]
        for term in assignment["terms"]:
            if term.get("alignment") != "ambiguous" or not term.get("mapping_examples"):
                continue
            views = [dict(atoms=proj["atom_indices"], anchors=proj["attachment_atoms"])
                     for proj in term["mapping_examples"]]
            examples.append(dict(id=row["id"], site="、".join(term["sites"]), count=term["mapping_count"],
                                 projections=views))
            break
        if len(examples) == 3:
            break
    return examples

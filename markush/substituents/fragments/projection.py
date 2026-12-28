"""Project whole, oriented variable regions onto a single source molecule.

The canonical drawing uses local port numbers. Atom and bond indices belong
only to a particular occurrence, never to the shared fragment dictionary.
"""
from collections import defaultdict
from dataclasses import dataclass
import json

from rdkit import Chem

from markush.substituents.review.assignment_trace import MAX_ALIGNMENTS, _term_details, _term_on, _trace_assignment
from markush.substituents.matching.ring_positions import equivalent_ring
from markush.substituents.matching.direct_ports import direct_port
from markush.substituents.matching.aromatic_boundary import single_cut_form
from markush.chemistry import (atom_variable_count, identity, linked_r_layout, molecule,
                        rebuild_molecule)
from markush.substituents.matching.linked_topology import variable_networks


class Unresolved(ValueError):
    """Evidence cannot establish one physical boundary."""


def slot_order(slot):
    return slot[0], int(slot[1:])


@dataclass(frozen=True)
class Region:
    slots: tuple
    kind: str
    # (internal slot, anchor on the explicit drawing, external port)
    ends: tuple


def regions(formula):
    core = molecule(formula["core"])
    layout = linked_r_layout(core)
    result = []
    for network in variable_networks(layout):
        slots = (network.root, *(edge.far_site for edge in network.graph.edges))
        ends = tuple((s, p["atom_index"], p["port"]) for s in slots for p in layout[s]
                     if p["atom_index"] is not None)
        atoms = [a for a in core.GetAtoms() if not a.GetAtomicNum() and f"R{a.GetAtomMapNum()}" in slots]
        kind = ("ring" if any(a.IsInRing() for a in atoms) else
                "branch" if any(a.GetDegree() > 2 for a in atoms) else
                "bridge" if len(ends) > 1 else "chain")
        result.append(Region(slots, kind, ends))
    for a in core.GetAtoms():
        number = a.GetAtomMapNum()
        if not a.GetAtomicNum():
            slot = f"R{number}"
            if slot not in layout:
                result.append(Region((slot,), "terminal", tuple((slot, n.GetIdx(), number)
                                                              for n in a.GetNeighbors())))
        elif 1 <= number <= atom_variable_count(formula):
            result.append(Region((f"X{number}",), "atom", ()))
    return result


def _combined(base, details):
    """An observed bridge between ordinary sites owns one contiguous fragment."""
    groups = list(base)
    for term in details:
        if len(term["slots"]) < 2:
            continue
        involved = [g for g in groups if set(g.slots).intersection(term["slots"])]
        if len(involved) > 1:
            slots = tuple(sorted((s for g in involved for s in g.slots), key=slot_order))
            ends = tuple(p for g in involved for p in g.ends)
            groups = [g for g in groups if g not in involved] + [Region(slots, "joint", ends)]
    return groups


def _matches(product, source):
    query = Chem.RemoveHs(product)
    Chem.AssignStereochemistry(query, cleanIt=True, force=True)
    if source.GetNumAtoms() != query.GetNumAtoms() or source.GetNumBonds() != query.GetNumBonds():
        raise Unresolved("source_mismatch")
    limit = min(MAX_ALIGNMENTS, max(128, 65536 // max(1, query.GetNumAtoms())))
    matches = source.GetSubstructMatches(query, useChirality=True, uniquify=False, maxMatches=limit+1)
    if not matches or len(matches) > limit:
        raise Unresolved("alignment_limit" if matches else "source_mismatch")
    return query, matches


def _short(source, anchors, terms):
    if not terms:
        raise Unresolved("missing_terms")
    item = terms[0]
    if len(terms) > 1:
        if len(anchors) == 1:
            # A verified path of zero repeats can end at the anchor's own H.
            terminal = [t for t in terms if t["kind"] == "hydrogen"]
            if len(terminal) > 1 or any(t["kind"] not in ("hydrogen", "repeat_zero", "single_bond")
                                        for t in terms):
                raise Unresolved("unproven_short_value")
            if terminal:
                item = terminal[0]
        elif not all(t["kind"].endswith("_bond") or t["kind"] == "repeat_zero" for t in terms):
            raise Unresolved("unproven_short_value")
    ports = [dict(slot=s, anchor=a) for s, a in anchors]
    if item["kind"] == "absent" and item.get("condition"):
        return dict(kind="not_applicable", condition=item["condition"], structure=None), dict(
            atom_map=[], bond_map=[], ports=ports)
    if len(anchors) == 1 and item["kind"] in ("hydrogen", "repeat_zero"):
        if not source.GetAtomWithIdx(anchors[0][1]).GetTotalNumHs():
            raise Unresolved("missing_hydrogen")
        info = dict(kind="hydrogen", structure="[H][*:1]")
        if len(terms) > 1:
            info["ends"] = [dict(slot=anchors[0][0], order="SINGLE")]
        return info, dict(atom_map=[], bond_map=[], ports=ports)
    if len(anchors) == 2 and (item["kind"].endswith("_bond") or item["kind"] == "repeat_zero"):
        bond = source.GetBondBetweenAtoms(anchors[0][1], anchors[1][1])
        if bond:
            symbol = {"SINGLE": "", "DOUBLE": "=", "TRIPLE": "#", "AROMATIC": ":"}[str(bond.GetBondType())]
            return dict(kind="direct", structure=f"[*:1]{symbol}[*:2]", order=str(bond.GetBondType())), dict(
                atom_map=[], bond_map=[bond.GetIdx()], ports=ports)
    raise Unresolved("unproven_short_value")


def _cut(source, atoms, boundaries):
    """Cut only the fixed exterior, preserving stereo and the labelled dummy ends."""
    marked = Chem.Mol(source)
    for atom in marked.GetAtoms():
        atom.SetAtomMapNum(0)
    indices = [b for _, _, b in boundaries]
    if len(set(indices)) != len(indices):
        raise Unresolved("duplicate_boundary")
    if any(source.GetBondWithIdx(i).GetIsAromatic() for i in indices):
        shared = (source.GetBondBetweenAtoms(boundaries[0][1], boundaries[1][1])
                  if len(indices) == 2 and boundaries[0][1] != boundaries[1][1] else None)
        form = single_cut_form(marked, indices) if shared and shared.GetIsAromatic() else None
        if form is not None:
            marked = form
        else:
            Chem.Kekulize(marked, clearAromaticFlags=True)
    if indices:
        marked = Chem.FragmentOnBonds(marked, indices, dummyLabels=[(i, i) for i in range(1, len(indices)+1)])
    mapping = []
    pieces = Chem.GetMolFrags(marked, asMols=True, sanitizeFrags=False, fragsMolAtomMapping=mapping)
    n = source.GetNumAtoms()
    for piece, origins in zip(pieces, mapping, strict=True):
        if {i for i in origins if i < n} != atoms:
            continue
        for a in piece.GetAtoms():
            if origins[a.GetIdx()] >= n:
                a.SetAtomMapNum(a.GetIsotope())
                a.SetIsotope(0)
        if len(atoms) == 1:
            # An isolated aromatic atom has no ring after cutting. Normalize
            # its display-only Kekulé orders in local port order, retaining
            # the actual aromatic bonds and their exact source endpoints.
            aromatic = sorted((a.GetAtomMapNum(), a.GetBonds()[0]) for a in piece.GetAtoms()
                              if not a.GetAtomicNum() and a.GetAtomMapNum()
                              and source.GetBondWithIdx(indices[a.GetAtomMapNum()-1]).GetIsAromatic())
            orders = sorted(b.GetBondTypeAsDouble() for _, b in aromatic)
            if orders == [1, 2]:
                aromatic[0][1].SetBondType(Chem.BondType.SINGLE)
                aromatic[1][1].SetBondType(Chem.BondType.DOUBLE)
        if Chem.SanitizeMol(piece, catchErrors=True):
            raise Unresolved("invalid_fragment")
        text = Chem.MolToSmiles(piece, isomericSmiles=True)
        order = json.loads(piece.GetProp("_smilesAtomOutputOrder"))
        atom_map = [origins[i] if origins[i] < n else None for i in order]
        canonical = molecule(text)
        if not canonical or len(atom_map) != canonical.GetNumAtoms():
            raise Unresolved("canonical_mapping")
        bond_map = []
        for b in canonical.GetBonds():
            u, v = b.GetBeginAtom(), b.GetEndAtom()
            if not u.GetAtomicNum() or not v.GetAtomicNum():
                dummy = u if not u.GetAtomicNum() else v
                bond_map.append(indices[dummy.GetAtomMapNum()-1])
            else:
                bond_map.append(source.GetBondBetweenAtoms(atom_map[u.GetIdx()], atom_map[v.GetIdx()]).GetIdx())
        ports = [dict(port=i, slot=s, anchor=a, bond=b) for i, (s, a, b) in enumerate(boundaries, 1)]
        bonds = [source.GetBondWithIdx(i) for i in indices]
        return dict(kind="structure", structure=text, ends=[
            dict(slot=s, order=str(b.GetBondType()), stereo=str(b.GetStereo()))
            for (s, _, _), b in zip(boundaries, bonds, strict=True)
        ]), dict(atom_map=atom_map, bond_map=bond_map, ports=ports)
    raise Unresolved("disconnected_fragment")


def _anchor_stereo(query, external, ranks, core, hydrogen_centers):
    # Orient the parity by the fixed scaffold and explicit ports, never by
    # incidental source order or CIP priorities of unrelated substituents.
    result = []
    for index, (_, anchor) in enumerate(external):
        atom = query.GetAtomWithIdx(anchor)
        if atom.GetChiralTag() == Chem.ChiralType.CHI_UNSPECIFIED:
            continue
        order = []
        root = atom.GetIntProp("_lock_source_index")
        # Removing a labelled H can flip the tetrahedral tag. Use the tag
        # and neighbour order from the same, fully labelled graph together.
        atom = hydrogen_centers.get(root, atom)
        if atom.GetChiralTag() == Chem.ChiralType.CHI_UNSPECIFIED:
            raise Unresolved("unproven_parity")
        for bond in atom.GetBonds():
            n = bond.GetOtherAtom(atom)
            try:
                direct = direct_port(core, root, bond)
            except ValueError as error:
                raise Unresolved("unproven_parity") from error
            if direct:
                # A zero-length linker makes its opposite anchor a neighbour.
                # Its direction is still that of the original scaffold port.
                order.append((1, (direct[1],)))
            elif n.HasProp("_lock_source_index"):
                order.append((0, ranks[n.GetIntProp("_lock_source_index")]))
            elif n.HasProp("_fragment_ports"):
                ports = json.loads(n.GetProp("_fragment_ports"))
                if len(ports) > 1:
                    layout = linked_r_layout(core)
                    ports = [p["port"] for entries in layout.values() for p in entries
                             if p["atom_index"] == root and p["port"] in ports] or ports
                order.append((1, tuple(sorted(ports))))
            else:
                raise Unresolved("unproven_parity")
        if len(set(order)) != len(order):
            raise Unresolved("unproven_parity")
        parity = sum(a > b for i, a in enumerate(order) for b in order[i+1:]) % 2
        result.append([index+1, int(atom.GetChiralTag() == Chem.ChiralType.CHI_TETRAHEDRAL_CW) ^ parity])
    return result


def _joint_maps(source, evidence, row, formula, parts, term, slots):
    group = dict(formula, name="joint", assignments={row["id"]: parts})
    trace = _trace_assignment(row, group)
    views = [t for t in trace["terms"] if t["term"] == term and equivalent_ring(t)]
    if len(views) != 1:
        raise Unresolved("multiple_landings")
    drawings, maps = [], []
    for view in views[0]["mapping_examples"]:
        atoms = frozenset(view["atom_indices"])
        ends = tuple((s, view["attachment_by_slot"][s]) for s in slots)
        if (atoms, ends) not in evidence:
            raise Unresolved("multiple_landings")
        info, mapping = _cut(source, atoms, [(s, a, view["bond_by_slot"][s]) for s, a in ends])
        drawings.append(info)
        maps.append(mapping)
    if drawings[0] != drawings[1]:
        raise Unresolved("multiple_landings")
    return drawings[0], dict(atom_map=[], bond_map=[], ports=[], equivalent_maps=maps)


def _project_region(source, query, matches, region, terms, ranks, core, hydrogen_centers, context):
    term_names = {t["term"] for t in terms}
    origins = {a.GetIntProp("_lock_source_index"): a.GetIdx() for a in query.GetAtoms()
               if a.HasProp("_lock_source_index")}
    selected = {a.GetIdx() for a in query.GetAtoms() if _term_on(a) in term_names}
    ends = sorted(region.ends, key=lambda e: (slot_order(e[0]), ranks[e[1]]))
    if any(i not in origins for _, i, _ in ends):
        raise Unresolved("missing_anchor")
    external = [(s, origins[i]) for s, i, _ in ends]
    if region.kind == "atom":
        if len(selected) != 1:
            raise Unresolved("atom_missing")
        back = {v: k for k, v in origins.items()}
        atom = query.GetAtomWithIdx(next(iter(selected)))
        external = [(region.slots[0], n.GetIdx()) for n in sorted(atom.GetNeighbors(), key=lambda a:
                    (ranks[back[a.GetIdx()]] if a.GetIdx() in back else -1, _term_on(a) or ""))]
    # Collapse only isomorphisms inside a fragment. A change in a boundary
    # atom or its direction must stay visible, even with identical products.
    evidence = set()
    for match in matches:
        atoms = frozenset(match[i] for i in selected)
        anchors = tuple((s, match[i]) for s, i in external)
        evidence.add((atoms, anchors))
        if len(evidence) > 2:
            raise Unresolved("multiple_landings")
    atoms, anchors = min(evidence, key=lambda v: v[1])
    reverse = len(evidence) == 2
    if reverse and region.kind == "joint" and len(terms) == 1 and len(region.slots) == 2:
        return _joint_maps(source, evidence, *context, terms[0]["term"], region.slots)
    if reverse and (len(anchors) != 2 or len(region.slots) != 1 or anchors[0] == anchors[1]
                    or (atoms, anchors[::-1]) not in evidence
                    or _anchor_stereo(query, external, ranks, core, hydrogen_centers)):
        raise Unresolved("multiple_landings")
    if not atoms:
        info, mapping = _short(source, anchors, terms)
        if reverse:
            mapping["orientation"] = "equivalent"
        if stereo := _anchor_stereo(query, external, ranks, core, hydrogen_centers):
            info["anchor_stereo"] = stereo
        return info, mapping
    bonds = defaultdict(list)
    for i in atoms:
        for b in source.GetAtomWithIdx(i).GetBonds():
            other = b.GetOtherAtomIdx(i)
            if other not in atoms:
                bonds[other].append(b.GetIdx())
    boundaries = []
    inverse = {raw: i for i, raw in enumerate(matches[0])}
    for pos, (slot, a) in enumerate(anchors):
        candidates = bonds[a]
        if len(candidates) > 1 and region.kind != "atom":
            port = ends[pos][2]
            neighbors = [(b, query.GetAtomWithIdx(inverse[source.GetBondWithIdx(b).GetOtherAtomIdx(a)]))
                         for b in candidates]
            candidates = [b for b, n in neighbors if n.HasProp("_fragment_ports")
                          and port in json.loads(n.GetProp("_fragment_ports"))]
        if len(candidates) != 1:
            raise Unresolved("ambiguous_port")
        bond, = candidates
        boundaries.append((slot, a, bond))
        bonds[a].remove(bond)
    if any(bonds.values()):
        raise Unresolved("unaccounted_port")
    info, mapping = _cut(source, atoms, boundaries)
    if reverse:
        # Symmetric orderings are interchangeable only for the exact same
        # labelled isomeric fragment and the same two exterior atoms.
        other, _ = _cut(source, atoms, boundaries[::-1])
        if other != info:
            raise Unresolved("multiple_landings")
        mapping["orientation"] = "equivalent"
    if region.kind == "atom":
        info.update(kind="atom", element=terms[0]["value"])
    elif stereo := _anchor_stereo(query, external, ranks, core, hydrogen_centers):
        info["anchor_stereo"] = stereo
    return info, mapping


def project(row, source, formula, base, parts):
    details, missing, _ = _term_details(formula, parts)
    if missing:
        raise Unresolved("missing_terms")
    product = rebuild_molecule(formula["core"], parts, x_sites=atom_variable_count(formula),
                               atom_choices=formula.get("atom_choices"), trace=True, input_key=row["key"], trace_ports=True)
    if identity(product) != row["key"]:
        raise Unresolved("rebuild_mismatch")
    query, matches = _matches(product, source)
    # Keep the original port and any contracted linker on an explicit H.
    # Source atom maps still use the hydrogen-stripped query exclusively.
    hydrogen_centers = {a.GetIntProp("_lock_source_index"): a for h in product.GetAtoms()
                        if h.GetAtomicNum() == 1 and not h.GetIsotope() and h.HasProp("_fragment_ports")
                        for a in h.GetNeighbors() if a.HasProp("_lock_source_index")}
    core = molecule(formula["core"])
    ranks = list(Chem.CanonicalRankAtoms(core))
    for region in _combined(base, details):
        terms = [t for t in details if set(region.slots).intersection(t["slots"])]
        try:
            info, mapping = _project_region(source, query, matches, region, terms, ranks, core, hydrogen_centers,
                                            (row, formula, parts))
        except Unresolved as error:
            yield region, None, None, str(error), ()
        else:
            yield region, info, mapping, None, tuple(sorted(t["term"] for t in terms))


def outer_regions(source, formula, base):
    """Independently bound intact networks when the internal cut search failed.

    Do not sample partial assignments. This pass must exhaust the smaller
    boundary problem before any evidence can be retained.
    """
    import time
    from markush.substituents.matching import standalone_sites as solver

    if atom_variable_count(formula) or formula.get("positions"):
        return {}
    core = molecule(formula["core"])
    layout = linked_r_layout(core)
    if not layout or len(Chem.GetMolFrags(source)) != 1:
        return {}
    roots = {(n.root, *(edge.far_site for edge in n.graph.edges)): n.root for n in variable_networks(layout)}
    spec = solver._prepare_core(core, layout)
    spec["expand"] = None
    deadline = time.monotonic() + .3
    budget = [solver.MAX_PORT_STATES]
    bare = {a: i for i, a in enumerate(a.GetIdx() for a in core.GetAtoms() if a.GetAtomicNum())}
    ranks = list(Chem.CanonicalRankAtoms(core))
    candidates = defaultdict(set)
    try:
        placements, limited = solver._find_placements(source, spec, deadline)
        if limited:
            return {}
        for order in placements:
            found = solver._solve_placement(source, "", lambda *_: "", order, spec, deadline, budget)
            for _, owners in found:
                for group in base:
                    if group.slots not in roots:
                        continue
                    atoms, _ = owners[roots[group.slots]]
                    ends = sorted(group.ends, key=lambda e: (slot_order(e[0]), ranks[e[1]]))
                    anchors = tuple((s, order[bare[i]]) for s, i, _ in ends)
                    candidates[group].add((frozenset(atoms), anchors))
    except solver._SearchLimited:
        return {}
    result = {}
    for group, evidence in candidates.items():
        if len(evidence) != 1:
            continue
        atoms, anchors = evidence.pop()
        if not atoms:
            continue
        bounds = [(s, a, b.GetIdx()) for s, a in anchors for b in source.GetAtomWithIdx(a).GetBonds()
                  if b.GetOtherAtomIdx(a) in atoms]
        if len(bounds) == len(anchors):
            result[group.slots] = _cut(source, atoms, bounds)
    return result

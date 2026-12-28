"""An exterior path closed by an existing scaffold edge, with both ports still auditable."""
from rdkit import Chem

from markush.chem.rebuild import ASSIGNMENT_TERM, rebuild_molecule
from markush.chemistry import (LINKED_R_VALUE, atom_variable_count, chain_length_sites, core_site_labels,
                        custom_variable_label, identity, is_atom_variable, molecule)
from markush.chem.input_chirality import apply_centers
from .aromatic_boundary import cut_form
from .direct_ports import direct_port


def _ports(core):
    return {a.GetAtomMapNum(): a for a in core.GetAtoms()
            if not a.GetAtomicNum() and a.GetAtomMapNum() and a.GetDegree() == 1
            and a.GetNeighbors()[0].GetAtomicNum()}


def has_adjacent_ports(core):
    roots = {p.GetNeighbors()[0].GetIdx() for p in _ports(core).values()}
    return any(b.GetBeginAtomIdx() in roots and b.GetEndAtomIdx() in roots for b in core.GetBonds())


def adjacent_pair(core, term):
    """Return ((port, scaffold index), ...) in port order for a single external path."""
    if not core or term.count("*") != 2 or LINKED_R_VALUE.fullmatch(term) or is_atom_variable(term):
        return None
    fragment = molecule(term)
    if not fragment or fragment.GetNumAtoms() < 3 or len(Chem.GetMolFrags(fragment)) != 1:
        return None
    ends = sorted((a.GetAtomMapNum(), a.GetIdx()) for a in fragment.GetAtoms() if not a.GetAtomicNum())
    if len(ends) != 2 or ends[0][0] == ends[1][0]:
        return None
    ports = _ports(core)
    pair = []
    for site, idx in ends:
        end = fragment.GetAtomWithIdx(idx)
        port = ports.get(site)
        if (port is None or end.GetDegree() != 1 or
                port.GetBonds()[0].GetBondType() != end.GetBonds()[0].GetBondType()):
            return None
        pair.append((site, port.GetNeighbors()[0].GetIdx()))
    a, b = (i for _, i in pair)
    if a == b or core.GetBondBetweenAtoms(a, b) is None:
        return None
    # A branch may itself contain a ring. Only a cycle ON the path would
    # provide a second route between the same two ports.
    path = Chem.GetShortestPath(fragment, ends[0][1], ends[1][1])
    if len(path) < 3 or any(fragment.GetBondBetweenAtoms(i, j).IsInRing() for i, j in zip(path, path[1:])):
        return None
    return tuple(pair)


def symmetric_pair(group, core, pair):
    """Prove a reversal of the entire labelled scaffold, keeping all other ports fixed."""
    if (group.get("attachment") or group.get("positions") or group.get("combinations") is not None
            or group.get("pins") or group.get("sub_definitions") or chain_length_sites(core)):
        return False
    (left, _), (right, _) = pair
    other = Chem.Mol(core)
    ports = _ports(other)
    if any(custom_variable_label(ports[k]) for k in (left, right)):
        return False
    ports[left].SetAtomMapNum(right)
    ports[right].SetAtomMapNum(left)
    return Chem.MolToSmiles(core, isomericSmiles=True) == Chem.MolToSmiles(other, isomericSmiles=True)


def has_reversible_ports(group, core):
    """Recognize a possible reversal even if the old assignment is incomplete."""
    by_root = {}
    for site, port in _ports(core).items():
        root = port.GetNeighbors()[0]
        if root.GetDegree() <= 3:
            by_root.setdefault(root.GetIdx(), []).append(site)
    for bond in core.GetBonds():
        a, b = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        for left in by_root.get(a, ()):
            for right in by_root.get(b, ()):
                if symmetric_pair(group, core, ((left, a), (right, b))):
                    return True
    return False


def source_product(group, checked, identifier, expected):
    """Replay the exact saved atom ordering before applying row-specific tetrahedra."""
    product = rebuild_molecule(group["core"], group["assignments"][identifier],
                               x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"),
                               trace=True)
    proof = checked.get("input_chirality", {}).get(identifier)
    if proof:
        if identity(product) != proof["base"]:
            raise ValueError("手性记录与回拼骨架不符。")
        product = apply_centers(product, proof["centers"])
    if expected and identity(product) != expected:
        raise ValueError("共同成环的构型与原分子不一致。")
    return product


def _outside(core, root, neighbor, edge):
    if direct := direct_port(core, root, edge):
        idx, _ = direct
        return idx, f"R{core.GetAtomWithIdx(idx).GetAtomMapNum()}"
    if neighbor.HasProp("_lock_source_index"):
        idx = neighbor.GetIntProp("_lock_source_index")
        if core.GetBondBetweenAtoms(root, idx) is not None:
            return idx, neighbor.GetSymbol()
    if neighbor.HasProp(ASSIGNMENT_TERM):
        term = neighbor.GetProp(ASSIGNMENT_TERM)
        candidates = []
        for a in core.GetAtomWithIdx(root).GetNeighbors():
            site = a.GetAtomMapNum()
            if a.GetAtomicNum() or not site:
                continue
            if (term.startswith(f"R{site}=") if LINKED_R_VALUE.fullmatch(term) else f"[*:{site}]" in term):
                candidates.append((a.GetIdx(), f"R{site}"))
        if len(candidates) == 1:
            return candidates[0]
    raise ValueError("无法定位相邻环的外接键。")


def _cut_figure(product, keep, cuts, centers):
    """Cut only external bonds. Check the serialized drawing by joining its complementary pieces."""
    work = Chem.Mol(product)
    # A cut through a fused aromatic system can leave non-ring aromatic atoms
    # in the complement. Use the same Kekulé assignment on both halves.
    if any(work.GetBondWithIdx(i).GetIsAromatic() for i in cuts):
        # Historical ring figures expose two double bonds to the aromatic
        # complement. Keep that convention whenever both halves support it.
        form = None
        if len(cuts) == 2:
            form = cut_form(work, cuts, Chem.BondType.DOUBLE) or cut_form(work, cuts)
        if form is not None:
            work = form
        else:
            Chem.Kekulize(work, clearAromaticFlags=True)
    if cuts:
        labels = [(n, n) for n in range(1, len(cuts) + 1)]
        work = Chem.FragmentOnBonds(work, cuts, dummyLabels=labels)
        for atom in work.GetAtoms():
            if not atom.GetAtomicNum():
                atom.SetAtomMapNum(atom.GetIsotope())
                atom.SetIsotope(0)
    groups = []
    parts = Chem.GetMolFrags(work, asMols=True, fragsMolAtomMapping=groups)
    index, = [n for n, indices in enumerate(groups) if centers[0] in indices]
    indices = groups[index]
    figure = parts[index]
    original = {i for i in indices if i < product.GetNumAtoms()}
    if original != keep or len(indices) != len(keep) + len(cuts):
        raise ValueError("相邻成环的片段或外接键不完整。")
    a, b = (indices.index(i) for i in centers)
    if not figure.GetBondBetweenAtoms(a, b).IsInRing():
        raise ValueError("两个相邻位点未由原母核键闭合。")
    serialized = Chem.MolToSmiles(figure, isomericSmiles=True)
    restored = molecule(serialized)
    if not restored:
        raise ValueError("相邻成环的结构图无法读取。")
    if cuts:
        for n, part in enumerate(parts):
            if n != index:
                restored = Chem.CombineMols(restored, part)
        restored = Chem.molzip(restored)
        Chem.SanitizeMol(restored)
    if identity(restored) != identity(product):
        raise ValueError("相邻环图按原端点回接后与原分子不符。")
    return serialized


def adjacent_ring(core, term, pair, group, checked, identifier, expected):
    product = source_product(group, checked, identifier, expected)
    origins = {a.GetIntProp("_lock_source_index"): a.GetIdx()
               for a in product.GetAtoms() if a.HasProp("_lock_source_index")}
    sites, roots = zip(*pair)
    centers = tuple(origins[i] for i in roots)
    bond = product.GetBondBetweenAtoms(*centers)
    if bond is None or not bond.IsInRing() or bond.GetBondType() != core.GetBondBetweenAtoms(*roots).GetBondType():
        raise ValueError("相邻成环的母核原键未能核实。")
    exterior = {a.GetIdx() for a in product.GetAtoms()
                if a.HasProp(ASSIGNMENT_TERM) and a.GetProp(ASSIGNMENT_TERM) == term}
    links = [sum(n.GetIdx() in exterior for n in product.GetAtomWithIdx(i).GetNeighbors()) for i in centers]
    if links != [1, 1] or len(exterior) != molecule(term).GetNumAtoms() - 2:
        raise ValueError("相邻环的两个连接端未能对应原片段。")
    keep = exterior.union(centers)
    cuts, outside = [], []
    labels = core_site_labels(core)
    for (site, root), center in zip(pair, centers, strict=True):
        edges = []
        for edge in product.GetAtomWithIdx(center).GetBonds():
            neighbor = product.GetAtomWithIdx(edge.GetOtherAtomIdx(center))
            if neighbor.GetIdx() not in keep:
                idx, element = _outside(core, root, neighbor, edge)
                edges.append((idx, element, edge.GetIdx()))
        for idx, element, edge in sorted(edges):
            cuts.append(edge)
            outside.append(dict(index=idx, element=element, map=len(cuts), slot=f"R{site}", label=labels[site]))
    figure = _cut_figure(product, keep, cuts, centers)
    # Only the two anchors can contribute a displayed configuration. Assigning
    # CIP labels across a large fused product for every cut can be very costly.
    # The full stereochemical identity check above is unconditional.
    chirality = {}
    if any(product.GetAtomWithIdx(i).GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for i in centers):
        chirality = dict(Chem.FindMolChiralCenters(product, force=True, includeUnassigned=False,
                                                   useLegacyImplementation=False))
    configurations = [f"{labels[s]} ({chirality[i]})" for s, i in zip(sites, centers) if i in chirality]
    from markush.chem.depiction import fragment_endpoint_order
    order = fragment_endpoint_order(figure) if outside else ()
    ends = {a["map"]: a["label"] for a in outside}
    if len(order) != len(ends) or set(order) != set(ends):
        raise ValueError("无法核对相邻环的外接键顺序。")
    reversible = (not outside or len(outside) == 2 and len({a["slot"] for a in outside}) == 2)
    return dict(kind="adjacent", figure=figure, slots=[f"R{s}" for s in sites],
                reversible=reversible and symmetric_pair(group, core, pair),
                end_labels=[ends[n] for n in order],
                label="、".join(labels[s] for s in sites) + "共同成环", anchors=list(roots),
                bond=str(bond.GetBondType()), cuts=len(cuts), outside=outside,
                configurations=configurations)


def interchangeable_pairs(group, options):
    """Only the same two-ended closure may use this symmetry, never two independent substituents."""
    if not options or not any(t.count("*") == 2 for t in options[0]):
        return []
    core = molecule(group["core"])
    if not core or not has_adjacent_ports(core):
        return []
    common = None
    cache = {}
    for parts in options:
        candidates = set()
        for term in parts:
            if term not in cache:
                cache[term] = adjacent_pair(core, term)
            if pair := cache[term]:
                candidates.add(pair)
        common = candidates if common is None else common & candidates
        if not common:
            return []
    # A symmetric terminal environment gives at most one external bond per
    # anchor. More connections require a separate proof of their correspondence.
    return [tuple(site for site, _ in pair) for pair in sorted(common)
            if all(core.GetAtomWithIdx(idx).GetDegree() <= 3 for _, idx in pair)
            and symmetric_pair(group, core, pair)]


def orientation_key(ring):
    """Compare two *permitted* orientations without changing the user's chosen depiction."""
    if ring["cuts"] == 0:
        return ring["figure"]
    if ring["cuts"] != 2 or len({p["slot"] for p in ring["outside"]}) != 2:
        raise ValueError("相邻环的外接方向不能逐一对应。")
    reversed_ring = molecule(ring["figure"])
    for atom in reversed_ring.GetAtoms():
        if not atom.GetAtomicNum():
            atom.SetAtomMapNum(3 - atom.GetAtomMapNum())
    return min(ring["figure"], Chem.MolToSmiles(reversed_ring, isomericSmiles=True))

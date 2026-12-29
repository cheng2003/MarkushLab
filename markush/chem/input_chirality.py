"""Per-input tetrahedral evidence. Never infer a configuration for a new combination."""
from rdkit import Chem

from .inputs import identity, molecule


_TAGS = {"CW": Chem.ChiralType.CHI_TETRAHEDRAL_CW, "CCW": Chem.ChiralType.CHI_TETRAHEDRAL_CCW}
_LIMIT = 256
_ORIGIN = "_lock_source_index"


def _transfer(product, stripped, source, order, allowed):
    # RDKit tags are relative to neighbour order, not absolute R/S labels.
    # An explicit protium removed by RemoveHs occupies the implicit last slot.
    reverse = {atom.GetIntProp("_row_atom"): order[atom.GetIdx()] for atom in stripped.GetAtoms()}
    additions = []
    for i, j in enumerate(order):
        target = source.GetAtomWithIdx(j)
        tag = target.GetChiralTag()
        center = stripped.GetAtomWithIdx(i)
        if tag not in _TAGS.values() or center.GetChiralTag():
            continue
        atom = product.GetAtomWithIdx(center.GetIntProp("_row_atom"))
        if not atom.HasProp(_ORIGIN) or atom.GetChiralTag():
            return None
        index = atom.GetIntProp(_ORIGIN)
        if index not in allowed:
            return None
        neighbours = [n.GetIdx() for n in target.GetNeighbors()]
        incoming = [reverse.get(n.GetIdx(), -1) for n in atom.GetNeighbors()]
        if len(incoming) == 4 and len(neighbours) == 3:
            neighbours.append(-1)
        if sorted(incoming) != sorted(neighbours):
            return None
        ranks = [neighbours.index(k) for k in incoming]
        odd = sum(a > b for k, a in enumerate(ranks) for b in ranks[k+1:]) % 2
        clockwise = (tag == _TAGS["CW"]) ^ bool(odd)
        additions.append((index, "CW" if clockwise else "CCW"))
    return tuple(sorted(additions))


def apply_centers(product, centers):
    """Replay only on the same traced assembly. Callers verify the resulting identity."""
    result = Chem.Mol(product)
    atoms = {a.GetIntProp(_ORIGIN): a for a in result.GetAtoms() if a.HasProp(_ORIGIN)}
    for index, direction in centers:
        atom = atoms.get(index)
        if atom is None or atom.GetChiralTag() or direction not in _TAGS:
            raise ValueError("输入手性与当前骨架不一致。")
        atom.SetChiralTag(_TAGS[direction])
    Chem.AssignStereochemistry(result, cleanIt=True, force=True)
    return result


def retain_input_centers(product, core, key, evidence):
    """Project only missing scaffold tetrahedra, then require exact isomeric identity."""
    base = identity(product)
    if base == key:
        return product
    source = molecule(key)
    if source is None:
        return product
    tagged = Chem.Mol(product)
    for atom in tagged.GetAtoms():
        atom.SetIntProp("_row_atom", atom.GetIdx())
    stripped = Chem.RemoveHs(tagged)
    if (source.GetNumAtoms() != stripped.GetNumAtoms() or source.GetNumBonds() != stripped.GetNumBonds()
            or sum(bool(a.GetChiralTag()) for a in source.GetAtoms()) <=
               sum(bool(a.GetChiralTag()) for a in stripped.GetAtoms())):
        return product
    allowed = {a.GetIdx() for a in core.GetAtoms() if a.GetAtomicNum() and not a.GetChiralTag()}
    orders = source.GetSubstructMatches(stripped, useChirality=True, uniquify=False, maxMatches=_LIMIT+1)
    if not orders or len(orders) > _LIMIT:
        return product
    proposals = {}
    for order in orders:
        additions = _transfer(product, stripped, source, order, allowed)
        if not additions:
            return product
        proposals.setdefault(additions, set()).add(order)
        if len(proposals) > 2:
            return product
    path = None
    centers = min(proposals)
    if len(proposals) == 2:
        from .equivalent_paths import exchanged_paths
        path = exchanged_paths(stripped, core, proposals)
        if not path or identity(apply_centers(product, max(proposals))) != key:
            return product
    completed = apply_centers(product, centers)
    if identity(completed) != key:
        return product
    if evidence is not None:
        evidence.update(base=base, centers=[list(pair) for pair in centers])
        if path:
            evidence["equivalent_path"] = path
    return completed


def listed_products(group, evidence, expected):
    """Resolve a listed combination only within its own group and verified base graph."""
    from .keys import combo_key

    rows = group["assignments"]
    index = {}
    for identifier in rows.keys() & evidence.keys():
        proof = evidence[identifier]
        token = combo_key(rows[identifier]), proof["base"]
        index.setdefault(token, {})[expected[identifier]] = tuple(i for i, _ in proof["centers"])
    if index:
        for identifier, parts in rows.items():
            if identifier not in evidence and identifier in expected:
                if found := index.get((combo_key(parts), expected[identifier])):
                    found[expected[identifier]] = ()

    def products(parts, base, review=None):
        variants = index.get((combo_key(parts), base)) if index else None
        if not variants:
            return (base,)
        if review is not None:
            sites = set(variants.values())
            if len(sites) != 1 or len(variants) < 2 ** len(next(iter(sites))):
                review.append("通式未限定部分手性，已按编号还原原分子，其他构型的范围仍需核对。")
        return tuple(sorted(variants))

    return products


def input_center_labels(record):
    """Report absolute descriptors on the input itself, never on a generic R group."""
    source = molecule(record.get("raw") or record["key"])
    if source is None or identity(source) != record["key"]:
        raise ValueError("手性来源与原始编号不一致。")
    for atom in source.GetAtoms():
        atom.SetAtomMapNum(0)
    centers = Chem.FindMolChiralCenters(source, force=True, includeUnassigned=False,
                                        includeCIP=True, useLegacyImplementation=False)
    return "、".join(f"原子 {i + 1} ({label})" for i, label in centers if label in ("R", "S", "r", "s"))

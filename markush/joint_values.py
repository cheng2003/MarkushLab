"""Project same-anchor closures without changing the two audited source slots."""
from collections import defaultdict

from rdkit import Chem

from .chemistry import LINKED_R_VALUE, core_site_labels, is_atom_variable, molecule
from .stage1_mutations import term_key


def shared_ring(core, term):
    """Return a drawing only for a connected two-ended path at one real atom.

    Preserve the core neighbour order (including tetrahedral parity) on a
    one-atom copy. Its remaining bonds, not the two new ring bonds, are cuts.
    """
    if not core or term.count("*") != 2 or LINKED_R_VALUE.fullmatch(term) or is_atom_variable(term):
        return None
    path = molecule(term)
    if not path or len(Chem.GetMolFrags(path)) != 1 or path.GetNumAtoms() < 4:
        return None
    ends = {a.GetAtomMapNum(): a for a in path.GetAtoms() if not a.GetAtomicNum()}
    sites = sorted(ends)
    if len(sites) != 2 or not sites[0] or any(a.GetDegree() != 1 for a in ends.values()):
        return None
    ports = {a.GetAtomMapNum(): a for a in core.GetAtoms() if not a.GetAtomicNum()}
    if any(s not in ports or ports[s].GetDegree() != 1 for s in sites):
        return None
    anchor, other = [ports[s].GetNeighbors()[0] for s in sites]
    if (not anchor.GetAtomicNum() or anchor.GetIdx() != other.GetIdx() or anchor.GetIsAromatic()
            or anchor.GetAtomMapNum() or any(
                ends[s].GetBonds()[0].GetBondType() != ports[s].GetBonds()[0].GetBondType() for s in sites)):
        return None
    if len({a.GetNeighbors()[0].GetIdx() for a in ends.values()}) != 2:
        return None
    try:
        stem = Chem.RWMol()
        stem.AddAtom(Chem.Atom(anchor))
        # Spare map numbers are depiction-only; internal matching never sees them.
        spare = (n for n in range(1, 16) if n not in ends)
        outside = []
        for bond in anchor.GetBonds():
            near = bond.GetOtherAtom(anchor)
            cut = Chem.Atom(0)
            if not near.GetAtomicNum() and near.GetAtomMapNum() in ends:
                cut.SetAtomMapNum(near.GetAtomMapNum())
            else:
                cut.SetAtomMapNum(next(spare))
                element = near.GetSymbol() if near.GetAtomicNum() else f"R{near.GetAtomMapNum()}"
                outside.append(dict(index=near.GetIdx(), map=cut.GetAtomMapNum(), element=element))
            stem.AddBond(0, stem.AddAtom(cut), bond.GetBondType())
        # Use the real anchor copy to close both bonds. No dangling
        # attachment is fed to molzip: tag external stubs afterwards.
        remaining = len(outside)
        boundary = [(a.GetIdx(), a.GetAtomMapNum()) for a in stem.GetAtoms()
                    if not a.GetAtomicNum() and a.GetAtomMapNum() not in ends]
        for index, _ in boundary:
            stem.GetAtomWithIdx(index).SetAtomMapNum(0)
        ring = Chem.molzip(stem.GetMol(), path)
        Chem.SanitizeMol(ring)
        if (not ring.GetAtomWithIdx(0).IsInRing() or len(Chem.GetMolFrags(ring)) != 1
                or ring.GetNumAtoms() != path.GetNumAtoms() - 1 + remaining):
            return None
        stubs = [a for a in ring.GetAtoms() if not a.GetAtomicNum()]
        if len(stubs) != remaining:
            return None
        for atom, (_, label) in zip(stubs, boundary, strict=True):
            atom.SetAtomMapNum(label)
        labels = core_site_labels(core)
        return dict(figure=Chem.MolToSmiles(ring, isomericSmiles=True),
                    slots=[f"R{s}" for s in sites], label="、".join(labels[s] for s in sites)+"共同成环",
                    cuts=remaining, anchor=anchor.GetIdx(), outside=outside)
    except (KeyError, RuntimeError, ValueError):
        return None


def source_ring(core, term, group, checked, identifier, *, expected=None):
    """Derive the joint depiction from this row, never from a different stereoisomer."""
    ring = shared_ring(core, term)
    if not ring:
        return None
    anchor = ring["anchor"]
    proof = checked.get("input_chirality", {}).get(identifier)
    retained = proof and any(i == anchor for i, _ in proof["centers"])
    if not retained and not core.GetAtomWithIdx(anchor).GetChiralTag():
        return ring
    from .chem_rebuild import rebuild_molecule
    from .chem_input import identity
    from .input_chirality import apply_centers
    from .chem_sites import atom_variable_count

    # Trace against the exact saved assembly. Chiral tags are relative to bond
    # order, so never copy a CW/CCW tag or a CIP letter onto a redrawn centre.
    product = rebuild_molecule(group["core"], group["assignments"][identifier],
                               x_sites=atom_variable_count(group),
                               atom_choices=group.get("atom_choices"), trace=True)
    if proof:
        if identity(product) != proof["base"]:
            raise ValueError("手性记录与回拼骨架不符。")
        product = apply_centers(product, proof["centers"])
    if expected and identity(product) != expected:
        raise ValueError("共同成环的构型与原分子不一致。")
    indices = {a.GetIntProp("_lock_source_index"): a.GetIdx()
               for a in product.GetAtoms() if a.HasProp("_lock_source_index")}
    center = indices[anchor]
    atom = product.GetAtomWithIdx(center)
    if not atom.GetChiralTag():
        # Symmetric arms can remove a tetrahedron drawn in the generic core.
        plain = Chem.Mol(core)
        plain.GetAtomWithIdx(anchor).SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
        return shared_ring(plain, term)

    # Cut the two real *external* bonds in the verified product. RDKit adjusts
    # parity on fragmentation. Tag both halves, and prove rejoining the display
    # with the remaining scaffold gives the same isomer before publishing it.
    from .chem_rebuild import ASSIGNMENT_TERM
    labels = []
    bonds = []
    for port in ring["outside"]:
        target = indices.get(port["index"])
        if target is None:
            site = core.GetAtomWithIdx(port["index"]).GetAtomMapNum()
            # A third, ordinary R substituent stores the fragment itself.
            # A linked site stores its own R number before the equals sign.
            def assigned_to_site(a):
                if not a.HasProp(ASSIGNMENT_TERM):
                    return False
                value = a.GetProp(ASSIGNMENT_TERM)
                if "=" in value and LINKED_R_VALUE.fullmatch(value):
                    return value.startswith(f"R{site}=")
                return f"[*:{site}]" in value

            linked = [a.GetIdx() for a in atom.GetNeighbors() if assigned_to_site(a)]
            if len(linked) != 1:
                raise ValueError("无法确认手性环的母核连接方向。")
            target, = linked
        bond = product.GetBondBetweenAtoms(center, target)
        if bond is None:
            raise ValueError("手性环的母核连接发生变化。")
        bonds.append(bond.GetIdx())
        labels.append((port["map"], port["map"]))
    if bonds:
        cut = Chem.FragmentOnBonds(product, bonds, dummyLabels=labels)
        for a in cut.GetAtoms():
            if not a.GetAtomicNum():
                a.SetAtomMapNum(a.GetIsotope())
                a.SetIsotope(0)
        groups = []
        pieces = Chem.GetMolFrags(cut, asMols=True, fragsMolAtomMapping=groups)
        figure, = [piece for piece, original in zip(pieces, groups) if center in original]
    else:
        pieces = [product]
        figure = product
    serialized = Chem.MolToSmiles(figure, isomericSmiles=True)
    joined = molecule(serialized)
    for part in pieces:
        if part is not figure:
            joined = Chem.CombineMols(joined, part)
    if bonds:
        joined = Chem.molzip(joined)
        Chem.SanitizeMol(joined)
    if identity(joined) != identity(product):
        raise ValueError("手性闭环图无法按母核端点还原，请核对结构。")
    stereo = dict(Chem.FindMolChiralCenters(product, force=True, includeUnassigned=False,
                                            useLegacyImplementation=False)).get(center)
    return dict(ring, figure=serialized, stereo=stereo or "已指定")


def ring_note(ring):
    note = "含共享原子"
    if ring.get("stereo"):
        note += "，共享中心 (" + ring["stereo"] + ")"
    if ring["cuts"]:
        note += "，波浪标记连接其余母核"
        if ring.get("stereo"):
            from .chem_depiction import fragment_endpoint_order
            ends = {a["map"]: a for a in ring["outside"]}
            order = fragment_endpoint_order(ring["figure"])
            if len(order) != len(ends) or set(order) != set(ends):
                raise ValueError("无法核对手性环的连接端顺序。")
            note += "，从左到右接通式原子 " + "、".join(
                f"{ends[n]['index']+1} ({ends[n]['element']})" for n in order)
    return note


def verified_closures(group, parts, identifier, expected):
    """Rebuild this candidate with row-specific parity and project its ring drawings."""
    from .chem_rebuild import rebuild
    from .chem_sites import atom_variable_count

    proof = {}
    key = rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                  atom_choices=group.get("atom_choices"), input_key=expected, evidence=proof)
    if key != expected:
        raise ValueError("候选拆分与原分子构型不同。")
    checked = {"input_chirality": {identifier: proof}} if proof else {}
    bound = dict(group, assignments={identifier: parts})
    core = molecule(group["core"])
    figures = {}
    for term in parts:
        if term.count("*") == 2:
            ring = source_ring(core, term, bound, checked, identifier, expected=expected)
            if ring:
                figures[term] = ring
    return figures, {index for index, _ in proof.get("centers", ())}


def trial_stereo_rings(group, auto, rings, inputs):
    """A shared fragment may have opposite configurations on different input rows."""
    variants = {}
    for key, parts in auto.items():
        if "@" not in inputs[key] or not any(t in rings for t in parts):
            continue
        figures, _ = verified_closures(group, parts, key, inputs[key])
        changed = {t: ring for t, ring in figures.items() if ring != rings.get(t)}
        if changed:
            variants[key] = changed
    return variants


def trial_rings(group, auto, families):
    core = molecule(group["core"])
    choices = (parts for family in families for option in family["options"]
               for parts in option["assignments"].values())
    terms = {t for source in (auto.values(), choices) for parts in source for t in parts if t.count("*") == 2}
    return {t: info for t in terms if (info := shared_ring(core, t))}


def display_columns(columns):
    """Called after source verification. A joint occurrence has two copies
    in the source audit and exactly one in the projected values.
    """
    joint, ordinary, seen = {}, [], defaultdict(dict)
    # Keep both independently audited source occurrences. Only project once
    # per isomeric closure, preserving the external scaffold map and parity.
    projected = {}
    for column in columns:
        keep = []
        for item in column["values"]:
            ring = item.get("ring")
            if not ring:
                keep.append(item)
                continue
            slots = ring["slots"]
            if column["slot"] not in slots:
                raise ValueError("共同成环的连接位点与来源不符。")
            key = column["key"].split("/")[0] + "/" + "+".join(slots)
            display = joint.setdefault(key, dict(key=key, group=column["group"], slot="+".join(slots),
                                                 label=ring["label"], joint=True, slots=slots, values=[]))
            signature = (key, term_key(item["term"]), tuple(item["lines"]), tuple(item["ids"]))
            copies = seen[signature]
            if column["slot"] in copies or (copies and ring != next(iter(copies.values()))):
                raise ValueError("共同成环的来源或方向不一致。")
            copies[column["slot"]] = ring
            if column["slot"] == slots[0]:
                token = key, ring["figure"], ring.get("stereo")
                if token not in projected:
                    projected[token] = dict(item, text=None, display=None, direction=ring_note(ring),
                                            ids=[], lines=[], pending=[])
                    display["values"].append(projected[token])
                target = projected[token]
                for name in ("lines", "ids", "pending"):
                    target[name].extend(item.get(name, ()))
        if keep or not column["values"]:
            ordinary.append(dict(column, values=keep))
    for (key, *_), copies in seen.items():
        if sorted(copies) != sorted(joint[key]["slots"]):
            raise ValueError("共同成环缺少一端的核验记录。")
    result = ordinary + list(joint.values())
    order = {name: n for n, name in enumerate(dict.fromkeys(c["group"] for c in columns))}
    return sorted(result, key=lambda c: order[c["group"]])


def display_review(snapshot):
    columns = display_columns(snapshot["variables"])
    if not any(c.get("joint") for c in columns):
        return snapshot
    wanted = {c["key"]: {v["id"] for v in c["values"]} for c in columns}
    remap = {(c["key"], line): v["id"] for c in columns if c.get("joint")
             for v in c["values"] for line in v["lines"]}
    rows = []
    for row in snapshot["rows"]:
        cells = {}
        for column in columns:
            group = column["key"].split("/")[0]
            lookup = group+"/"+column["slots"][0] if column.get("joint") else column["key"]
            source = row["cells"].get(lookup, ())
            if column.get("joint"):
                value = remap.get((column["key"], row["line"]))
                matches = [dict(cell, id=value) for cell in source] if value is not None else []
            else:
                matches = [cell for cell in source if cell["id"] in wanted[column["key"]]]
            if matches:
                cells[column["key"]] = matches
        rows.append(dict(row, cells=cells))
    return dict(snapshot, variables=columns, rows=rows)

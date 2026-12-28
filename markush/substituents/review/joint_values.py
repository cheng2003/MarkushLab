"""Project verified joint rings without changing the two audited source slots."""
from collections import defaultdict

from rdkit import Chem

from ...chemistry import LINKED_R_VALUE, atom_variable_count, core_site_labels, is_atom_variable, molecule
from markush.revisions.mutations import term_key
from markush.substituents.matching.ring_positions import equivalent_ring
from markush.substituents.matching.direct_ports import direct_port
from markush.substituents.matching.adjacent_rings import adjacent_pair, adjacent_ring, orientation_key, source_product


def shared_ring(core, term, *, group=None):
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
    ports = {}
    for atom in core.GetAtoms():
        if atom.GetAtomicNum() or atom.GetAtomMapNum() not in ends:
            continue
        if atom.GetAtomMapNum() in ports:
            return None
        ports[atom.GetAtomMapNum()] = atom
    if any(s not in ports or ports[s].GetDegree() != 1 for s in sites):
        return None
    anchor, other = [ports[s].GetNeighbors()[0] for s in sites]
    if (not anchor.GetAtomicNum() or anchor.GetIdx() != other.GetIdx() or anchor.GetIsAromatic()
            or any(
                ends[s].GetBonds()[0].GetBondType() != ports[s].GetBonds()[0].GetBondType() for s in sites)):
        return None
    if len({a.GetNeighbors()[0].GetIdx() for a in ends.values()}) != 2:
        return None
    number = anchor.GetAtomMapNum()
    if number:
        # A mapped atom is only a fixed carbon when the entire domain says so.
        # The observed value alone cannot narrow the user's formula.
        if (not group or number > atom_variable_count(group)
                or (group.get("atom_choices") or {}).get(f"X{number}") != ["C"]
                or anchor.GetAtomicNum() != 6 or anchor.GetIsotope() or anchor.GetFormalCharge()
                or anchor.GetNumRadicalElectrons()
                or sum(a.GetAtomicNum() and a.GetAtomMapNum() == number for a in core.GetAtoms()) != 1):
            return None
    try:
        stem = Chem.RWMol()
        stem.AddAtom(Chem.Atom(anchor))
        stem.GetAtomWithIdx(0).SetAtomMapNum(0)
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
                    cuts=remaining, anchor=anchor.GetIdx(), outside=outside,
                    **({"anchor_slot": f"X{number}"} if number else {}))
    except (KeyError, RuntimeError, ValueError):
        return None


def _located(ring, term, trace):
    paths = [t for t in trace if t["term"] == term]
    if (len(paths) != 1 or paths[0].get("alignment") != "unique"
            or len(paths[0].get("attachment_atoms", ())) != 1
            or paths[0].get("slots") != ring["slots"]):
        return False
    if not (slot := ring.get("anchor_slot")):
        return True
    atoms = [t for t in trace if t["slots"] == [slot]]
    return (len(atoms) == 1 and atoms[0]["term"] == slot + "=C" and atoms[0].get("alignment") == "unique"
            and tuple(atoms[0].get("atom_indices", ())) == tuple(paths[0]["attachment_atoms"]))


def source_ring(core, term, group, checked, identifier, *, expected=None, alignment="unique", trace=None):
    """Derive the joint depiction from this row, never from a different stereoisomer."""
    if alignment != "unique":
        matched = [t for t in trace or () if t["term"] == term]
        if (alignment != "equivalent" or len(matched) != 1 or not equivalent_ring(matched[0])
                or not adjacent_pair(core, term)):
            return None
    ring = shared_ring(core, term, group=group)
    if not ring:
        pair = adjacent_pair(core, term)
        if not pair:
            return None
        return adjacent_ring(core, term, pair, group, checked, identifier, expected)
    if trace is not None and not _located(ring, term, trace):
        return None
    if slot := ring.get("anchor_slot"):
        parts = group.get("assignments", {}).get(identifier, ())
        if [v for v in parts if v.startswith(slot + "=")] != [slot + "=C"] or parts.count(term) != 1:
            return None
    anchor = ring["anchor"]
    proof = checked.get("input_chirality", {}).get(identifier)
    retained = proof and any(i == anchor for i, _ in proof["centers"])
    if not retained and not core.GetAtomWithIdx(anchor).GetChiralTag():
        return ring
    from markush.chem.inputs import identity

    # Trace against the exact saved assembly. Chiral tags are relative to bond
    # order, so never copy a CW/CCW tag or a CIP letter onto a redrawn centre.
    product = source_product(group, checked, identifier, expected)
    indices = {a.GetIntProp("_lock_source_index"): a.GetIdx()
               for a in product.GetAtoms() if a.HasProp("_lock_source_index")}
    center = indices[anchor]
    atom = product.GetAtomWithIdx(center)
    if not atom.GetChiralTag():
        # Symmetric arms can remove a tetrahedron drawn in the generic core.
        plain = Chem.Mol(core)
        plain.GetAtomWithIdx(anchor).SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
        return shared_ring(plain, term, group=group)

    # Cut the two real *external* bonds in the verified product. RDKit adjusts
    # parity on fragmentation. Tag both halves, and prove rejoining the display
    # with the remaining scaffold gives the same isomer before publishing it.
    from markush.chem.rebuild import ASSIGNMENT_TERM
    labels = []
    bonds = []
    for port in ring["outside"]:
        target = indices.get(port["index"])
        if target is None:
            site = core.GetAtomWithIdx(port["index"]).GetAtomMapNum()
            # A third, ordinary R substituent stores the fragment itself.
            # A linked site stores its own R number before the equals sign.
            def assigned_to_site(a):
                edge = product.GetBondBetweenAtoms(center, a.GetIdx())
                if direct := direct_port(core, anchor, edge):
                    return direct[0] == port["index"]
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
    if ring.get("kind") == "adjacent":
        from markush.chem.depiction import fragment_endpoint_order
        note = "含相邻的两个母核原子及原键"
        if ring["cuts"]:
            ends = {a["map"]: a for a in ring["outside"]}
            order = fragment_endpoint_order(ring["figure"])
            if len(order) != len(ends) or set(order) != set(ends):
                raise ValueError("无法核对相邻环的外接键顺序。")
            note += "，波浪标记从左到右为" + "、".join(
                f"{ends[n]['label']} 端接通式原子 {ends[n]['index']+1} ({ends[n]['element']})" for n in order)
        if ring["configurations"]:
            note += "，构型为 " + "、".join(ring["configurations"])
        return note
    note = "含共享原子"
    if ring.get("stereo"):
        note += "，共享中心 (" + ring["stereo"] + ")"
    if ring["cuts"]:
        note += "，波浪标记连接其余母核"
        if ring.get("outside"):
            from markush.chem.depiction import fragment_endpoint_order
            ends = {a["map"]: a for a in ring["outside"]}
            order = fragment_endpoint_order(ring["figure"])
            if len(order) != len(ends) or set(order) != set(ends):
                raise ValueError("无法核对共同成环的连接端顺序。")
            note += "，从左到右接通式原子 " + "、".join(
                f"{ends[n]['index']+1} ({ends[n]['element']})" for n in order)
    return note


def review_ring(core, term, group, checked, identifier, terms, exchanges, *, expected=None):
    """Use the same source and exchange policy in the review and its independent digest."""
    ring = source_ring(core, term["term"], group, checked, identifier, expected=expected,
                       alignment=term.get("alignment"), trace=terms)
    if ring and ring.get("kind") != "adjacent":
        a, b = (int(slot[1:]) for slot in ring["slots"])
        if not any(m.get(a) == b and m.get(b) == a and all(k in (a, b) or k == v for k, v in m.items())
                   for m in exchanges):
            ring["reversible"] = False
    return ring


def verified_closures(group, parts, identifier, expected):
    """Rebuild this candidate with row-specific parity and project its ring drawings."""
    from markush.chem.rebuild import rebuild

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


def trial_rings(group, auto, families, records, *, trace=None):
    """Use one shared drawing where possible and row/option overrides for verified isomers."""
    core = molecule(group["core"])
    from markush.substituents.matching.site_equivalence import _projection
    rows = {row["id"]: row for row in records}
    rings, variants, failures = {}, {}, {}
    cache = {}

    def annotate(key, parts, target, automatic=False):
        row = rows[key]
        relevant, paired, shared_terms = [], set(), {}
        for term in parts:
            if term.count("*") != 2:
                continue
            if term not in cache:
                shared = shared_ring(core, term, group=group)
                cache[term] = (shared, bool(adjacent_pair(core, term)) if not shared else False)
            shared, adjacent = cache[term]
            if adjacent:
                paired.add(term)
            if shared:
                shared_terms[term] = shared
            if adjacent or shared:
                relevant.append(term)
        if not relevant:
            return
        try:
            projected = _projection(row, group, parts) or []
            for term, shared in shared_terms.items():
                if not _located(shared, term, projected):
                    # A term may have a valid default drawing for another row.
                    target.setdefault(key, {})[term] = None
                    relevant.remove(term)
                else:
                    rings.setdefault(term, shared)
                    if "@" not in row["key"]:
                        relevant.remove(term)
            if not relevant:
                return
            if paired:
                located = {t["term"] for t in projected
                           if (t["alignment"] == "unique" and len(t.get("attachment_atoms", ())) == 2)
                           or (not group.get("sub_definitions") and equivalent_ring(t))}
                if not paired <= located:
                    raise ValueError("未能唯一定位相邻环的两个端点。")
            figures, _ = verified_closures(group, parts, key, row["key"])
        except (KeyError, IndexError, RuntimeError, ValueError) as error:
            if trace:
                trace.error(key, "trial_rings", error)
            if automatic:
                kind = "相邻环" if paired else "共同成环"
                failures[key] = dict(code="calculation_failed", options=[],
                                     reason=f"未能核实{kind}的连接端或构型，请单独核对该编号。")
            else:
                # Do not borrow another row's drawing for an unresolved option.
                target[key] = dict.fromkeys(relevant)
            return
        for term in relevant:
            figure = figures.get(term)
            if figure and figure != rings.setdefault(term, figure):
                target.setdefault(key, {})[term] = figure

    for key, parts in auto.items():
        annotate(key, parts, variants, automatic=True)
    for family in families:
        for option in family["options"]:
            extra = {}
            for key, parts in option["assignments"].items():
                annotate(key, parts, extra)
            if extra:
                option["ring_variants"] = extra
    return rings, variants, failures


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
                token = key, ring["figure"], ring.get("stereo"), tuple(ring.get("configurations", ()))
                if ring.get("kind") == "adjacent":
                    # The same unlabelled drawing may describe different cuts when
                    # either anchor lacks a remaining external bond.
                    token = ((key, orientation_key(ring)) if ring["reversible"]
                             else token + (term_key(item["term"]),))
                elif ring.get("reversible") is False:
                    # Equal closed drawings cannot erase different port roles.
                    token += (term_key(item["term"]),)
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


def _shared_cell(cell, original, value, row, group):
    ring = original["ring"]
    slots = ring["slots"]
    if slot := ring.get("anchor_slot"):
        atoms = row["cells"].get(group + "/" + slot, ())
        if (len(atoms) != 1 or atoms[0].get("alignment") != "unique"
                or tuple(atoms[0].get("atoms", ())) != tuple(cell.get("attachments", ()))):
            raise ValueError("共同成环的共享原子与原子变量定位不一致。")
    ends = cell.get("fragment_by_slot")
    note = ""
    if ends:
        if (set(ends) != set(slots) or len(set(ends.values())) != 2
                or not set(ends.values()) <= set(cell["atoms"])
                or cell.get("attachment_by_slot") != dict.fromkeys(slots, cell["attachments"][0])):
            raise ValueError("共同成环的连接端与原分子定位不一致。")
        labels = dict(zip(slots, original["sites"], strict=True))
        note = f"共享原子 {cell['attachments'][0]+1}，" + "、".join(
            f"{labels[slot]} → 片段原子 {ends[slot]+1}" for slot in slots)
        cell["port_note"] = note
    if ends or term_key(original["term"]) != term_key(value["term"]):
        # The ring drawing is identical after closing the two bonds. Its
        # representative term cannot supply the direction for every row.
        cell["orientation"] = dict(ring=ring, term=original["term"], value=original["term"],
                                   direction=ring_note(ring) + ("。原分子" + note if note else ""))
    return cell


def _matching_locations(left, right, adjacent):
    if any(left.get(k) != right.get(k) for k in (
            "atoms", "attachments", "alignment", "attachment_by_slot", "fragment_by_slot", "bond_indices")):
        return False
    # An ID-only projection carries no atom claims. A real matrix must always
    # have a unique source and one or two distinct verified scaffold atoms.
    if not adjacent and left.keys() == right.keys() == {"id"}:
        return True
    if adjacent and equivalent_ring(left) and equivalent_ring(right):
        return (left["mapping_examples"] == right["mapping_examples"]
                and not any(left.get(k) for k in ("atoms", "attachments", "attachment_by_slot", "bond_indices")))
    anchors = left.get("attachments", ())
    return left.get("alignment") == "unique" and len(set(anchors)) == len(anchors) == (2 if adjacent else 1)


def display_review(snapshot):
    columns = display_columns(snapshot["variables"])
    if not any(c.get("joint") for c in columns):
        return snapshot
    wanted = {c["key"]: {v["id"] for v in c["values"]} for c in columns}
    originals = {(column["key"], line): v for column in snapshot["variables"] for v in column["values"]
                 if v.get("ring") for line in v["lines"]}
    remap = {}
    for column in columns:
        if not column.get("joint"):
            continue
        for value in column["values"]:
            for line in value["lines"]:
                key = column["key"], line
                if key in remap:
                    raise ValueError("同一来源行存在冲突的共同成环记录。")
                remap[key] = value
    rows = []
    for row in snapshot["rows"]:
        cells = {}
        for column in columns:
            group = column["key"].split("/")[0]
            lookup = group+"/"+column["slots"][0] if column.get("joint") else column["key"]
            source = row["cells"].get(lookup, ())
            if column.get("joint"):
                value = remap.get((column["key"], row["line"]))
                if value:
                    adjacent = value["ring"].get("kind") == "adjacent"
                    partner = group+"/"+column["slots"][1]
                    other = row["cells"].get(partner, ())
                    original = originals[lookup, row["line"]]
                    if (len(source) != 1 or len(other) != 1
                            or source[0]["id"] != original["id"]
                            or other[0]["id"] != originals[partner, row["line"]]["id"]
                            or not _matching_locations(source[0], other[0], adjacent)):
                        raise ValueError("共同成环的两端与原分子定位不一致。")
                    # The summary may collapse an explicitly reversed symmetric
                    # ring. Keep the user's actual orientation in this row.
                    cell = dict(source[0], id=value["id"])
                    if not adjacent:
                        cell = _shared_cell(cell, original, value, row, group)
                    elif original["ring"] != value["ring"]:
                        cell["orientation"] = dict(ring=original["ring"], term=original["term"],
                                                   direction=ring_note(original["ring"]))
                    matches = [cell]
                else:
                    matches = []
            else:
                matches = [cell for cell in source if cell["id"] in wanted[column["key"]]]
            if matches:
                cells[column["key"]] = matches
        rows.append(dict(row, cells=cells))
    return dict(snapshot, variables=columns, rows=rows)

import json

from rdkit import Chem

from markush.chem.term_semantics import absent_site, vacant_endpoint
from markush.chemistry import (
    ASSIGNMENT_TERM,
    ATOM_VARIABLE,
    DIRECT_ASSIGNMENT_TERMS,
    LINKED_R_VALUE,
    atom_variable_count,
    chain_length_sites,
    core_site_labels,
    direct_bond_type,
    identity,
    linked_r_layout,
    linked_r_outer_bonds,
    molecule,
    rebuild_molecule,
)
from markush.substituents.matching.local_symmetry import equivalent_hydrogen_anchors, equivalent_local_terms
from markush.substituents.matching.ring_positions import ring_examples
from .partial_evidence import read_partial_evidence
from markush.revisions.mutations import combo_key

MAX_ALIGNMENTS = 1024


def _term_on(item):
    return item.GetProp(ASSIGNMENT_TERM) if item.HasProp(ASSIGNMENT_TERM) else None


def _take_ownership(query, raw, *, parent=None, equivalent_terms=None, endpoints=None, fragment_ends=None,
                    ring_maps=None):
    """Project each reconstructed fragment onto atom and bond indices in the source SMILES."""
    # Remember the heavy atom adjacent to a labeled hydrogen before removing H.
    hydrogen_anchors = {}
    for atom in query.GetAtoms():
        atom.SetIntProp("_trace_index", atom.GetIdx())
        if atom.GetAtomicNum() == 1 and not atom.GetIsotope() and atom.GetDegree() == 1 and (term := _term_on(atom)):
            anchor = atom.GetNeighbors()[0].GetIdx()
            hydrogen_anchors[term] = anchor
            # Removing terminal H also removes its bond. A contracted linker
            # ending there still has this one real anchor, and no heavy bond.
            edge = atom.GetBonds()[0]
            if edge.HasProp(DIRECT_ASSIGNMENT_TERMS):
                for link in json.loads(edge.GetProp(DIRECT_ASSIGNMENT_TERMS)):
                    hydrogen_anchors[link] = anchor
    query = Chem.RemoveHs(query)
    Chem.AssignStereochemistry(query, cleanIt=True, force=True)
    source = molecule(raw)
    if source is None:
        return {}, "unavailable"
    params = Chem.SubstructMatchParameters()
    params.uniquify = False
    params.useChirality = True
    # Bound the total index storage even for unusually large, symmetric inputs.
    limit = min(MAX_ALIGNMENTS, max(128, 65536 // max(1, query.GetNumAtoms())))
    params.maxMatches = limit + 1
    if parent is not None:
        # The parent location is already known. Identical motifs elsewhere in the
        # input must not appear as alternative positions for its children.
        ports = [a.GetIdx() for a in query.GetAtoms() if not a.GetAtomicNum()]
        if len(ports) != 1 or len(parent["attachment_atoms"]) != 1:
            return {}, "unavailable"
        port, = ports
        anchor, = parent["attachment_atoms"]
        allowed = {*parent["atom_indices"], anchor}
        if len(allowed) != query.GetNumAtoms():
            return {}, "unavailable"
        editable = Chem.RWMol(query)
        editable.ReplaceAtom(port, Chem.AtomFromSmarts("*"), preserveProps=True)
        query = editable.GetMol()
        params.setExtraFinalCheck(lambda _, match: match[port] == anchor and set(match) == allowed)
    matches = source.GetSubstructMatches(query, params)
    if len(matches) > limit:
        return {}, "limit"
    if not matches:
        return {}, "unavailable"

    alternatives = {}
    if endpoints:
        # Keep the R-to-source correspondence before collapsing identical
        # atom ownership. A symmetric reversal may preserve the pair as a
        # set without proving which of its two atoms is the first endpoint.
        origins = {a.GetIntProp("_lock_source_index"): a.GetIdx()
                   for a in query.GetAtoms() if a.HasProp("_lock_source_index")}
        for term, pair in endpoints.items():
            if any(idx not in origins for _, idx in pair):
                endpoints[term] = None
                continue
            positions = {tuple(match[origins[idx]] for _, idx in pair) for match in matches}
            if len(positions) == 2 and ring_maps is not None:
                selected = [atom.GetIdx() for atom in query.GetAtoms() if _term_on(atom) == term]
                # Pair each fragment with its actual ordered anchors BEFORE deduplicating.
                alternatives[term] = {
                    (frozenset(match[i] for i in selected),
                     tuple((f"R{slot}", match[origins[idx]]) for slot, idx in pair))
                    for match in matches
                }
            endpoints[term] = ({f"R{slot}": i for (slot, _), i in zip(pair, next(iter(positions)))}
                               if len(positions) == 1 else None)
    atom_terms = [_term_on(atom) for atom in query.GetAtoms()]
    if fragment_ends is not None:
        # Two ports can share a scaffold atom. Only name their fragment-side
        # neighbours if every isomorphism agrees, before deduplicating ownership.
        for atom in query.GetAtoms():
            if not atom.HasProp("_fragment_ports"):
                continue
            ports = json.loads(atom.GetProp("_fragment_ports"))
            if len(ports) != 1:
                continue
            idx = atom.GetIdx()
            positions = {match[idx] for match in matches}
            if len(positions) == 1:
                fragment_ends.setdefault(atom_terms[idx], {})[f"R{ports[0]}"] = positions.pop()
    query_indices = {atom.GetIntProp("_trace_index"): atom.GetIdx() for atom in query.GetAtoms()}
    projections = {}
    joint_views = []
    core_locations = []
    # For a complete isomorphism the term of each source atom determines all
    # its incident bond labels and boundaries. Permutations within a CF3 group,
    # for example, then need only one projection. Never discard a different
    # term assignment, a hydrogen anchor, a direct bond or a partial embedding.
    collapse = (len(matches) > 1 and parent is None
                and source.GetNumAtoms() == query.GetNumAtoms()
                and source.GetNumBonds() == query.GetNumBonds()
                and not any(b.HasProp(DIRECT_ASSIGNMENT_TERMS) for b in query.GetBonds()))
    # Keep each labelled H's own attachment in the signature, even after
    # RemoveHs. Equal ownership elsewhere cannot erase a change of anchor.
    hydrogen_sites = [(term, query_indices[anchor]) for term, anchor in hydrogen_anchors.items()
                      if anchor in query_indices]
    edges = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx(),
              json.loads(b.GetProp(DIRECT_ASSIGNMENT_TERMS)) if b.HasProp(DIRECT_ASSIGNMENT_TERMS) else ())
             for b in query.GetBonds()]
    projected = set()
    for match in matches:
        if collapse:
            owner = [None] * len(match)
            for index, source_index in enumerate(match):
                owner[source_index] = atom_terms[index]
            signature = tuple(owner), tuple(match[i] for _, i in hydrogen_sites)
            if signature in projected:
                continue
            projected.add(signature)
        atoms, bonds, attachments = {}, {}, {}
        for index, term in enumerate(atom_terms):
            if term is not None:
                atoms.setdefault(term, set()).add(match[index])
        for begin, end, direct in edges:
            left, right = atom_terms[begin], atom_terms[end]
            if left is None and right is None and not direct:
                continue
            source_bond = source.GetBondBetweenAtoms(match[begin], match[end]).GetIdx()
            for term in direct:
                bonds.setdefault(term, set()).add(source_bond)
                attachments.setdefault(term, set()).update((match[begin], match[end]))
            if left is not None:
                bonds.setdefault(left, set()).add(source_bond)
                if left != right:
                    attachments.setdefault(left, set()).add(match[end])
            if right is not None and left != right:
                bonds.setdefault(right, set()).add(source_bond)
                attachments.setdefault(right, set()).add(match[begin])
        for term, index in hydrogen_sites:
            attachments.setdefault(term, set()).add(match[index])
        view = {term: tuple(tuple(sorted(group.get(term, ()))) for group in (atoms, bonds, attachments))
                for term in atoms.keys() | bonds.keys() | attachments.keys()}
        for term, position in view.items():
            projections.setdefault(term, set()).add(position)
        if equivalent_terms is not None:
            joint_views.append(view)
            core_locations.append({match[i] for i, term in enumerate(atom_terms)
                                   if term is None or ATOM_VARIABLE.fullmatch(term)})
    if (equivalent_terms is not None and parent is None and any(len(v) > 1 for v in projections.values())
            and source.GetNumAtoms() == query.GetNumAtoms()
            and source.GetNumBonds() == query.GetNumBonds()):
        try:
            # A newly added R=H may highlight either of two symmetric positions.
            # No heavy atom, bond, other H or X ownership may change with it.
            changing = [term for term, views in projections.items() if len(views) > 1]
            term = changing[0]
            if (len(changing) == 1 and term in hydrogen_anchors and not LINKED_R_VALUE.fullmatch(term)
                    and all(not atoms and not bonds and len(ends) == 1
                            for atoms, bonds, ends in projections[term])
                    and equivalent_hydrogen_anchors(source, matches, query_indices[hydrogen_anchors[term]])):
                equivalent_terms.add(term)
            else:
                equivalent_terms.update(equivalent_local_terms(source, joint_views, core_locations, limit))
        except (ValueError, RuntimeError, IndexError):
            # An unproved equivalence remains ambiguous.
            pass
    if (alternatives and parent is None and source.GetNumAtoms() == query.GetNumAtoms()
            and source.GetNumBonds() == query.GetNumBonds() and identity(source) == identity(query)):
        changing = [term for term, views in projections.items() if len(views) != 1]
        if len(changing) == 1 and changing[0] in alternatives:
            term = changing[0]
            examples = ring_examples(source, alternatives[term])
            if examples and {(e["atom_indices"], e["bond_indices"], e["attachment_atoms"])
                             for e in examples} == projections[term]:
                ring_maps[term] = examples
    return projections, "mapped"


def _record_position(entry, views, alignment):
    if len(views) == 1:
        atoms, bonds, attachments = next(iter(views))
        entry.update(alignment="unique", atom_indices=atoms, bond_indices=bonds, attachment_atoms=attachments)
        return
    entry["alignment"] = "ambiguous" if views else alignment if alignment != "mapped" else "unavailable"
    if views:
        entry["mapping_count"] = len(views)
        entry["mapping_examples"] = [
            {"atom_indices": atoms, "bond_indices": bonds, "attachment_atoms": anchors}
            for atoms, bonds, anchors in sorted(views)[:3]
        ]


def _project_children(nested, terms, raw):
    from markush.substituents.fragments.templates import child_ownership_query
    from markush.revisions.mutations import term_key
    parents = {term_key(term["term"]): term for term in terms}
    locations = {}
    for definition in nested:
        if definition["status"] != "verified":
            continue
        if definition["parent_id"]:
            parent = locations.get((definition["parent_id"], definition["parent_index"]))
        else:
            parent = parents.get(term_key(definition["fragment"]))
        if not parent or parent.get("alignment") != "unique":
            definition["position_status"] = "parent_unresolved"
            continue
        projections, alignment = {}, "unavailable"
        try:
            query = child_ownership_query(definition)
            if query is not None:
                projections, alignment = _take_ownership(query, raw, parent=parent)
        except (ValueError, RuntimeError, IndexError):
            # Retain verified concrete values even when projection cannot be proved.
            pass
        positions = []
        for index, value in enumerate(definition["values"]):
            name = value["name"]
            position = {"name": name}
            _record_position(position, projections.get(name, ()), alignment)
            positions.append(position)
            locations[definition["id"], index] = position
        definition["positions"] = positions


def _term_details(group, parts):
    core = molecule(group["core"])
    labels = core_site_labels(core) if core else {}
    chain_sites = chain_length_sites(core) if core else {}
    layout = linked_r_layout(core) if core else {}
    outer = linked_r_outer_bonds(core, layout) if core else {}
    required = {f"R{number}": label for number, label in labels.items()}
    required.update({f"X{i}": f"X{i}" for i in range(1, atom_variable_count(group) + 1)})
    entries = []
    defined = set()
    for term in parts:
        linked = LINKED_R_VALUE.fullmatch(term)
        if atom := ATOM_VARIABLE.fullmatch(term):
            slot = f"X{atom[1]}"
            defined.add(slot)
            entries.append({"term": term, "slots": [slot], "sites": [slot], "value": atom[2], "kind": "atom"})
            continue
        value = linked[2] if linked else term
        fragment = molecule(value)
        ports = sorted({a.GetAtomMapNum() for a in fragment.GetAtoms() if not a.GetAtomicNum()}) if fragment else []
        numbers = [int(linked[1][1:]), *(p for p in ports if p in outer)] if linked else ports
        slots = [f"R{number}" for number in numbers]
        if linked:
            defined.update(slots)
        else:
            defined.update(slot for slot in slots if slot not in layout)
        kind = "fragment"
        if fragment and not fragment.GetNumHeavyAtoms():
            if any(atom.GetAtomicNum() == 1 and not atom.GetIsotope() for atom in fragment.GetAtoms()):
                kind = "hydrogen"
            elif (direct := direct_bond_type(fragment)) is not None:
                kind = str(direct).lower() + "_bond"
            elif absent_site(term):
                kind = "absent"
            if len(numbers) == 1 and numbers[0] in chain_sites:
                low, _, degree = chain_sites[numbers[0]]
                if low == 0 and (kind, degree) in (("hydrogen", 1), ("single_bond", 2)):
                    kind = "repeat_zero"
        entries.append({"term": term, "slots": slots, "sites": [required.get(slot, slot) for slot in slots],
                        "value": value, "kind": kind})
        if kind == "absent":
            try:
                end = vacant_endpoint(core, numbers[0], group.get("atom_choices"))
                position = end.GetNeighbors()[0].GetAtomMapNum()
                entries[-1]["condition"] = f"X{position} 为芳香氮" if position else "连接位为芳香氮"
            except ValueError:
                entries[-1]["condition"] = "上级条件待核对"
    missing = [name for slot, name in required.items() if slot not in defined]
    return entries, missing, bool(chain_sites)


def _trace_assignment(record, group, *, rebuild_evidence=None):
    parts = group["assignments"][record["id"]]
    nested = []
    if group.get("sub_definitions"):
        from markush.substituents.fragments.split import trace_sub_definitions
        nested = trace_sub_definitions(group, parts)
    try:
        terms, missing_sites, has_chain_length = _term_details(group, parts)
    except ValueError as error:
        return {"group": group["name"], "core": group["core"], "terms": [
            {"term": term, "value": term, "kind": "unresolved", "sites": [], "slots": []} for term in parts
        ], "missing_sites": [], "status": "rebuild_failed", "reason": str(error),
                **({"sub_definitions": nested} if nested else {})}
    result = {"group": group["name"], "core": group["core"], "terms": terms, "missing_sites": missing_sites}
    if nested:
        result["sub_definitions"] = nested
    fragment_ends = {} if any(len(t["slots"]) == 2 and not LINKED_R_VALUE.fullmatch(t["term"])
                              for t in terms) else None
    try:
        product = rebuild_molecule(group["core"], parts, x_sites=atom_variable_count(group),
                                   atom_choices=group.get("atom_choices"), trace=True, input_key=record["key"],
                                   evidence=rebuild_evidence, trace_ports=fragment_ends is not None)
    except ValueError as error:
        return {**result, "status": "rebuild_failed", "reason": str(error)}
    if identity(product) != record["key"]:
        return {**result, "status": "rebuild_mismatch", "reason": "按编号回拼不一致。"}
    equivalent_terms = set()
    allow_swaps = not group.get("sub_definitions") and not has_chain_length
    endpoints = {}
    if any(entry["term"].count("*") == 2 for entry in terms):
        from markush.substituents.matching.adjacent_rings import adjacent_pair
        core = molecule(group["core"])
        for entry in terms:
            if pair := adjacent_pair(core, entry["term"]):
                endpoints[entry["term"]] = pair
    ring_maps = {}
    projections, alignment = _take_ownership(
        product, record.get("raw") or record["key"], equivalent_terms=equivalent_terms if allow_swaps else None,
        endpoints=endpoints, fragment_ends=fragment_ends,
        ring_maps=ring_maps if allow_swaps and not group.get("pins") else None)
    for entry in terms:
        if entry["kind"] == "absent":
            entry["alignment"] = "not_applicable"
            continue
        _record_position(entry, projections.get(entry["term"], ()), alignment)
        if entry["alignment"] == "unique" and (mapped := endpoints.get(entry["term"])):
            if set(mapped.values()) == set(entry["attachment_atoms"]):
                entry["attachment_by_slot"] = mapped
        if (entry["alignment"] == "unique" and len(entry["slots"]) == 2
                and len(entry["attachment_atoms"]) == 1 and not LINKED_R_VALUE.fullmatch(entry["term"])):
            entry["attachment_by_slot"] = dict.fromkeys(entry["slots"], entry["attachment_atoms"][0])
            ends = (fragment_ends or {}).get(entry["term"], {})
            if set(ends) == set(entry["slots"]) and len(set(ends.values())) == 2:
                entry["fragment_by_slot"] = ends
        if entry["term"] in ring_maps and entry["alignment"] == "ambiguous":
            entry.update(alignment="equivalent", equivalence_reason="adjacent_ring",
                         mapping_examples=ring_maps[entry["term"]])
        elif entry["term"] in equivalent_terms and entry["alignment"] == "ambiguous":
            reason = "symmetric_hydrogen" if entry["kind"] == "hydrogen" else "local_branch"
            entry.update(alignment="equivalent", equivalence_reason=reason)
    if nested:
        _project_children(nested, terms, record.get("raw") or record["key"])
    return {**result, "status": "rebuilt"}


def _listed_coverage(record, check):
    if record["problems"]:
        return "input_issue"
    if not check:
        return "pending"
    if record["id"] in check["covered_ids"]:
        return "covered"
    if check["scope"] == "finite" and not check["truncated"]:
        return "not_listed"
    return "partial"


def input_assignment_trace(record, rules, previous_rules=None, coverage_result=None, *, snapshot=None):
    source = {key: record.get(key) for key in ("id", "line", "raw", "key")}
    result = {"source": source, "problems": record["problems"], "warnings": record.get("warnings", []),
              "listed_coverage": _listed_coverage(record, coverage_result)}
    if record["problems"]:
        return {**result, "status": "input_issue", "assignments": []}
    evidence = [{"group": group["name"], **entry} for group in rules["groups"]
                if (entry := read_partial_evidence(group, record["id"]))]
    if evidence:
        result["partial_evidence"] = evidence
    assignments = snapshot["assignments"] if snapshot else [
        _trace_assignment(record, group) for group in rules["groups"] if record["id"] in group["assignments"]
    ]
    if not assignments:
        status = "unassigned"
    elif len(assignments) > 1:
        status = "multiple_assignments"
    else:
        status = assignments[0]["status"]
    result.update(status=status, assignments=assignments)
    if previous_rules:
        for group in previous_rules["groups"]:
            if record["id"] in group["assignments"]:
                if (status == "rebuilt" and group["core"] == assignments[0]["core"]
                        and combo_key(group["assignments"][record["id"]]) ==
                        combo_key(t["term"] for t in assignments[0]["terms"])):
                    continue
                original = _trace_assignment(record, group)
                if original["status"] == "rebuilt":
                    result["previous_assignment"] = original
                    break
    return result

"""Collapse proven permutations of unbound ports, never alternative scaffold cuts."""
import re
from collections import Counter, defaultdict
from itertools import permutations
from math import factorial, prod

from rdkit import Chem

from markush.chemistry import (LINKED_R_VALUE, atom_variable_count, chain_length_sites, core_site_labels,
                        custom_variable_label, is_atom_variable, molecule, rebuild)
from markush.revisions.mutations import combo_key, term_key
from .adjacent_rings import interchangeable_pairs, orientation_key


PERMUTATION_LIMIT = 48  # Per anchor, never the product of unrelated sites.


def _label_family(label):
    """Do not mix an explicit role with an anonymous port, or two different roles."""
    if not label:
        return "R", 0
    if label.startswith("环"):
        return None
    numbered = re.fullmatch(r"([A-Za-z]+)(\d+)([a-z]?)", label)
    if numbered:
        return (numbered[1], numbered[3]), int(numbered[2])
    # Two single-letter aliases have explicit drawing order. A descriptive
    # name alone cannot prove the same role as a differently named site.
    if re.fullmatch("[A-Za-z]", label):
        return "alias", 0
    return None


def _sibling_sets(group):
    if group.get("combinations") == [] or group.get("attachment") or group.get("positions"):
        return []
    core = molecule(group["core"])
    if not core:
        return []
    defined = set(chain_length_sites(core))
    for definition in group.get("sub_definitions") or ():
        if not isinstance(definition, dict) or not isinstance(definition.get("site"), int):
            return []
        defined.add(definition["site"])
    pinned = set()
    for pin in group.get("pins") or ():
        if (pin.get("core") != group["core"] or not pin.get("atoms")
                or not set(pin["atoms"]) <= set(range(core.GetNumAtoms()))):
            return []
        pinned.update(pin["atoms"])
    siblings = defaultdict(list)
    sites = set()
    for atom in core.GetAtoms():
        if atom.GetAtomicNum():
            continue
        tag = atom.GetAtomMapNum()
        if not tag or tag in sites:
            return []
        sites.add(tag)
        if (atom.GetDegree() != 1 or atom.GetIsotope() or atom.GetFormalCharge()
                or tag in defined or atom.GetIdx() in pinned
                or atom.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE):
            continue
        root = atom.GetNeighbors()[0]
        if (not root.GetAtomicNum() or root.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED or
                any(b.GetBondDir() != Chem.BondDir.NONE or b.GetStereo() != Chem.BondStereo.STEREONONE
                    for b in root.GetBonds())):
            continue
        label = custom_variable_label(atom)
        family = _label_family(label)
        if family is not None:
            role, number = family
            siblings[root.GetIdx(), role].append((number if label else tag, atom.GetIdx(), tag))
    return [tuple(tag for _, _, tag in sorted(s)) for s in siblings.values()
            if 1 < len(s) and factorial(len(s)) <= PERMUTATION_LIMIT]


def free_permutations(group, *, trace=None):
    """Identity plus local generators. Independent sites never require a Cartesian table."""
    sets = _sibling_sets(group)
    if not sets:
        return []
    identity = {k: k for siblings in sets for k in siblings}
    maps = [identity]
    limits = group.get("combinations")
    allowed = {combo_key(terms) for terms in limits} if limits else None
    for siblings in sets:
        for order in permutations(siblings):
            if order == siblings:
                continue
            mapping = {**identity, **dict(zip(siblings, order))}
            if allowed is not None:
                # A finite scope must be closed under the entire swap, including
                # terms on other anchors and any constraints on their combination.
                local = [{k: k for k in siblings}, dict(zip(siblings, order))]
                if not all((pieces := _fragments(parts, local)) and
                           _renumber(pieces, mapping) in allowed for parts in allowed):
                    continue
            maps.append(mapping)
    if trace:
        trace.permutations = dict(count=prod(factorial(len(s)) for s in sets),
                                  generators=len(maps)-1, per_anchor_limit=PERMUTATION_LIMIT)
    return maps if len(maps) > 1 else []


def _fragments(terms, maps):
    fixed, fragments, ports = [], [], Counter()
    for term in terms:
        if is_atom_variable(term) or LINKED_R_VALUE.fullmatch(term):
            fixed.append(term_key(term))
            continue
        fragment = molecule(term)
        if fragment is None:
            return None
        attached = [a.GetAtomMapNum() for a in fragment.GetAtoms() if not a.GetAtomicNum()]
        if not set(attached).intersection(maps[0]):
            fixed.append(term_key(term))
            continue
        if len(attached) != 1:
            # The generators must explicitly authorize both ends of this
            # path. Ordinary bridges never gain a reversal from two free sites.
            if (len(attached) != 2 or len(Chem.GetMolFrags(fragment)) != 1
                    or {m[attached[0]] for m in maps if attached[0] in m} != set(attached)):
                return None
        fragments.append(fragment)
        ports.update(attached)
    if any(ports[k] != 1 for k in maps[0]):
        return None
    return fixed, fragments


def _renumber(fragments, mapping):
    fixed, varying = fragments
    changed = list(fixed)
    for fragment in varying:
        copy = Chem.Mol(fragment)
        for atom in copy.GetAtoms():
            port = atom.GetAtomMapNum()
            if not atom.GetAtomicNum() and port in mapping:
                atom.SetAtomMapNum(mapping[port])
        changed.append(Chem.MolToSmiles(copy, isomericSmiles=True))
    return tuple(sorted(changed))


def branch_rank(mol):
    """Normalize the single attachment, preserving isotopes and stereochemistry."""
    copy = Chem.Mol(mol)
    end, = [a for a in copy.GetAtoms() if not a.GetAtomicNum()]
    end.SetAtomMapNum(1)
    text = Chem.MolToSmiles(copy, isomericSmiles=True)
    return text != "[H][*:1]", copy.GetNumHeavyAtoms(), text


def _rank(terms, maps):
    # Compare by numeric site order. Dummy atoms and hydrogen add no size.
    # Equal sizes use a rooted isomeric key independent of the input label.
    if not maps:
        return (), combo_key(terms)
    local = _row_maps(maps, [terms])
    parsed = _fragments(terms, local) if local else None
    keys = {}
    if parsed:
        for mol in parsed[1]:
            ends = [a for a in mol.GetAtoms() if not a.GetAtomicNum()]
            if len(ends) == 1:
                tag = ends[0].GetAtomMapNum()
                keys[tag] = branch_rank(mol)
    return tuple((k, keys[k]) for k in maps[0] if k in keys), combo_key(terms)


def _orbit(terms, maps):
    fragments = _fragments(terms, maps)
    return {_renumber(fragments, m) for m in maps} if fragments else set()


def _closure_maps(group, options, maps):
    """Extend the local generators only for a proved common adjacent closure."""
    pairs = interchangeable_pairs(group, options)
    if not pairs:
        return maps
    identity = dict(maps[0]) if maps else {}
    pairs = [(a, b) for a, b in pairs if a not in identity and b not in identity]
    if not pairs:
        return maps
    for a, b in pairs:
        identity.update({a: a, b: b})
    result = [{**identity, **m} for m in maps] if maps else [identity]
    for a, b in pairs:
        result.append({**identity, a: b, b: a})
    return result


def exchange_targets(group, parts, maps=None, *, include_closures=False):
    """Swap independent branches or the two ends of a single proven closure."""
    if group.get("attachment") or group.get("positions"):
        return {}
    maps = free_permutations(group) if maps is None else maps
    if include_closures:
        maps = _closure_maps(group, [parts], maps)
    maps = _row_maps(maps, [parts]) if maps else []
    parsed = _fragments(parts, maps) if maps else None
    if not parsed:
        return {}
    terminals, closures = set(), set()
    for fragment in parsed[1]:
        ports = [a.GetAtomMapNum() for a in fragment.GetAtoms() if not a.GetAtomicNum()]
        if len(ports) == 1:
            terminals.update(ports)
        elif include_closures:
            closures.add(tuple(sorted(ports)))
    result = {}
    for mapping in maps:
        pair = sorted(i for i, j in mapping.items() if i != j)
        if len(pair) == 2 and (set(pair) <= terminals or tuple(pair) in closures):
            changed = _renumber(parsed, mapping)
            if changed != combo_key(parts):
                result[tuple(pair)] = changed
    return result


def _projection(row, group, parts, proof=None):
    from markush.substituents.review.assignment_trace import _trace_assignment, input_assignment_trace
    # Defined parent ports are fixed by _sibling_sets. Project the top-level
    # terms without attempting to select a nested definition for this preview.
    single = {**group, "name": "核对", "assignments": {row["id"]: parts}, "sub_definitions": []}
    if proof is not None:
        # The exact same product proves stereocentre recovery and atom
        # ownership. _trace_assignment checks its isomeric identity first.
        if row["problems"]:
            return None
        checked = _trace_assignment(row, single, rebuild_evidence=proof)
        return checked["terms"] if checked["status"] == "rebuilt" and not checked["missing_sites"] else None
    result = input_assignment_trace(row, {"groups": [single]})
    if result["status"] != "rebuilt" or len(result["assignments"]) != 1:
        return None
    checked = result["assignments"][0]
    return None if checked["missing_sites"] else checked["terms"]


def preview_terms(row, group, parts):
    """Return input atom and anchor evidence for display, or nothing for an unreadable cut."""
    try:
        return _projection(row, group, parts) or []
    except (ValueError, RuntimeError, OverflowError):
        return []


def _projected(row, group, parts):
    terms = _projection(row, group, parts)
    return terms is not None and all(
        t["alignment"] in ("unique", "equivalent", "not_applicable") for t in terms)


def _stable_maps(row, group, options, maps):
    """An ambiguous attachment elsewhere must remain visible, with all its alignments."""
    blocked = set()
    for parts in options:
        terms = _projection(row, group, parts)
        if terms is None:
            return []
        for term in terms:
            if term["alignment"] not in ("unique", "equivalent"):
                blocked.update(int(s[1:]) for s in term["slots"] if s.startswith("R") and s[1:].isdigit())
    return _without(maps, blocked)


def _independent_pair(core, root, parts, maps):
    """Two independent, complete single-port branches at an unlabelled carbon."""
    anchor = core.GetAtomWithIdx(root)
    ports = {a.GetAtomMapNum() for a in anchor.GetNeighbors()
             if not a.GetAtomicNum() and a.GetAtomMapNum() in maps[0]}
    if anchor.GetAtomicNum() != 6 or len(ports) != 2:
        return False
    parsed = _fragments(parts, maps)
    if not parsed:
        return False
    sizes = []
    for mol in parsed[1]:
        ends = [a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()]
        if not ports.intersection(ends):
            continue
        if len(ends) != 1 or len(Chem.GetMolFrags(mol)) != 1:
            return False
        if not mol.GetNumHeavyAtoms() and Chem.MolToSmiles(mol) != f"[H][*:{ends[0]}]":
            return False
        sizes.append(mol.GetNumHeavyAtoms())
    return len(sizes) == 2 and max(sizes) > 0


def _consistent_stereo(group, row, options, maps):
    """Keep row-specific tetrahedra when only the two free labels change.

    A closure is one observed value. Both orientations must yield the same
    labelled isomeric ring and the original product, including internal stereo.
    """
    from markush.substituents.review.joint_values import verified_closures

    core = molecule(group["core"])
    roots = {a.GetNeighbors()[0].GetIdx() for a in core.GetAtoms()
             if not a.GetAtomicNum() and a.GetAtomMapNum() in maps[0]}
    first = None
    for parts in options:
        rings, centers = verified_closures(group, parts, row["id"], row["key"])
        closed = {i for ring in rings.values() for i in (ring["anchors"] if "anchors" in ring else [ring["anchor"]])}
        # The formula leaves this carbon unspecified. Each orientation
        # must independently reproduce this row with its own parity proof.
        independent = (centers & roots) - closed
        if any(not _independent_pair(core, i, parts, maps) for i in independent):
            return False
        signatures = []
        for ring in rings.values():
            if ring.get("kind") == "adjacent":
                left, right = (int(slot[1:]) for slot in ring["slots"])
                symmetric = any(m.get(left) == right for m in maps)
                figure = orientation_key(ring) if symmetric else ring["figure"]
                signatures.append((ring["slots"], figure, ""))
            else:
                signatures.append((ring["slots"], ring["figure"], ring.get("stereo", "")))
        signature = independent, sorted(signatures)
        if first is not None and first != signature:
            return False
        first = signature
    return True


def _bridge_signature(projected, labels):
    """Compare physical sources and labelled paths, ignoring only sibling numbering."""
    result, ports = [], Counter()
    bridge = False
    for part in projected:
        if part["kind"] == "absent" and part["alignment"] == "not_applicable":
            # A vacant aromatic N site stays fixed, it is never a movable H.
            result.append((part["term"], (), (), ()))
            continue
        if part["alignment"] != "unique":
            return None
        term = part["term"]
        if not is_atom_variable(term):
            mol = molecule(term)
            if not mol or len(Chem.GetMolFrags(mol)) != 1:
                return None
            ends = [a for a in mol.GetAtoms() if not a.GetAtomicNum()]
            sites = [a.GetAtomMapNum() for a in ends]
            ports.update(sites)
            renamed = [labels.get(i, i) for i in sites]
            # Two ends on the same anchor describe a ring direction, not
            # independent sibling labels. Never quotient that orientation here.
            if len(set(renamed)) != len(sites) or len(part["attachment_atoms"]) != len(sites):
                return None
            if len(sites) > 1 and any(i in labels for i in sites):
                bridge = True
            for atom, label in zip(ends, renamed, strict=True):
                atom.SetAtomMapNum(label)
            term = Chem.MolToSmiles(mol, isomericSmiles=True)
        result.append((term, tuple(part["atom_indices"]), tuple(part["bond_indices"]),
                       tuple(part["attachment_atoms"])))
    if bridge and all(ports[i] == 1 for i in labels):
        return tuple(sorted(result))


def _bridge_rank(parts, labels):
    """Compare attached groups at each interchangeable site, independent of dummy numbers."""
    by_site = {}
    for term in parts:
        if is_atom_variable(term):
            continue
        fragment = molecule(term)
        ends = [a for a in fragment.GetAtoms() if not a.GetAtomicNum()]
        for end in ends:
            site = end.GetAtomMapNum()
            if site not in labels:
                continue
            rooted = Chem.Mol(fragment)
            for a in ends:
                rooted.GetAtomWithIdx(a.GetIdx()).SetAtomMapNum(1 if a.GetIdx() == end.GetIdx() else 2)
            by_site[site] = (fragment.GetNumHeavyAtoms(), Chem.MolToSmiles(rooted, isomericSmiles=True))
    return tuple(by_site[k] for k in labels), combo_key(parts)


def _bridge_choices(group, row, item, maps, preserved):
    """Prefer complete isomeric cuts to a different landing needing input-only stereo.

    A normal bridge can use one of two interchangeable labels at each end.
    Keep the endpoint atoms, oriented fragment, X values and every actual cut.
    The raw/manual solver still exposes the original choices.
    """
    opts = item["options"]
    if (not maps or item.get("unsplit") or group.get("pins") or group.get("sub_definitions")
            or group.get("combinations") is not None or not any(t.count("*") > 1 for t in opts[0])
            or any(LINKED_R_VALUE.fullmatch(t) for parts in opts for t in parts)):
        return None
    labels = {i: min(m[i] for m in maps) for i in maps[0]}
    # Do not prefer a bridge over a genuinely different unbridged cut.
    if not all(any(t.count("*") > 1 and any(int(n) in labels for n in re.findall(r":(\d+)\]", t))
                   for t in parts) for parts in opts):
        return None
    canonical = dict(row, raw=row["key"])
    atoms = set(range(molecule(row["key"]).GetNumAtoms()))
    cuts, direct, dependent = defaultdict(list), set(), set()
    placements, inherited = set(), set()
    for parts in opts:
        proof = {}
        projected = _projection(canonical, group, parts, proof)
        if not projected or any(t["alignment"] != "unique" for t in projected if t["kind"] != "absent"):
            return None
        outside = {i for t in projected if t["kind"] not in ("atom", "absent") for i in t["atom_indices"]}
        placement = tuple(sorted(atoms - outside))
        variables = tuple(sorted(t for t in parts if is_atom_variable(t)))
        if proof.get("centers"):
            inherited.add(placement)
            dependent.add(variables)
            continue
        token = _bridge_signature(projected, labels)
        if not token:
            return None
        cuts[token].append(parts)
        placements.add(placement)
        direct.add(variables)
    # A row-specific rescue is still needed if it is the only evidence for
    # an X choice. Unexplained alignments and saved orientations stay manual.
    if (not cuts or not any(len(c) > 1 for c in cuts.values())
            or not dependent <= direct or inherited & placements
            or not {tuple(a) for a in item.get("alignments", ())} <= placements | inherited
            or (preserved and not any(combo_key(p) == preserved for c in cuts.values() for p in c))):
        return None
    chosen = [min(c, key=lambda p: (combo_key(p) != preserved, _bridge_rank(p, labels))) for c in cuts.values()]
    if len(chosen) == len(opts) or not all(_projected(row, group, parts) for parts in chosen):
        return None
    return chosen, sorted(placements)


def _row_maps(maps, options):
    """A multi-anchor fragment binds only the sites it actually touches."""
    blocked = set()
    for term in {t for parts in options for t in parts}:
        if is_atom_variable(term) or LINKED_R_VALUE.fullmatch(term):
            continue
        mol = molecule(term)
        if not mol:
            return []
        ends = [a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()]
        if len(ends) <= 1:
            continue
        if (len(ends) == 2 and len(Chem.GetMolFrags(mol)) == 1
                and {m.get(ends[0]) for m in maps} == set(ends)):
            continue
        blocked.update(ends)
    return _without(maps, blocked)


def _without(maps, blocked):
    if not blocked:
        return maps
    allowed = [m for m in maps if all(m.get(k, k) == k for k in blocked)]
    moving = {i for m in allowed for i, j in m.items() if i != j}
    return [{k: m[k] for k in m if k in moving} for m in allowed] if moving else []


def _classes(choices, maps):
    """Walk only observed choices, never all products of independent permutations."""
    remaining = set(choices)
    for start in choices:
        if start not in remaining:
            continue
        remaining.remove(start)
        queue = [start]
        for token in queue:
            orbit = _orbit(choices[token], maps)
            if token not in orbit:
                raise ValueError("无法核对该取值的连接端。")
            neighbors = remaining.intersection(orbit)
            queue.extend(sorted(neighbors))
            remaining.difference_update(neighbors)
        yield queue


def _proof(group, row, options, maps):
    if any(ch in row["key"] for ch in ("@", "/", "\\")):
        if not _consistent_stereo(group, row, options, maps):
            return "stereo_unproven"
    elif any(rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                     atom_choices=group.get("atom_choices")) != row["key"] for parts in options):
        return "rebuild_mismatch"
    return None


def _same_ring_sources(row, group, members, maps):
    """Endpoint reversal cannot change the exterior atom set, the two anchors or the actual ring."""
    from markush.substituents.review.joint_values import verified_closures

    first = None
    for parts in members:
        projected = _projection(row, group, parts)
        if projected is None:
            return False
        rings, _ = verified_closures(group, parts, row["id"], row["key"])
        signature = []
        for term in projected:
            ring = rings.get(term["term"])
            if not ring or ring.get("kind") != "adjacent":
                continue
            left, right = (int(slot[1:]) for slot in ring["slots"])
            if not any(m.get(left) == right for m in maps):
                continue
            if term["alignment"] != "unique" or len(term["attachment_atoms"]) != 2:
                return False
            signature.append((ring["slots"], term["atom_indices"], term["attachment_atoms"], orientation_key(ring)))
        if not signature or first is not None and first != sorted(signature):
            return False
        first = sorted(signature)
    return True


def _restriction(group, options):
    """Describe only sibling positions which still differ in the displayed options."""
    values = defaultdict(set)
    for parts in options:
        for term in parts:
            if is_atom_variable(term) or LINKED_R_VALUE.fullmatch(term):
                continue
            for tag in re.findall(r":(\d+)\]", term):
                values[int(tag)].add(term)
    varying = {tag for tag, variants in values.items() if len(variants) > 1}
    if len(varying) < 2:
        return None
    core = molecule(group["core"])
    names = core_site_labels(core)
    locked = {i for pin in group.get("pins") or () for i in pin.get("atoms", ())}
    defined = {d.get("site") for d in group.get("sub_definitions") or () if isinstance(d, dict)}
    by_root = defaultdict(list)
    for atom in core.GetAtoms():
        if not atom.GetAtomicNum() and atom.GetAtomMapNum() in varying and atom.GetDegree() == 1:
            by_root[atom.GetNeighbors()[0].GetIdx()].append(atom)
    explanations = []
    for idx, atoms in by_root.items():
        if len(atoms) < 2:
            continue
        sites = sorted(a.GetAtomMapNum() for a in atoms)
        label = "、".join(names[s] for s in sites)
        held = [names[a.GetAtomMapNum()] for a in atoms if a.GetIdx() in locked]
        root = core.GetAtomWithIdx(idx)
        if held:
            explanations.append(("pinned_sites", f"{'、'.join(held)} 已锁定，请核对 {label} 的归属。"))
        elif defined.intersection(sites) or any(custom_variable_label(a) for a in atoms):
            explanations.append(("defined_sites", f"请按 {label} 的变量定义核对归属。"))
        elif group.get("combinations") is not None:
            explanations.append(("limited_combinations", f"请按已限定的组合核对 {label} 的归属。"))
        elif root.GetChiralTag() or any(b.GetStereo() or b.GetBondDir() for b in root.GetBonds()):
            explanations.append(("stereo_bound", f"请核对 {label} 的连接方向和立体构型。"))
    if explanations:
        return explanations[0][0], "".join(message for _, message in explanations)
    return None


def _single_ring(group, row, parts):
    from .ring_positions import equivalent_ring

    if (group.get("pins") or group.get("sub_definitions") or group.get("combinations") is not None
            or not any(term.count("*") == 2 for term in parts)):
        return False
    terms = _projection(row, group, parts)
    return (bool(terms) and any(equivalent_ring(t) for t in terms)
            and all(t.get("alignment") in ("unique", "not_applicable") or equivalent_ring(t) for t in terms))


def collapse(group, records, auto, pending, *, protected=(), preferred=None, require_match=False, trace=None,
             stage="equivalence", keep_manual=False):
    """Remove proved label swaps inside each real allocation. Never infer a cut or landing."""
    siblings = free_permutations(group, trace=trace) if pending else []
    folded = []
    for row in records:
        key = row["id"]
        item = pending.get(key)
        if not item:
            continue

        def skip(code):
            if trace:
                trace.reason(stage, key, code)

        opts = item.get("options", [])
        if (row["problems"] or key in (group.get("partial_evidence") or {})
                or item.get("candidates_truncated") or item.get("code") in ("search_limited", "calculation_failed")):
            skip("incomplete")
            continue
        if (len(opts) == 1 and item.get("code") == "ambiguous_assignment"
                and not keep_manual and key not in protected and not item.get("unsplit")
                and not item.get("reviewed_cut") and not item.get("inner_link")):
            prior = (preferred or {}).get(key)
            if key in (preferred or {}) and (not prior or combo_key(prior) != combo_key(opts[0])):
                skip("preferred_missing")
                continue
            try:
                if _single_ring(group, row, opts[0]):
                    auto[key] = opts[0]
                    del pending[key]
                    folded.append(key)
                    continue
            except (ValueError, RuntimeError, OverflowError) as error:
                if trace:
                    trace.error(key, "_single_ring", error, stage=stage)
                skip("proof_error")
                continue
        if len(opts) < 2 or item.get("code") not in (None, "ambiguous_assignment"):
            skip("not_ambiguous")
            continue

        def explain(remaining):
            if restriction := _restriction(group, remaining):
                code, item["reason"] = restriction
                skip(code)

        multiple = len(item.get("alignments") or []) > 1
        maps = siblings if multiple else _closure_maps(group, opts, siblings)
        if not maps:
            skip("multiple_alignments" if multiple else "no_free_pairs")
            explain(opts)
            continue
        prior = (protected.get(key) or {}).get("chosen") if isinstance(protected, dict) else None
        if key in protected and not prior:
            skip("history_protected")
            continue
        try:
            if not keep_manual and key not in protected and siblings and maps is siblings:
                function = "_bridge_choices"
                original = (preferred or {}).get(key)
                if require_match and key in (preferred or {}) and not original:
                    skip("preferred_missing")
                    continue
                bridge = _bridge_choices(group, row, item, siblings, combo_key(original) if original else None)
                if bridge:
                    representatives, placements = bridge
                    if len(representatives) == 1:
                        auto[key] = representatives[0]
                        del pending[key]
                        folded.append(key)
                    else:
                        item.update(options=representatives, folded_ports=True,
                                    alignments=placements if len(placements) > 1 else [])
                    continue
            function = "_row_maps"
            local = _row_maps(maps, opts)
            if multiple and local:
                function = "_projection"
                local = _stable_maps(row, group, opts, local)
                skip("multiple_alignments")
                item["reason"] = "骨架有多种对齐位置，请核对高亮的连接位置及其取值。"
            if not local:
                skip("multiple_alignments" if multiple else "bound_endpoints")
                continue
            choices = {combo_key(parts): parts for parts in opts}
            if item.get("unsplit"):
                # The standalone solver reports the full intersection. Identical
                # siblings can be in it too. An actual uncut tail is not included
                # in the completed assignments, so cannot authorize a reduction.
                common = Counter(combo_key(item["unsplit"]))
                if any(not common <= Counter(token) for token in choices):
                    skip("unsplit_not_shared")
                    continue
            original = prior or (preferred or {}).get(key)
            preserved = combo_key(original) if original else None
            if (prior or (require_match and key in (preferred or {}))) and preserved not in choices:
                skip("preferred_missing")
                continue
            function = "_orbit"
            saved = set(preserved) if preserved in choices else set()
            representatives = []
            failed = None
            for cluster in _classes(choices, local):
                if len(cluster) == 1:
                    representatives.append(choices[cluster[0]])
                    continue
                function = "_consistent_stereo" if any(c in row["key"] for c in "@/\\") else "rebuild"
                members = [choices[t] for t in cluster]
                problem = _proof(group, row, members, local)
                function = "_projected"
                if not problem and not multiple and not all(_projected(row, group, p) for p in members):
                    problem = "projection_unproven"
                if not problem and maps is not siblings:
                    function = "_same_ring_sources"
                    if not _same_ring_sources(row, group, members, local):
                        problem = "ring_direction_unproven"
                function = "_orbit"
                if problem:
                    failed = problem
                    representatives.extend(choices[t] for t in cluster)
                    continue
                # Keep the saved orientation even on other real cuts. Only the
                # already-proven interchangeable terms can vary in this class.
                function = "_rank"
                token = min(cluster, key=lambda k: (len(saved.difference(k)), _rank(choices[k], local)))
                representatives.append(choices[token])
                function = "_orbit"
            if failed:
                skip(failed)
                item["reason"] = "连接位置或构型未能核完，请单独核对保留的归属。"
            if len(representatives) == len(opts):
                if not failed:
                    skip("no_reduction")
                    if not multiple:
                        explain(opts)
                continue
            if len(representatives) == 1 and multiple:
                # The last option may still mean different real scaffold placements.
                continue
            if len(representatives) == 1 and not keep_manual and key not in protected:
                auto[key] = representatives[0]
                del pending[key]
                folded.append(key)
            else:
                item["options"] = representatives
                if not multiple and not failed:
                    item["folded_ports"] = True
                    explain(representatives)
                if len(representatives) == 1 and key in protected:
                    item["reason"] = "已保留原来的人工选择，请核对后继续。"
        except (ValueError, RuntimeError, OverflowError) as error:
            if trace:
                trace.error(key, function, error, stage=stage)
            skip("proof_error")
            item["reason"] = "连接位置或构型未能核完，请保留原选择并单独核对。"
    return folded

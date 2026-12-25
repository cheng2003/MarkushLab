"""Batch and edited drawings share the same finite, round-trip checked row candidates."""
from collections import defaultdict
from functools import partial
from itertools import combinations, islice, permutations, product
from math import prod
from time import monotonic

from rdkit import Chem, rdBase

from markush.substituents.review.assignment_trace import input_assignment_trace
from markush.chemistry import (ATOM_VARIABLE, DUMMY_ATOM, ELEMENT_VALUES, LINKED_R_VALUE, atom_variable_count,
                        atom_variable_positions, chain_length_sites, core_site_labels, decompose,
                        draft_attachment_atoms, linked_r_layout, molecule, normalize_markush_smiles, rebuild,
                        serialize_draft_mol, set_x1_element, validated_formula_smiles, x1_atom)
from markush.chem.term_semantics import (CandidateSearchLimit, ChemicalExclusion, ReconstructionUncertain,
                             absent_site, remove_vacant, vacant_endpoint)
from markush.revisions.mutations import combo_key, remap_ports, term_key
from markush.formulas.total_formula import MAX_SITES, find_placements, variable_template

MAX_ROW_CHOICES = 64
MAX_X_COMBINATIONS = 16
MAX_X_ALIGNMENTS = 256
MAX_CONCRETE_TRIALS = 64
MAX_PLACEMENT_TRIALS = 256
MAX_GAP_ROWS = 256


def concrete_core(group, values):
    core = molecule(group["core"])
    count = atom_variable_count(group)
    if count:
        positions = atom_variable_positions(core, count, atom_choices=group.get("atom_choices"))
        choices = dict(term.split("=", 1) for term in values)
        for i, atom in positions.items():
            symbol = choices.get(f"X{i}")
            if symbol not in ELEMENT_VALUES:
                raise ValueError(f"缺少 X{i} 取值")
            atom.SetAtomMapNum(0)
            set_x1_element(atom, ELEMENT_VALUES[symbol])
    return core


def possible_absences(core, choices):
    if not choices:
        return
    for site, atom in draft_attachment_atoms(core).items():
        if atom.GetDegree() != 1:
            continue
        try:
            vacant_endpoint(core, site, choices)
        except ChemicalExclusion:
            continue
        yield site


def concrete_variants(group, options):
    """Sanitize only after removing each possible subset of absent aromatic N ports.

    Two subsets with the same unlabelled graph can assign a substituent to
    different sites. Keep both. Charge even rejected variants to one budget.
    """
    choices = group.get("atom_choices")
    remaining = MAX_CONCRETE_TRIALS
    for option in options:
        if not option:
            yield group["core"], [], []
            continue
        variables = [f"X{i}={s}" for i, s in enumerate(option, 1)]
        base = concrete_core(group, variables)
        possible = sorted(possible_absences(base, choices))
        remaining -= 1 << len(possible)
        if remaining < 0:
            raise CandidateSearchLimit("X 取值与局部缺位组合超过搜索上限，请缩小取值范围。")
        for size in range(len(possible) + 1):
            for vacant in combinations(possible, size):
                concrete = remove_vacant(Chem.Mol(base), vacant, choices)
                with rdBase.BlockLogs():
                    try:
                        Chem.SanitizeMol(concrete)
                    except (Chem.AtomValenceException, Chem.KekulizeException, Chem.AtomKekulizeException):
                        continue
                yield serialize_draft_mol(concrete), variables, [f"[*:{i}]" for i in vacant]


def _stereo_count(mol):
    return (sum(bool(a.GetChiralTag()) for a in mol.GetAtoms()),
            sum(bool(b.GetStereo()) for b in mol.GetBonds()))


def _without_stereo(mol):
    # Only a comparison key. Never return a stripped structure as a candidate.
    copy = Chem.Mol(mol)
    Chem.RemoveStereochemistry(copy)
    return serialize_draft_mol(copy)


def _stereo_extension(before, after):
    if after is None or _without_stereo(before) != _without_stereo(after):
        return False
    if sum(_stereo_count(after)) <= sum(_stereo_count(before)):
        return False
    # RDKit's substructure match by itself ignores atom map numbers. Require
    # one exact labelled isomorphism that also respects all existing stereo.
    return any(all(before.GetAtomWithIdx(i).GetAtomMapNum() == after.GetAtomWithIdx(j).GetAtomMapNum()
                   for i,j in enumerate(order))
               for order in after.GetSubstructMatches(before, useChirality=True, uniquify=False, maxMatches=128))


def _stereo_gap(original, completed, parts, target, *, can_suggest):
    """A subcore inferred during decomposition is never authority to edit the drawing."""
    before, after = molecule(original), molecule(completed)
    if not _stereo_extension(before, after):
        return None
    observed = rebuild(original, parts, input_key=target)
    if observed == target or _without_stereo(molecule(observed)) != _without_stereo(molecule(target)):
        return None
    if rebuild(completed, parts) != target:
        return None
    before_counts, after_counts = _stereo_count(before), _stereo_count(after)
    missing = "及".join(label for label, old, new in zip(("手性", "双键 E/Z"), before_counts, after_counts,
                                                        strict=True) if old < new)
    return {"code":"stereo_missing", "reason":f"输入已指定{missing}，当前母核未标明。请确认后补图并重新试算。",
            **({"suggested_core":completed} if can_suggest else {})}


def drawing_assignments(split, records, concrete, *, can_suggest):
    """Keep the drawing fixed. Input-only tetrahedra are checked per record."""
    keys = {row["id"]:row["key"] for row in records}
    for sub in split["groups"]:
        completed = sub.get("core")
        for key, parts in sub["assignments"].items():
            if completed and completed != concrete:
                try:
                    gap = _stereo_gap(concrete, completed, parts, keys[key], can_suggest=can_suggest)
                except (RuntimeError, ValueError):
                    gap = {"code":"calculation_failed", "reason":"补图构型核对发生异常，尚未核完本条归属。"}
                if gap:
                    split["pending"].append({"id":key, **gap})
                    continue
            yield key, parts


def multi_anchor_ports(core):
    """A multi-ended variable uses generated port numbers even for scaffold bonds."""
    ports = {}
    for name, entries in linked_r_layout(core).items():
        anchors = [p for p in entries if p["atom_index"] is not None]
        if len(anchors) > 1:
            for p in anchors:
                ports[name, p["atom_index"], p["bond_type"]] = p["port"]
    return ports


def _concrete_anchors(group, concrete, variables, vacancies):
    """Follow each actual scaffold atom through substitution, deletion and canonicalization.

    CX atom properties do not change the atom map or canonical SMILES. Use them
    transiently to recover source indices, never to break ties by atom order or
    by the first match to a potentially symmetric graph.
    """
    source = concrete_core(group, variables)
    for atom in source.GetAtoms():
        atom.SetIntProp("markushOrigin", atom.GetIdx())
    projected = remove_vacant(source, [absent_site(term) for term in vacancies], group.get("atom_choices"))
    Chem.SanitizeMol(projected)
    tagged = Chem.MolToCXSmiles(projected, Chem.SmilesWriteParams(), Chem.CXSmilesFields.CX_ATOM_PROPS)
    ordered = molecule(tagged)
    if (ordered is None or tagged.partition(" |")[0] != concrete.partition(" |")[0]
            or serialize_draft_mol(projected) != concrete
            or any(not a.HasProp("markushOrigin") for a in ordered.GetAtoms())):
        raise ReconstructionUncertain("具体化后的骨架、立体信息或连接位置无法核对。")
    indices = [int(a.GetProp("markushOrigin")) for a in ordered.GetAtoms()]
    if sorted(indices) != [a.GetIntProp("markushOrigin") for a in projected.GetAtoms()]:
        raise ReconstructionUncertain("具体化后未能逐一对应原骨架原子。")
    return {(name, indices[index], kind): port
            for (name, index, kind), port in multi_anchor_ports(ordered).items()}


def _split_aromatic_projection(group, records, core, concrete, variables, vacancies):
    """Keep the drawn port directions when X changes the aromatic traversal.

    X changes elements only. An allowed vacancy removes an ordinary leaf, never
    an anchor or a linked site. Track source indices even on symmetric rings.
    """
    from .standalone_sites import decompose_on_scaffold

    projected = concrete_core(group, variables)
    for atom in projected.GetAtoms():
        atom.SetIntProp("_origin", atom.GetIdx())
    projected = remove_vacant(projected, [absent_site(v) for v in vacancies], group.get("atom_choices"))
    Chem.SanitizeMol(projected)
    if serialize_draft_mol(projected) != concrete:
        raise ReconstructionUncertain("具体化后的环系与预期结构不一致。")
    indices = {a.GetIntProp("_origin"): a.GetIdx() for a in projected.GetAtoms()}
    layout = linked_r_layout(core)
    for entries in layout.values():
        for entry in entries:
            b = core.GetBondWithIdx(entry["bond_index"])
            start, end = indices.get(b.GetBeginAtomIdx()), indices.get(b.GetEndAtomIdx())
            bond = projected.GetBondBetweenAtoms(start, end) if start is not None and end is not None else None
            if (bond is None or bond.GetBondType() != b.GetBondType()
                    or bond.IsInRing() != b.IsInRing()):
                raise ReconstructionUncertain("环内变量的连接位置或键型发生变化，请核对 X 位取值。")
            entry["bond_index"] = bond.GetIdx()
            if entry["atom_index"] is not None:
                entry["atom_index"] = indices[entry["atom_index"]]

    def verify(parts, key):
        return rebuild(group["core"], [*variables, *vacancies, *parts], input_key=key,
                       x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))

    return decompose_on_scaffold(records, concrete, projected, layout, verify)


def split_concrete(group, records, concrete, variables, vacancies, *, search=None):
    """Return concrete cuts in the port namespace of the original drawing.

    Removing an X map or vacant position frees an integer. Canonicalization
    can also reorder bonds. Match R–R edges by their named endpoints and
    multi-ended scaffold bonds by their variable, source atom and bond type.
    """
    from .linked_topology import internal_connections

    # A purely atomic variation has no fragments to decompose. Only a full
    # stereo-aware identity is eligible, and accept() still rebuilds the X terms.
    if variables and not vacancies and not draft_attachment_atoms(molecule(group["core"])):
        from markush.chemistry import identity
        target = identity(molecule(concrete))
        return [(row["id"], list(variables)) for row in records if row["key"] == target or
                ("@" in row["key"] and rebuild(concrete, [], input_key=row["key"]) == row["key"])], []

    from markush.chem.links import has_aromatic_port
    mapping = {}
    split = None
    core = molecule(group["core"])
    if variables and has_aromatic_port(core) and not chain_length_sites(core):
        split = _split_aromatic_projection(group, records, core, concrete, variables, vacancies)
    elif concrete != group["core"]:
        original = internal_connections(core)
        actual = internal_connections(molecule(concrete))
        anchors = multi_anchor_ports(core)
        if anchors:
            original.update(anchors)
            actual.update(_concrete_anchors(group, concrete, variables, vacancies))
        if original.keys() != actual.keys():
            raise ReconstructionUncertain("具体化后相连 R 位或键型改变，无法对应原通式端口。")
        mapping = {port: original[edge] for edge, port in actual.items() if port != original[edge]}

    def restore(parts):
        return [*variables, *vacancies, *remap_ports(parts, mapping)]

    if split is None:
        split = decompose(records, concrete, collect_choices=True, search=search)
    can_suggest = concrete == group["core"] and not variables and not vacancies
    assignments = [(key, restore(parts)) for key, parts in drawing_assignments(
        split, records, concrete, can_suggest=can_suggest)]
    for item in split["pending"]:
        if item.get("fragments"):
            item["fragments"] = restore(item["fragments"])
        if item.get("candidate_groups"):
            item["candidate_groups"] = [restore(parts) for parts in item["candidate_groups"]]
    return assignments, split["pending"]


def stereo_conflict(core, mol, bare, sites):
    """Diagnose a disagreement only with an actual labelled cut and the same constitution."""
    if not any(_stereo_count(core)) or not sites:
        return False
    orders = mol.GetSubstructMatches(bare, useChirality=False, uniquify=False, maxMatches=128)
    choices = aligned_terms(core, mol, orders, sites)
    if not choices:
        return False
    original = serialize_draft_mol(core)
    expected = _without_stereo(mol)
    for parts in choices:
        try:
            built = rebuild(original, parts)
        except ChemicalExclusion:
            continue
        if built != serialize_draft_mol(mol) and _without_stereo(molecule(built)) == expected:
            return True
    return False


def aligned_terms(core, mol, orders, sites, *, search=None, key=None):
    """Enumerate cuts at explicit ports, including two labelled branches on the same atom.

    Mappings exchanging a fixed group with a variable stay manual even when the
    resulting term sets coincide. None indicates an unfinished search.
    """
    ports = [a.GetAtomMapNum() for a in core.GetAtoms() if not a.GetAtomicNum()]
    found = {}
    trials = 0
    for order in orders:
        mapped = set(order)
        slots = defaultdict(list)
        for (anchor, kind), port in zip(sites, ports, strict=True):
            slots[order[anchor], kind].append(port)
        edges = defaultdict(list)
        for index in order:
            for bond in mol.GetAtomWithIdx(index).GetBonds():
                if bond.GetOtherAtomIdx(index) not in mapped:
                    edges[index, bond.GetBondType()].append(bond.GetIdx())
        if any(len(bonds) > len(slots.get(label, ())) for label, bonds in edges.items()):
            continue
        possibilities = []
        for label, ids in slots.items():
            n = len(edges[label])
            choices = list(islice(permutations(ids, n), MAX_PLACEMENT_TRIALS+1))
            if search:
                choices = search.reduce(key, mol, mapped, label[0], ids, edges[label], choices)
            possibilities.append(choices)
        # Symmetry can generate many placements of a single assignment. Work
        # and distinct complete choices have separate bounds.
        if trials + prod(map(len, possibilities)) > MAX_PLACEMENT_TRIALS:
            return None
        for placement in product(*possibilities):
            trials += 1
            cuts = {bond:p for label, values in zip(slots, placement, strict=True)
                    for bond, p in zip(edges[label], values, strict=True)}
            parts = [f"[H][*:{p}]" for p in ports if p not in cuts.values()]
            if cuts:
                broken = Chem.FragmentOnBonds(mol, list(cuts), dummyLabels=[(v,v) for v in cuts.values()])
                for atom in list(broken.GetAtoms())[mol.GetNumAtoms():]:
                    atom.SetAtomMapNum(atom.GetIsotope())
                    atom.SetIsotope(0)
                for indices in Chem.GetMolFrags(broken):
                    if not mapped.intersection(indices):
                        parts.append(Chem.MolFragmentToSmiles(broken, atomsToUse=list(indices), isomericSmiles=True))
            found[combo_key(parts)] = sorted(parts)
            if len(found) > MAX_ROW_CHOICES:
                return None
    return list(found.values())


def _linked_assignments(row, initial):
    """Reconstitute each complete proposed assignment, keeping unrelated branches."""
    keep = [part for part in initial if term_key(part) != row["original"]]
    if len(initial) - len(keep) != 1:
        return
    for key in ("cuts", "optional_bond_cuts", "ring_hydrogen_cuts"):
        for cut in row.get(key, ()):
            yield [*keep, *(f"{site}={part}" for site, part in zip(row["sites"], cut, strict=True))]


def linked_terms(row, initial):
    """The advisor pairs these entries with the original cuts by index."""
    terms = list(islice(_linked_assignments(row, initial), MAX_ROW_CHOICES + 1))
    return terms if len(terms) <= MAX_ROW_CHOICES else []


def linked_drawing_choices(row, initial):
    """Two strategies may propose the same allocation. Count it only once."""
    choices = {}
    for parts in _linked_assignments(row, initial):
        choices.setdefault(combo_key(parts), parts)
        if len(choices) > MAX_ROW_CHOICES:
            return [], True
    return list(choices.values()), False


def _x_query(core, positions, domains):
    """A necessary subgraph, never a candidate drawing.

    Joining fragments can remove ports and add bonds, but cannot remove a
    scaffold heavy atom or its bond to another fixed or variable heavy atom.
    Ignore bond orders here: aromaticity can change on substitution or closure.
    """
    query = Chem.RWMol()
    indices = {}
    allowed = {atom.GetIdx():{ELEMENT_VALUES[v] for v in domains[i-1]}
               for i,atom in positions.items()}
    for atom in core.GetAtoms():
        if atom.GetAtomicNum() <= 1:
            continue
        numbers = allowed.get(atom.GetIdx(), {atom.GetAtomicNum()})
        smarts = "[" + ",".join(f"#{n}" for n in sorted(numbers)) + "]"
        indices[atom.GetIdx()] = query.AddAtom(Chem.AtomFromSmarts(smarts))
    for bond in core.GetBonds():
        u,v = bond.GetBeginAtomIdx(),bond.GetEndAtomIdx()
        if u in indices and v in indices:
            query.AddBond(indices[u],indices[v],Chem.BondType.UNSPECIFIED)
    return query.GetMol(), [indices[positions[i].GetIdx()] for i in range(1,len(domains)+1)]


def _x_options(target, query, columns, domains):
    """Union all orientations. Carbon and CH remain separate terms when both fit."""
    if target is None:
        raise ReconstructionUncertain("无法解析输入分子。")
    matches = target.GetSubstructMatches(query, uniquify=False, maxMatches=MAX_X_ALIGNMENTS+1)
    if len(matches)>MAX_X_ALIGNMENTS:
        raise CandidateSearchLimit("X 位的骨架对齐超过搜索上限，请单独核对。")
    options = set()
    for order in matches:
        choices = []
        for column, domain in zip(columns, domains, strict=True):
            atom = target.GetAtomWithIdx(order[column])
            # Same necessary condition as validate_ch_sites. D/T must remain
            # explicit terms and cannot stand for the ordinary H of CH.
            ordinary_ch = (atom.GetTotalNumHs(includeNeighbors=True) == 1 and
                           not any(a.GetAtomicNum() == 1 and a.GetIsotope() for a in atom.GetNeighbors()))
            choices.append([v for v in domain if ELEMENT_VALUES[v] == atom.GetAtomicNum()
                            and (v != "CH" or ordinary_ch)])
        for option in product(*choices):
            options.add(option)
            if len(options)>MAX_X_COMBINATIONS:
                raise CandidateSearchLimit("本条分子仍有过多 X 取值组合，超过试算上限，请缩小取值范围。")
    return tuple(sorted(options))


def _scaffold_parts(group):
    count = atom_variable_count(group)
    choices = group.get("atom_choices")
    core = molecule(group["core"])
    if not core:
        raise ValueError("当前通式无法解析。")
    positions = atom_variable_positions(core, count, atom_choices=choices) if count else {}
    domains = [(choices or {}).get(f"X{i}", ("CH","N")) for i in range(1, count+1)]
    return core, positions, domains


def scaffold_query(group):
    """Relaxed heavy-atom query for scheduling only, never proof of a match."""
    query, _ = _x_query(*_scaffold_parts(group))
    return query


def solve_rows(group, records, *, trace=None, search=None):
    """Keep ambiguous alignments separate from unique solutions, even across X choices."""
    core, positions, domains = _scaffold_parts(group)
    rows = {r["id"]:r for r in records if not r["problems"]}
    if not rows:
        return {}, {}
    if prod(map(len,domains)) <= MAX_X_COMBINATIONS:
        return _solve_options(group, rows, product(*domains), trace=trace, search=search)

    # Large nominal domains may have very few possibilities on a particular
    # molecule. Share decomposition only across identical surviving domains.
    query, columns = _x_query(core, positions, domains)
    batches = defaultdict(dict)
    auto, pending = {}, {}
    for key,row in rows.items():
        try:
            options = _x_options(molecule(row["key"]),query,columns,domains)
        except CandidateSearchLimit as exc:
            pending[key] = dict(code="search_limited", reason=str(exc), options=[])
        except (ValueError, RuntimeError) as error:
            if trace:
                trace.error(key, "_x_options", error)
            pending[key] = dict(code="calculation_failed", reason="X 位对齐未能核完，请重新试算或单独核对。", options=[])
        else:
            if options:
                batches[options][key] = row
            else:
                pending[key] = dict(code="template_mismatch", reason="输入与母核连接、X 位元素或 CH 氢数不符。", options=[])
    for options, subset in batches.items():
        matched, waiting = _solve_options(group, subset, options, trace=trace, search=search)
        auto.update(matched)
        pending.update(waiting)
    return ({k:auto[k] for k in rows if k in auto}, {k:pending[k] for k in rows if k in pending})


def _solve_options(group, rows, x_options, *, trace=None, search=None):
    count = atom_variable_count(group)
    choices = group.get("atom_choices")
    found = defaultdict(dict)
    diagnostics, uncertain, incomplete, alignments = {}, set(), set(), {}
    exclusions, failed = {}, set()
    sources = defaultdict(list)

    def accept(identifier, parts):
        if len(parts) > 100 or any(len(t) > 4000 for t in parts):
            incomplete.add(identifier)
            return
        try:
            target = rows[identifier]["key"]
            built = rebuild(group["core"], parts, x_sites=count, atom_choices=choices, input_key=target)
            if trace:
                trace.rows[identifier]["rebuild"]["matched" if built == target else "mismatched"] += 1
            if built != target:
                # Competing cuts at one atom can require different stereo
                # drawings. Explain the gap without choosing the R numbering.
                product_mol, input_mol = molecule(built), molecule(target)
                if (_without_stereo(product_mol) == _without_stereo(input_mol)
                        and sum(_stereo_count(product_mol)) < sum(_stereo_count(input_mol))):
                    diagnostics[identifier] = dict(code="stereo_missing",
                        reason="输入已指定立体构型。请核对变量方向，补画手性或双键 E/Z 后重新试算。")
                return
            signature = combo_key(parts)
        except ChemicalExclusion as error:
            if trace:
                trace.error(identifier, "_solve_options.accept", error)
            exclusions.setdefault(identifier, str(error))
            return
        except (ValueError, RuntimeError) as error:
            if trace:
                trace.error(identifier, "_solve_options.accept", error)
            failed.add(identifier)
            return
        values = found[identifier]
        if signature in values:
            return
        if len(values) >= MAX_ROW_CHOICES:
            if trace:
                trace.reason("candidates", identifier, "row_choice_limit")
            incomplete.add(identifier)
        else:
            values[signature] = parts

    try:
        variants = list(concrete_variants(group, x_options))
    except CandidateSearchLimit as exc:
        return {}, {key:dict(code="search_limited", reason=str(exc), options=[]) for key in rows}
    except (ValueError, RuntimeError) as error:
        if trace:
            for key in rows:
                trace.error(key, "concrete_variants", error)
        variants = []
        failed.update(rows)
    split = split_concrete if search is None else partial(split_concrete, search=search)
    for concrete, variables, vacancies in variants:
        try:
            assignments, pending_rows = split(group, list(rows.values()), concrete, variables, vacancies)
        except CandidateSearchLimit as error:
            if trace:
                for key in rows:
                    trace.error(key, "split_concrete", error)
            incomplete.update(rows)
            break
        except (ValueError, RuntimeError) as error:
            if trace:
                for key in rows:
                    trace.error(key, "split_concrete", error)
            # A failed concrete drawing may have supplied another valid alternative.
            failed.update(rows)
            break
        for key, terms in assignments:
            sources[key].append(None)
            accept(key, terms)
        for item in pending_rows:
            key = item["id"]
            code = item.get("code")
            if item.get("alignments"):
                alignments[key] = item["alignments"]
            if item.get("candidate_groups") or item.get("atoms"):
                uncertain.add(key)
                sources[key].append(item.get("fragments") or None)
                for terms in item.get("candidate_groups", ()):
                    accept(key, terms)
            if code == "calculation_failed":
                failed.add(key)
            if item.get("candidates_truncated") or code == "search_limited":
                if trace:
                    trace.reason("candidates", key, "concrete_search_incomplete")
                incomplete.add(key)
            if key not in diagnostics or code in ("stereo_missing", "stereo_conflict"):
                diagnostics[key] = item
    auto, pending = {}, {}
    for key in rows:
        if search and found[key] and key not in incomplete and key not in failed and not alignments.get(key):
            for recovered in search.recover(group, rows[key], found[key]):
                accept(key, recovered)
        options = list(found[key].values())
        if trace and key in incomplete:
            trace.rows[key]["partial_candidates"] = len(options)
        if key in failed:
            pending[key] = dict(code="calculation_failed", reason="候选核算发生异常，未能核完全部归属，请重新试算或单独核对。", options=[])
        elif key in incomplete:
            pending[key] = dict(code="search_limited", reason="搜索达到上限，未能核完全部归属，请单独核对。", options=[])
        elif options and search and (issue := search.check(group, rows[key], options)):
            code, reason = issue
            if trace:
                trace.reason("candidates", key, code)
            pending[key] = dict(code=code, reason=reason, options=[])
        elif len(options) == 1 and key not in uncertain:
            auto[key] = options[0]
        else:
            item = diagnostics.get(key, {})
            code = ("stereo_missing" if not options and item.get("code") == "stereo_missing" else
                    "ambiguous_assignment" if options or key in uncertain else
                    "chemical_exclusion" if key in exclusions or not variants else item.get("code", "template_mismatch"))
            reason = ("有多种可回拼的归属，请确认各位置的取值。" if len(options)>1 else
                      "同一取值有多个骨架对齐位置，仍需核对连接位置。" if options else
                      "当前 X 取值与母核的连接或芳香性不兼容。" if not variants else
                      item["reason"] if code == "stereo_missing" else
                      exclusions.get(key) or item.get("reason", "无法按当前画法完整回拼。"))
            pending[key] = dict(code=code, reason=reason, options=options, alignments=alignments.get(key, []))
            if code == "stereo_missing" and item.get("suggested_core"):
                pending[key]["suggested_core"] = item["suggested_core"]
            # A position rule can resolve a cut, never a competing scaffold or X assignment.
            if len(options) > 1 and len(sources[key]) == 1 and sources[key][0]:
                pending[key]["unsplit"] = sources[key][0]
    return auto, pending


def _gap_element(atom):
    if x1_atom(atom):
        return "CH" if atom.GetAtomicNum() == 6 else "N"
    if (atom.GetAtomicNum() in (8, 16) and atom.GetDegree() == 2 and not atom.GetTotalNumHs()
            and not (atom.GetIsotope() or atom.GetFormalCharge() or atom.GetNumRadicalElectrons())
            and all(b.GetIsAromatic() if atom.GetIsAromatic() else b.GetBondType() == Chem.BondType.SINGLE
                    for b in atom.GetBonds())):
        return atom.GetSymbol()


def _single_change(core, sites, number, missing, deadline):
    """Intersect whole labelled graphs, including competing R and X explanations."""
    fixed = [a for a in core.GetAtoms() if a.GetAtomicNum()]
    index = {a.GetIdx(): i for i, a in enumerate(fixed)}
    existing = {(index[a.GetNeighbors()[0].GetIdx()], str(a.GetBonds()[0].GetBondType()), 0)
                for a in sites.values()}
    if len(existing) != len(sites):
        return None
    # The broad query only discovers alternatives. It never validates a cut or its stereochemistry.
    query = variable_template(Chem.DeleteSubstructs(core, DUMMY_ATOM))
    candidates, by_position = None, {}
    for smiles in dict.fromkeys(missing):
        target = molecule(smiles)
        if target is None:
            return None
        kekule = Chem.Mol(target)
        Chem.Kekulize(kekule, clearAromaticFlags=True)
        choices = set()
        for pattern, matches in find_placements(target, kekule, query, deadline, allow_empty=True).items():
            extra = pattern - existing
            if len(extra) > 1:
                continue
            for order, _ in matches:
                changed = [i for i,j in enumerate(order)
                           if fixed[i].GetAtomicNum() != target.GetAtomWithIdx(j).GetAtomicNum()]
                if len(changed) + len(extra) != 1:
                    continue
                if changed:
                    pos, = changed
                    atom, other = fixed[pos], target.GetAtomWithIdx(order[pos])
                    before, after = _gap_element(atom), _gap_element(other)
                    if ({before, after} not in ({"CH", "N"}, {"O", "S"})
                            or atom.GetIsAromatic() != other.GetIsAromatic()
                            or atom.GetChiralTag() or other.GetChiralTag()
                            or any(not a.GetAtomicNum() for a in atom.GetNeighbors())):
                        return None
                else:
                    (pos, bond, ordinal), = extra
                    atom = fixed[pos]
                    before = after = None
                    if ordinal or bond != "SINGLE" or atom.GetChiralTag() or not atom.GetNumImplicitHs():
                        return None
                key = (pos, before, after)
                if key not in by_position:
                    marked = Chem.RWMol(core)
                    if changed:
                        marked.GetAtomWithIdx(atom.GetIdx()).SetAtomMapNum(1)
                    else:
                        port = Chem.Atom(0)
                        port.SetAtomMapNum(number)
                        marked.AddBond(atom.GetIdx(), marked.AddAtom(port), Chem.BondType.SINGLE)
                        Chem.SanitizeMol(marked)
                    by_position[key] = validated_formula_smiles(marked, x_sites=1 if changed else 0)
                choices.add((by_position[key], before, after))
        candidates = choices if candidates is None else candidates & choices
        if not candidates or monotonic() >= deadline:
            return None
    return next(iter(candidates)) if candidates and len(candidates) == 1 else None


def _verified_change(group, records, old, expected, deadline):
    """A single set of terms can still put X or the new H on either side of a symmetric ring."""
    solved, pending = solve_rows(group, records)
    if pending or solved.keys() != {r["id"] for r in records}:
        return False
    rules = {"groups": [dict(group, name="I", assignments=solved)]}
    for row in records:
        key = row["id"]
        if key in old:
            if combo_key(solved[key]) != combo_key([*old[key], expected]):
                return False
        elif term_key(expected) in combo_key(solved[key]):
            return False
        trace = input_assignment_trace(row, rules)
        if trace["status"] != "rebuilt" or monotonic() >= deadline:
            return False
        assignment, = trace["assignments"]
        if assignment["missing_sites"] or any(t.get("alignment") != "unique" for t in assignment["terms"]):
            return False
    return True


def suggest_missing_site(trial, records):
    """Read-only first drawing hint. The caller must require an unsaved batch with no parent."""
    if (not trial["pending"] or len(records) > MAX_GAP_ROWS or atom_variable_count(trial)
            or trial.get("atom_choices") or trial.get("expected_head")
            or any(trial.get(k) for k in ("families", "protected_ids", "excluded_ids", "undoable_ids"))
            or any(item["code"] != "template_mismatch" for item in trial["pending"])
            or any(row["problems"] or row.get("warnings") or not row["key"] for row in records)):
        return None
    missing = [item["id"] for item in trial["pending"]]
    targets = {row["id"]: row["key"] for row in records}
    old = trial["auto"]
    if (len(targets) != len(records) or len(targets) != len(old) + len(missing)
            or targets.keys() != old.keys() | set(missing)):
        return None
    try:
        core = molecule(trial["core"])
        if core is None or any(a.GetAtomMapNum() for a in core.GetAtoms() if a.GetAtomicNum()):
            return None
        sites = draft_attachment_atoms(core)
        if (not sites or len(sites) >= MAX_SITES or len(Chem.GetMolFrags(core)) != 1
                or linked_r_layout(core) or chain_length_sites(core)):
            return None
        # A displayed R number may differ from the internal map number.
        labels = core_site_labels(core)
        number = next(i for i in range(1, 2 * len(sites) + 2)
                      if i not in sites and f"R{i}" not in labels.values())
        start = monotonic()
        change = _single_change(core, sites, number, (targets[k] for k in missing), start + 1)
        if not change:
            return None
        proposed, before, after = change
        if normalize_markush_smiles(proposed) != proposed:
            return None
        group = dict(core=proposed)
        if before:
            if not old or core_site_labels(proposed) != labels:
                return None
            group.update(x_sites=1, atom_choices={"X1": sorted([before, after])})
            original = next(concrete_variants(group, [(before,)]), None)
            if not original or original[0] != serialize_draft_mol(core):
                return None
            expected, label = f"X1={before}", "X1"
            reason = f"同一母核位置有 {before} 和 {after} 两种取值。改为 X1 后可多回拼 {len(missing)} 条，请复核位置与成文范围。"
        else:
            label = f"R{number}"
            if core_site_labels(proposed) != {**labels, number: label}:
                return None
            expected = f"[H][*:{number}]"
            reason = f"未匹配结构在同一位置多出一条连接。补入 {label} 后可多回拼 {len(missing)} 条，请核对新增位置和保护范围。"
        if not _verified_change(group, records, old, expected, start + 3):
            return None
    except (ValueError, RuntimeError):
        return None
    if before:
        group["kind"] = "atom"
    return dict(group, label=label, recovered_ids=missing, after=len(records), reason=reason)


def drawing_positions(group, records, pending, families, *, permits=None):
    """A shortcut may only select exact options already verified for each numbered row."""
    from markush.linked_r_batch import linked_r_chain, position_choices

    originals = {k:v["unsplit"] for k,v in pending.items() if v.get("unsplit")}
    if len(originals) < 2 or len(linked_r_chain(molecule(group["core"]))) != 1:
        return []
    choices = {}
    for family in families:
        for option in family["options"]:
            for key, parts in option["assignments"].items():
                if key in originals:
                    signature = combo_key(parts)
                    if permits is None or permits(key, signature):
                        choices[key, signature] = option["key"]
    proposals = position_choices({**group, "assignments":originals}, records, verified_options=choices)
    return [p for p in proposals if p["matching"] >= 2]


def supplement_inner_links(group, auto, pending, inputs, history, *, review, trace=None):
    """Offer one internal direct bond without moving the preceding atoms.

    A shorter neighbour can expose an overlooked ambiguity, never select
    an answer. A stated preference or a prior lesson can request the same
    comparison even when the reference molecule is no longer available.
    """
    from markush.chemistry import direct_bond_type, split_linked_r_values
    from markush.linked_r_batch import chain_sites, linked_r_chain, skip_linker, verified_cut

    edges = linked_r_chain(molecule(group["core"]))
    if len(edges) < 2:
        if trace:
            for key in inputs:
                trace.reason("inner_links", key, "no_inner_link")
        return
    sites = chain_sites(edges)

    def context(values, ordinary, i, fragment, port):
        entry = next((a.GetNeighbors()[0] for a in fragment.GetAtoms()
                      if not a.GetAtomicNum() and a.GetAtomMapNum() == port and a.GetDegree() == 1), None)
        if entry is not None and entry.GetAtomicNum():
            return (tuple(sorted(ordinary)), tuple(values[s] for s in sites[:i]),
                    entry.IsInRing(), entry.GetIsAromatic(), entry.GetAtomicNum())

    hints = set()
    for key,item in pending.items():
        if not item.get("unsplit") or item.get("alignments") or key in history:
            continue
        for parts in item["options"]:
            values, ordinary = split_linked_r_values(parts)
            skips = [i for i,s in enumerate(sites) if direct_bond_type(molecule(values[s]))]
            if len(skips) == 1 and 0 < skips[0] < len(edges):
                i, = skips
                hint = context(values, ordinary, i, molecule(values[sites[i+1]]), edges[i].join)
                if hint:
                    hints.add(hint)

    if not hints and not review and not history:
        return

    def recuts(parts, explicit):
        values, ordinary = split_linked_r_values(parts)
        fragments = [molecule(values[s]) for s in sites]
        if any(not f.GetNumHeavyAtoms() for f in fragments):
            return
        for i in range(1,len(edges)):
            edge = edges[i]
            if edge.bond_type != "SINGLE" or edges[i-1].bond_type != "SINGLE":
                continue
            if not explicit and context(values, ordinary, i, fragments[i], edge.anchor) not in hints:
                continue
            with rdBase.BlockLogs():
                joined = Chem.molzip(fragments[i],fragments[i+1])
                if joined is None or Chem.SanitizeMol(joined,catchErrors=True):
                    raise ReconstructionUncertain("无法核对相邻片段合并后的键型。")
            pair = skip_linker(joined,edge)
            if pair:
                terms = {**values, sites[i]:pair[0], sites[i+1]:pair[1]}
                yield [*ordinary, *(f"{s}={terms[s]}" for s in sites)]

    for key,target in inputs.items():
        item = pending.get(key,{})
        if key not in auto and (not item.get("unsplit") or item.get("alignments")):
            continue
        choices = [auto[key]] if key in auto else item["options"]
        lesson = history.get(key,{}).get("chosen")
        try:
            options = {combo_key(p):p for p in choices}
            for parts in choices:
                for cut in recuts(parts, review or lesson):
                    if verified_cut(group,cut,target,rebuild):
                        options.setdefault(combo_key(cut),cut)
                    if len(options) > MAX_ROW_CHOICES:
                        raise CandidateSearchLimit("补充直连后超过候选上限，请单独核对。")
        except (RuntimeError,ValueError) as exc:
            if trace:
                trace.error(key, "supplement_inner_links", exc, stage="inner_links")
            code = "search_limited" if isinstance(exc,CandidateSearchLimit) else "calculation_failed"
            pending[key] = dict(code=code,reason="中间单键的候选未核完，请单独核对。",options=[])
        else:
            if lesson and tuple(lesson) not in options:
                pending[key] = dict(code="prior_unresolved",reason="原示教未能按本图重现，请核对原归属。",options=[])
            elif len(options)==len(choices):
                continue
            else:
                pending[key] = dict(item, inner_link=True, options=list(options.values()),
                                    reason="中间位取片段或单键直连均能回拼，请确认归属。")
        auto.pop(key,None)


def supplement_cuts(group, pending, inputs, history, *, review, trace=None):
    """Recheck optional links even if several ordinary heavy-atom cuts exist.

    Only a known single starting fragment can be recut. Never conflate
    competing scaffold orientations, X values or independently moving sites.
    """
    from markush.substituents.drawing.alternatives import one_recut_source, reviewed_cuts
    from markush.linked_r_batch import linked_r_chain

    edges = linked_r_chain(molecule(group["core"]))
    if len(edges) != 1:
        return
    for key, item in pending.items():
        if not item["options"] or item.get("alignments"):
            continue
        if not item.get("unsplit") and not (review and item.get("folded_ports") and
                one_recut_source(group, item["options"], edges[0], trace=trace, key=key)):
            continue
        choices = {combo_key(parts):parts for parts in item["options"]}
        lesson = history.get(key, {}).get("chosen")
        if not review and (not lesson or tuple(lesson) in choices):
            continue
        for parts in reviewed_cuts(group, item["options"][0], inputs[key], trace=trace, key=key):
            choices.setdefault(combo_key(parts), parts)
        if len(choices) > MAX_ROW_CHOICES:
            pending[key] = dict(code="search_limited", reason="补充切口后超过候选上限，请单独核对。", options=[])
        elif lesson and tuple(lesson) not in choices:
            pending[key] = dict(code="prior_unresolved", reason="原示教未能按本图重现，请核对原归属。", options=[])
        else:
            item["options"] = list(choices.values())


def _shape(term):
    """A class is a presentation aid, never permission to adopt an assignment."""
    if ATOM_VARIABLE.fullmatch(term):
        return ("X",term)
    linked = LINKED_R_VALUE.fullmatch(term)
    value = linked[2] if linked else term
    mol = molecule(value)
    site = linked[1] if linked else "R"
    if (not linked or any(a.GetIsotope() or a.GetFormalCharge() or a.GetChiralTag() for a in mol.GetAtoms())
            or any(b.GetStereo() for b in mol.GetBonds())):
        return (site,term_key(term))
    if not mol.GetNumHeavyAtoms():
        return (site,term_key(term))
    # Abstract terminal substituents and one-atom links. Keep the exact
    # longer inner fragments, bond types and numbered connection ports.
    ports = [a for a in mol.GetAtoms() if not a.GetAtomicNum()]
    if len(ports) == 2 and mol.GetNumHeavyAtoms() == 1:
        return (site, "link", tuple(sorted((p.GetAtomMapNum(), str(p.GetBonds()[0].GetBondType())) for p in ports)))
    if len(ports) != 1:
        return (site,term_key(term))
    port, = ports
    near = port.GetNeighbors()[0]
    return (site, "tail", port.GetAtomMapNum(), str(port.GetBonds()[0].GetBondType()),
            mol.GetNumHeavyAtoms(), mol.GetRingInfo().NumRings(), near.GetIsAromatic(),
            near.IsInRing(), near.GetDegree(), str(near.GetHybridization()) if near.IsInRing() else "")


def grouped_choices(pending):
    """Share a button only if every option has a unique counterpart in every member."""
    families = {}
    for identifier, item in pending.items():
        if not item["options"]:
            continue
        signatures = [tuple(sorted(_shape(t) for t in parts)) for parts in item["options"]]
        if len(set(signatures)) != len(signatures):
            signatures = [combo_key(parts) for parts in item["options"]]
        ordered = sorted(zip(signatures, item["options"], strict=True), key=lambda pair:pair[0])
        signature = tuple(k for k,_ in ordered)
        # At most one variable may differ within each proposed cut. Recompute
        # the intersection against every member, not only the first example.
        if existing := families.get(signature):
            for option, (_, parts) in zip(existing["options"], ordered, strict=True):
                common = option["common"] & set(combo_key(parts))
                if len(common) < len(parts)-1:
                    signature = ("exact", tuple(combo_key(p) for _,p in ordered))
                    break
        family = families.setdefault(signature, {"key":f"F{len(families)+1}", "reason":item["reason"], "ids":[],
            "options":[dict(key=f"O{i}", assignments={}, suggested_ids=[]) for i in range(1,len(ordered)+1)]})
        family["ids"].append(identifier)
        if item.get("alignments"):
            family.setdefault("alignments", {})[identifier] = item["alignments"]
        for option, (_, parts) in zip(family["options"], ordered, strict=True):
            option["assignments"][identifier] = parts
            keys = set(combo_key(parts))
            option["common"] = option.get("common", keys) & keys
    for family in families.values():
        for option in family["options"]:
            del option["common"]
    return list(families.values())

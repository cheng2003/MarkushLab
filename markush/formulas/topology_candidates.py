"""Hypotheses from the topology shared by whole ring systems and their linkers.

The reduced graphs only propose which columns may vary.  Their correspondences
are never used as assignments: the normal drawing solver must independently
place every molecule, round trip it and trace the sites onto the original.
"""
from collections import Counter, deque
from dataclasses import dataclass
from itertools import combinations, islice
from time import monotonic, thread_time

from rdkit import Chem, rdBase

from markush.infrastructure.ai_preview import checkpoint
from markush.substituents.review.assignment_trace import input_assignment_trace
from markush.chemistry import MAX_ROWS, chain_length_sites, molecule, ring_atom_systems, validated_formula_smiles
from markush.substituents.matching.candidates import solve_rows
from markush.chem.term_semantics import CandidateSearchLimit
from .conserved_rings import conserved_backbone
from .total_formula import MAX_SITES


class _TrialLimit(Exception):
    """Bound reached while generating one hypothesis."""


@dataclass
class _InFlight:
    """One preview verification, bounded by both compute time and elapsed time."""

    end: float
    start: float
    cpu: float
    progressed: bool = False
    credited: bool = False

    def check(self):
        now = monotonic()
        if now < self.end:
            return
        # No extra hypotheses and no credit for an unstarted verification.
        # Count the entire search on this thread, including failed alternatives.
        span = self.end - self.start
        if not self.progressed or now >= self.end + min(12.0, span) or thread_time() - self.cpu >= span:
            raise TimeoutError
        self.credited = True


def _tick(deadline):
    checkpoint()
    if isinstance(deadline, _InFlight):
        deadline.check()
    elif monotonic() >= deadline:
        raise TimeoutError


def _record(trace, reason):
    if trace is not None:
        trace[reason] = trace.get(reason, 0) + 1


@dataclass
class _Frame:
    mol: Chem.Mol
    graph: Chem.Mol
    atoms: list[int]
    paths: list[tuple[int, int, list[int], bool, list[int]]]
    branches: dict[int, list[tuple[str, int, set[int]]]]
    values: list[tuple[str | tuple[str, ...], tuple[str, ...]]]
    starts: dict[int, int]


def _backbone(mol, main_ring):
    # Peel trees until only cycles and the paths between them remain.  Include
    # exocyclic multiple bonds, e.g. a lactam carbonyl, in the fixed topology.
    if main_ring:
        systems = sorted(ring_atom_systems(mol), key=len, reverse=True)
        if (not systems or len(systems[0]) < 8 or (len(systems) > 1 and len(systems[0]) == len(systems[1]))):
            return set()
        keep = set(systems[0])
    else:
        adjacent = {a.GetIdx(): {n.GetIdx() for n in a.GetNeighbors()} for a in mol.GetAtoms()}
        leaves = deque(i for i, neighbours in adjacent.items() if len(neighbours) <= 1)
        while leaves:
            leaf = leaves.popleft()
            for n in adjacent.pop(leaf):
                adjacent[n].discard(leaf)
                if len(adjacent[n]) == 1:
                    leaves.append(n)
        keep = set(adjacent)
    keep.update({b.GetOtherAtomIdx(i) for i in keep for b in mol.GetAtomWithIdx(i).GetBonds()
                 if b.GetBondType() != Chem.BondType.SINGLE})
    return keep


def _branches(mol, keep, ignored):
    """Retain a constant pendant tree; make a varying one an explicit R."""
    result = {}
    for i in sorted(keep):
        attached = []
        for bond in mol.GetAtomWithIdx(i).GetBonds():
            start = bond.GetOtherAtomIdx(i)
            if start in keep or start in ignored:
                continue
            if bond.GetBondType() != Chem.BondType.SINGLE or bond.IsInRing():
                raise ValueError("not a single attachment")
            found = {start}
            stack = [start]
            while stack:
                for atom in mol.GetAtomWithIdx(stack.pop()).GetNeighbors():
                    j = atom.GetIdx()
                    if j not in keep and j not in found:
                        found.add(j)
                        stack.append(j)
            text = Chem.MolFragmentToSmiles(mol, sorted(found), rootedAtAtom=start, isomericSmiles=True)
            attached.append((text, start, found))
        result[i] = sorted(attached)
    return result


def _ordinary(atom):
    return (not atom.GetIsotope() and not atom.GetFormalCharge() and not atom.GetNumRadicalElectrons()
            and not atom.GetChiralTag())


def _element_class(atom):
    # Relax valence-compatible alternatives only for the pattern search.
    # The original atom and its bonds are retained in the proposed drawing.
    if _ordinary(atom):
        if atom.GetIsAromatic():
            if atom.GetAtomicNum() == 6 or (atom.GetAtomicNum() == 7 and atom.GetDegree() == 2
                                            and not atom.GetTotalNumHs()):
                return "aryl"
            if atom.GetAtomicNum() in (8, 16):
                return "aromatic OS"
        elif atom.GetAtomicNum() in (6, 7, 8, 16) and all(
                b.GetBondType() == Chem.BondType.SINGLE for b in atom.GetBonds()):
            return "saturated"
    return (atom.GetAtomicNum(), atom.GetIsotope(), atom.GetFormalCharge(), atom.GetIsAromatic(),
            atom.GetNumRadicalElectrons(), bool(atom.GetChiralTag()))


def _compressible(atom, mode):
    if not _ordinary(atom) or atom.GetDegree() != 2 or not all(
            b.GetBondType() == Chem.BondType.SINGLE for b in atom.GetBonds()):
        return False
    if mode == "length":
        return atom.GetAtomicNum() == 6 and atom.GetTotalNumHs() == 2
    return mode == "linker" and not atom.IsInRing() and atom.GetAtomicNum() in (6, 7, 8, 16)


def _oxo_linkers(mol, keep):
    """Keep terminal oxo atoms together with a divalent CO/SO/SO2 linker."""
    units = {}
    for index in keep:
        atom = mol.GetAtomWithIdx(index)
        if not _ordinary(atom) or atom.IsInRing() or atom.GetAtomicNum() not in (6, 16):
            continue
        oxo = []
        through = 0
        for bond in atom.GetBonds():
            end = bond.GetOtherAtom(atom)
            if end.GetIdx() in keep and bond.GetBondType() == Chem.BondType.SINGLE:
                through += 1
            elif (bond.GetBondType() == Chem.BondType.DOUBLE and end.GetAtomicNum() == 8
                  and end.GetDegree() == 1 and _ordinary(end)):
                oxo.append(end.GetIdx())
        if through == 2 and oxo and through + len(oxo) == atom.GetDegree():
            units[index] = oxo
    return units


def _frame_parts(mol, mode, main_ring, retained):
    keep = _backbone(mol, main_ring) if retained is None else set(retained[mol])
    if len(keep) < 5:
        return None
    units = _oxo_linkers(mol, keep) if mode == "linker" else {}
    ignored = {j for oxygens in units.values() for j in oxygens}
    keep -= ignored
    branches = _branches(mol, keep, ignored)
    inner = {i for i in keep if not branches[i] and (i in units or _compressible(mol.GetAtomWithIdx(i), mode))}
    return keep, units, branches, inner


def _frame(mol, mode, labels, parts, exposed=()):
    if not parts:
        return None
    keep, units, branches, compressible = parts
    # Exposure varies by hypothesis. The intact backbone and side chains
    # are specific to one molecule and mode and do not depend on exposure.
    inner = compressible.difference(exposed)
    if mode == "length":
        # A macrocycle with a single fixed anchor would collapse to a loop.
        # Retain the two flanking atoms, so both ends remain in the drawing.
        for ring in mol.GetRingInfo().AtomRings():
            anchors = set(ring) - inner
            if set(ring) <= keep and len(anchors) == 1:
                pos = ring.index(next(iter(anchors)))
                inner.difference_update((ring[pos - 1], ring[(pos + 1) % len(ring)]))
    # In this temporary incidence graph an extra vertex represents each path.
    # Parallel paths in a macrocycle remain distinct, even when one of them
    # is a direct bond (zero repeats).
    graph = Chem.RWMol()
    values, paths = [], []

    def vertex(label, value):
        code = labels.setdefault(label, len(labels) + 1)
        node = Chem.Atom(6)
        node.SetIsotope(code)
        node.SetNoImplicit(True)
        values.append(value)
        return graph.AddAtom(node)

    fixed = sorted(keep - inner)
    positions, starts = {}, {}
    for i in fixed:
        atom = mol.GetAtomWithIdx(i)
        positions[i] = vertex(("atom", atom.IsInRing(), _element_class(atom)),
                              (atom.GetSymbol(), tuple(p[0] for p in branches[i])))
    if len(fixed) < 2:
        return None
    for i in fixed:
        for bond in mol.GetAtomWithIdx(i).GetBonds():
            j = bond.GetOtherAtomIdx(i)
            if j not in keep:
                continue
            chain = []
            last = i
            while j in inner:
                chain.append(j)
                other = next(a.GetIdx() for a in mol.GetAtomWithIdx(j).GetNeighbors()
                             if a.GetIdx() in keep and a.GetIdx() != last)
                last, j = j, other
            if j == i:
                return None
            if j < i:
                continue
            oxo = [a for k in chain for a in units.get(k, ())]
            paths.append((i, j, chain, bond.IsInRing(), oxo))
            text = tuple(mol.GetAtomWithIdx(k).GetSymbol() + "(=O)" * len(units.get(k, ())) for k in chain)
            edge = vertex(("path", bond.IsInRing(), str(bond.GetBondType())), (text, ()))
            if mode == "linker":
                starts[edge] = positions[i]
            for end in (i, j):
                graph.AddBond(positions[end], edge, Chem.BondType.SINGLE)
    return _Frame(mol, graph.GetMol(), fixed, paths, branches, values, starts)


def _anchor_choices(mols, main_ring, deadline, limit, retained=None):
    # A methylene replacing a heteroatom can vanish inside an alkylene run.
    # Start with the most informative rows, including ties at different lengths.
    # Reserve a separate cap for combinations that do not match the reference.
    sizes = {}
    candidates = {}
    for mol in mols:
        _tick(deadline)
        keep = _backbone(mol, main_ring) if retained is None else retained[mol]
        candidates[mol] = [i for i in sorted(keep) if _compressible(mol.GetAtomWithIdx(i), "length")]
        sizes[mol] = len(keep) - len(candidates[mol])
    largest = max(sizes.values())
    if largest == min(sizes.values()):
        return mols, {}
    choices = {}
    for mol, size in sizes.items():
        if size == largest:
            continue
        if largest-size > (3 if limit > 128 else 2):
            raise _TrialLimit("anchor_limit")
        choices[mol] = islice(combinations(candidates[mol], largest-size), limit + 1)
    return sorted(mols, key=lambda mol: -sizes[mol]), choices


def _columns(mols, mode, main_ring, limit, deadline, expose=False, *, retained=None):
    anchors = {}
    if expose and mode == "length":
        mols, anchors = _anchor_choices(mols, main_ring, deadline, limit, retained)
    labels = {}
    ref = _frame(mols[0], mode, labels, _frame_parts(mols[0], mode, main_ring, retained))
    if not ref:
        return None
    symbols = [{s} for s, _ in ref.values]
    outside = [{v} for _, v in ref.values]

    def oriented(frame, order):
        # NC(=O) and C(=O)N differ when the two ends are not interchangeable.
        for i, j in enumerate(order):
            symbol, tails = frame.values[j]
            if i in ref.starts and order[ref.starts[i]] != frame.starts[j]:
                symbol = symbol[::-1]
            yield symbol, tails

    def rank(frame, order):
        # Prefer concentrating differences at as few positions as possible.
        # This chooses the hypothesis only. The exact solver cannot see order.
        new = distinct = 0
        for i, (symbol, tails) in enumerate(oriented(frame, order)):
            if symbol not in symbols[i]:
                new += len(symbols[i]) == 1
                distinct += 1
            if tails not in outside[i]:
                new += len(outside[i]) == 1
                distinct += 1
        return new, distinct, order

    for mol in mols[1:]:
        # Anchor placements are separate graph queries. Keep both per-query
        # and cumulative bounds: two missing columns may have O(n²) placements.
        remaining = limit * (8 if mol in anchors else 1)
        best = None
        _tick(deadline)
        parts = _frame_parts(mol, mode, main_ring, retained)
        for trial, anchor in enumerate(anchors.get(mol, ((),))):
            _tick(deadline)
            if trial >= limit:
                raise _TrialLimit("anchor_limit")
            frame = _frame(mol, mode, labels, parts, anchor)
            if (not frame or frame.graph.GetNumAtoms() != ref.graph.GetNumAtoms()
                    or frame.graph.GetNumBonds() != ref.graph.GetNumBonds()):
                continue
            allowance = min(limit, remaining)
            matches = frame.graph.GetSubstructMatches(ref.graph, uniquify=False, maxMatches=allowance + 1)
            remaining -= len(matches)
            if len(matches) > allowance:
                raise _TrialLimit("match_limit")
            for order in matches:
                score = rank(frame, order)
                if best is None or score < best[0]:
                    best = score, frame, order
        if best is None:
            return None
        _, frame, order = best
        for i, (symbol, tails) in enumerate(oriented(frame, order)):
            symbols[i].add(symbol)
            outside[i].add(tails)
    return ref, symbols, outside


def _preserve_centres(source, edited, remove, replaced):
    # RDKit tetrahedral tags describe bond order. Reconnecting a path appends
    # a bond, so keep the old parity even on fully substituted stereocentres.
    for index in {i for i, _ in replaced}:
        atom = edited.GetAtomWithIdx(index)
        if not atom.GetChiralTag():
            continue
        if atom.GetChiralTag() not in (Chem.ChiralType.CHI_TETRAHEDRAL_CCW, Chem.ChiralType.CHI_TETRAHEDRAL_CW):
            raise ValueError("unsupported stereocentre")
        before = [replaced.get((index, n.GetIdx()), n.GetIdx()) for n in source.GetAtomWithIdx(index).GetNeighbors()]
        order = [before.index(n.GetIdx()) for n in atom.GetNeighbors() if n.GetIdx() not in remove]
        if sum(x > y for i, x in enumerate(order) for y in order[i + 1:]) % 2:
            atom.InvertChirality()


def _draw(ref, symbols, outside, mode):
    rw = Chem.RWMol(ref.mol)
    remove, site_names = set(), set()
    choices, replaced = {}, {}
    ring = False
    chain_count = 0
    varying = [domain for domain in symbols[len(ref.atoms):] if len(domain) > 1]
    if mode != "atoms" and not varying:
        return None
    if mode == "linker":
        units = {unit for domain in varying for path in domain for unit in path}
        if units == {"C"} or (not any("=" in unit for unit in units)
                              and all(len(path) == 1 for domain in varying for path in domain)):
            return None  # fixed-length X and pure alkylene variation were already tried
    # Ranges are names, so two identical ranges would collide. Use explicit
    # L1, L2... for the entire drawing if any range is sparse or duplicated.
    ranges = [(min(map(len, domain)), max(map(len, domain))) for domain in varying]
    explicit = (mode == "linker" or len(set(ranges)) != len(ranges) or
                any(high > 20 or len(domain) != high - low + 1
                    for (low, high), domain in zip(ranges, varying, strict=True)))

    def site(name=None):
        number = len(site_names) + 1
        if number > MAX_SITES:
            raise _TrialLimit("site_limit")
        dummy = Chem.Atom(0)
        dummy.SetAtomMapNum(number)
        if name:
            if name in site_names:
                raise ValueError("duplicate variable name")
            dummy.SetProp("atomLabel", name)
        site_names.add(name or f"R{number}")
        return dummy

    for col, index in enumerate(ref.atoms):
        atom = rw.GetAtomWithIdx(index)
        domain = symbols[col]
        if len(domain) > 1:
            number = len(choices) + 1
            if number > MAX_SITES:
                raise _TrialLimit("site_limit")
            atom.SetAtomMapNum(number)
            if atom.GetIsAromatic() and domain == {"C", "N"} and not any(outside[col]):
                domain = {"CH", "N"}
            choices[f"X{number}"] = sorted(domain)
            ring |= atom.IsInRing()
        options = outside[col]
        if len(options) == 1:
            continue
        shared = Counter(next(iter(options)))
        for values in options:
            shared &= Counter(values)
        if max(map(len, options)) - sum(shared.values()) > 1:
            return None  # no arbitrary ordering of two different cuts on one atom
        for text, start, branch in ref.branches[index]:
            if shared[text]:
                shared[text] -= 1
                continue
            rw.ReplaceAtom(start, site())
            remove.update(branch - {start})
            break
        else:
            # The reference has H at this position. Do not silently change a
            # stereocentre or treat an unavailable site as ordinary hydrogen.
            if atom.GetChiralTag() or not atom.GetTotalNumHs():
                return None
            if atom.GetNumExplicitHs():
                atom.SetNumExplicitHs(atom.GetNumExplicitHs() - 1)
            rw.AddBond(index, rw.AddAtom(site()), Chem.BondType.SINGLE)

    for col, (left, right, path, cyclic, oxo) in enumerate(ref.paths, len(ref.atoms)):
        observed = symbols[col]
        if len(observed) < 2:
            continue
        chain_count += 1
        name = f"L{chain_count}"
        if not explicit:
            low, high = ranges[chain_count - 1]
            name = f"C{low}-C{high}"
        ring |= cyclic
        remove.update(oxo)
        dummy = site(name)
        if path:
            rw.ReplaceAtom(path[0], dummy)
            if len(path) > 1:
                remove.update(path[1:])
                rw.AddBond(path[0], right, Chem.BondType.SINGLE)
                replaced[right, path[-1]] = path[0]
        else:
            rw.RemoveBond(left, right)
            index = rw.AddAtom(dummy)
            replaced[left, right] = replaced[right, left] = index
            for end in (left, right):
                rw.AddBond(index, end, Chem.BondType.SINGLE)

    if chain_count:
        kind = "ring" if ring else "linker"
        kind += "_mixed" if choices else "_length"
        if explicit:
            kind = "linker"
    elif choices:
        kind = "ring_atom" if ring else "linker_atom"
    elif site_names:
        kind = "ring_substituent"
    else:
        return None

    _preserve_centres(ref.mol, rw, remove, replaced)
    for index in sorted(remove, reverse=True):
        rw.RemoveAtom(index)
    core = rw.GetMol()
    if core.GetNumHeavyAtoms() < 5 or Chem.SanitizeMol(core, catchErrors=True):
        return None
    group = {"name": "拓扑归纳", "core": validated_formula_smiles(core, len(choices)), "assignments": {}}
    if choices:
        group.update(x_sites=len(choices), atom_choices=choices)
    return kind, group


def _validate(group, records, deadline, stats, reference_id):
    # Do not select one of multiple valid drawings. Disambiguating the indexed
    # fragments from symmetry in *their atom projections* is a separate check.
    for offset in range(0, len(records), 32):
        _tick(deadline)
        batch = records[offset:offset + 32]
        solved, pending = solve_rows(group, batch)
        if pending or solved.keys() != {r["id"] for r in batch}:
            for info in pending.values():
                if info["code"] in ("search_limited", "calculation_failed", "ambiguous_assignment", "stereo_conflict"):
                    _record(stats, info["code"])
            return None
        group["assignments"].update(solved)
        if isinstance(deadline, _InFlight):
            deadline.progressed = True
    # An alternative solver orientation must not leave an unsupported atom
    # in a proposed domain. Only observed values may appear on a new drawing.
    for index, (low, high, _) in chain_length_sites(molecule(group["core"])).items():
        terms = {term.split("=", 1)[1] for parts in group["assignments"].values()
                 for term in parts if term.startswith(f"R{index}=")}
        if {molecule(part).GetNumHeavyAtoms() for part in terms} != set(range(low, high + 1)):
            return None
    for slot, values in (group.get("atom_choices") or {}).items():
        actual = {term.split("=", 1)[1] for parts in group["assignments"].values()
                  for term in parts if term.startswith(slot + "=")}
        if actual != set(values):
            return None

    review, unassessed = [], []
    for row in records:
        _tick(deadline)
        trace = input_assignment_trace(row, {"groups": [group]})
        if trace["status"] != "rebuilt":
            return None
        assignment, = trace["assignments"]
        if assignment["missing_sites"]:
            return None
        states = {term["alignment"] for term in assignment["terms"]}
        if "limit" in states:
            _record(stats, "match_limit")
        if "ambiguous" in states:
            review.append(row["id"])
        if states - {"unique", "ambiguous", "equivalent", "not_applicable"}:
            unassessed.append(row["id"])
    status = "review" if review else "incomplete" if unassessed else "consistent"
    message = {"review": "存在多种原子归属，请核对相应编号的变量位置。",
               "incomplete": "部分原子尚未完成定位，请按编号核对。",
               "consistent": "整批按同一骨架逐条回拼，每条均获得唯一的整组取值，并核对了变量位置。"}
    return {"status": status, "reference_id": reference_id, "review_ids": review,
            "unassessed_ids": unassessed, "message": message[status]}


def _search(records, deadline, deep, trace, include_conserved, finish_by):
    if (not 2 <= len(records) <= MAX_ROWS or any(row["problems"] or not row["key"] for row in records)
            or len({r["id"] for r in records}) != len(records)):
        return
    window = (monotonic(), thread_time()) if include_conserved and finish_by is not None else None
    unique = sorted({row["key"] for row in records})
    if len(unique) < 2:
        return
    by_key = {}
    for key in unique:
        _tick(deadline)
        mol = molecule(key)
        if mol is None or not mol.GetRingInfo().NumRings() or len(Chem.GetMolFrags(mol)) != 1:
            return
        if mol.GetNumAtoms() > (512 if deep else 256):
            _record(trace, "atom_limit")
            return
        by_key[key] = mol
    # The reference is deterministic under row permutation. A larger drawing
    # is preferred so an optional branch can be turned into an R in place.
    ordered = sorted(records, key=lambda row: (-by_key[row["key"]].GetNumHeavyAtoms(), row["key"], row["id"]))
    references = {}
    for row in ordered:
        references.setdefault(by_key[row["key"]], row["id"])
    mols = list(references)
    seen = set()
    limit = 512 if deep else 128
    retained = conserved_backbone(mols, lambda: _tick(deadline)) if include_conserved else None
    # A change in peripheral ring count can consume the entire length-search
    # budget trying to align incompatible graphs. Test the shared frame first.
    plans = [(False, retained)] if retained else []
    plans.append((False, None))
    if deep:
        plans.append((True, None))
    for main_ring, frame in plans:
        for mode in ("atoms", "length", "linker"):
            _tick(deadline)
            try:
                cols = _columns(mols, mode, main_ring, limit, deadline,
                                expose=frame is not None or deep or len(mols) <= 64, retained=frame)
                with rdBase.BlockLogs():
                    proposal = cols and _draw(*cols, mode)
                if not proposal:
                    continue
                kind, group = proposal
                signature = (group["core"], tuple((k, tuple(v)) for k, v in (group.get("atom_choices") or {}).items()))
                if signature in seen:
                    continue
                seen.add(signature)
                _tick(deadline)
                # Only the current whole-batch check may finish in the reserved
                # window. No new hypotheses start after the search deadline.
                check_end = _InFlight(finish_by, *window) if window else deadline
                alignment = _validate(group, ordered, check_end, trace, references[cols[0].mol])
            except _TrialLimit as exc:
                _record(trace, str(exc))
                continue
            except CandidateSearchLimit:
                _record(trace, "search_limited")
                continue
            except (ValueError, RuntimeError):
                _record(trace, "calculation_failed")
                continue
            if alignment:
                _tick(check_end)
                if isinstance(check_end, _InFlight) and check_end.credited:
                    _record(trace, "scheduling_credit")
                yield kind, group, alignment
    _tick(deadline)


def discover_topologies(records, *, deadline, deep=False, trace=None, include_conserved=False, finish_by=None):
    """Yield (kind, group, alignment) proposals; the caller still audits the full draft.

    No external calls, no persistence. 'deadline' is an absolute monotonic time.
    Optional trace counts only actual limits/failures, with no input structures.
    The workspace preview can try conserved masks without changing the
    independent deep-search and hierarchy trials used on existing drafts.
    """
    try:
        yield from _search(records, deadline, deep, trace, include_conserved, finish_by)
    except TimeoutError:
        _record(trace, "timeout")

"""Bounded explanations for failed custom drawings. Never change eligible cuts."""

from collections import Counter
from time import monotonic

from rdkit import Chem

from markush.chem.rebuild import ChainDomainError
from markush.chem.term_semantics import CandidateSearchLimit, ChemicalExclusion
from markush.chemistry import (
    atom_variable_count,
    chain_length_sites,
    identity,
    linked_r_layout,
    molecule,
    validate_chain_terms,
)
from markush.infrastructure.ai_preview import checkpoint
from markush.substituents.matching import standalone_sites as solver
from .stereo_paths import stereo_paths

BATCH_SECONDS = 5.0
ROW_SECONDS = 0.6
MAX_CUTS = 32


def _fixed_queries(core, spec, x_count):
    fixed = [
        atom.GetIdx()
        for atom in core.GetAtoms()
        if atom.GetAtomicNum() and not 1 <= atom.GetAtomMapNum() <= x_count
    ]
    if spec:
        # Reuse the multi-port solver's exact fixed bonds. Omit chirality
        # here, so an opposite stereocentre is never labelled as absent.
        return [
            (component["mol"], [fixed[j] for j in component["atom_map"]]) for component in spec["components"]
        ]
    # Require only elements and fixed connectivity. Do not diagnose a missing
    # atom on account of stereo, bond-order resonance or a wildcard's valence.
    rw = Chem.RWMol(core)
    for atom in reversed(list(core.GetAtoms())):
        if atom.GetIdx() not in fixed:
            rw.RemoveAtom(atom.GetIdx())
    for i, origin in enumerate(fixed):
        rw.ReplaceAtom(i, Chem.AtomFromSmarts(f"[#{core.GetAtomWithIdx(origin).GetAtomicNum()}]"))
    for i in range(rw.GetNumBonds()):
        rw.ReplaceBond(i, Chem.BondFromSmarts("~"))
    maps = []
    pieces = Chem.GetMolFrags(rw, asMols=True, sanitizeFrags=False, fragsMolAtomMapping=maps)
    return [(part, [fixed[j] for j in indexes]) for part, indexes in zip(pieces, maps, strict=True)]


def _missing_piece(queries, source):
    for part, indices in queries:
        if not source.HasSubstructMatch(part):
            return dict(kind="fixed_part", sites=[], core_atoms=indices)
    return None


def _review_cuts(spec, source, deadline):
    orders, limited = solver._find_placements(source, spec, deadline)
    if limited:
        raise CandidateSearchLimit("位置过多")
    budget = [solver.MAX_PORT_STATES]
    candidates = {}
    for placement in orders:
        # Locate complete cuts BEFORE the usual identity filter. They are
        # witnesses to check, not solutions and never enter the saving protocol.
        found = solver._solve_placement(source, "", lambda *_: "", placement, spec, deadline, budget)
        for parts, owners in found:
            signature = tuple(sorted(parts))
            if signature not in candidates:
                if len(candidates) >= MAX_CUTS:
                    raise CandidateSearchLimit("切口过多")
                candidates[signature] = []
            candidates[signature].append(owners)
    return candidates


def _chain_failures(core, terms, lengths):
    invalid = set()
    for term in terms:
        name = term.partition("=")[0]
        if name in lengths:
            try:
                validate_chain_terms(core, [term])
            except ChainDomainError:
                invalid.add(name)
    return invalid


def _review_one(group, core, queries, spec, lengths, row, deadline):
    source = molecule(row.get("raw") or row["key"])
    if not source or identity(source) != row["key"]:
        return None
    missing = _missing_piece(queries, source)
    if missing:
        return missing
    if not spec or ("@" not in row["key"] and not lengths):
        return None
    cuts = _review_cuts(spec, source, deadline)
    if not cuts:
        return None
    common = set(lengths)
    for terms in cuts:
        invalid = _chain_failures(core, terms, lengths)
        common.intersection_update(invalid)
        if invalid or "@" not in row["key"]:
            continue
        try:
            verified = stereo_paths(group["core"], terms, source, row["key"], deadline)
        except ChemicalExclusion:
            continue
        if verified:
            # These are exact alternatives for this decomposition, not a
            # claim that no other decomposition or assignment could exist.
            return verified
    if common:
        names = sorted(common)
        atoms = [
            a.GetIdx() for a in core.GetAtoms() if not a.GetAtomicNum() and f"R{a.GetAtomMapNum()}" in common
        ]
        placements = {
            frozenset().union(*(owners[s][0] for s in names)) for hits in cuts.values() for owners in hits
        }
        return dict(
            kind="chain_domain",
            sites=names,
            core_atoms=atoms,
            source_atoms=sorted(next(iter(placements))) if len(placements) == 1 else [],
        )
    return None


def _annotate(issue, detail):
    kind = detail["kind"]
    if kind == "stereo_mapping":
        issue.update(code="ownership_pending", reason="存在多种手性对应，均可还原原分子，需核对原子归属。")
    elif kind == "mapping_limit":
        issue.update(code="search_limited", reason="位置对应未核完，请保留原图并单独核对。")
    elif kind == "fixed_part":
        issue["reason"] = "原分子中找不到高亮部分要求的固定原子及连接关系。"
    elif kind == "chain_domain":
        issue["reason"] = "连接片段不符合当前碳链的长度、组成或连接要求。"
    issue["diagnosis"] = detail


def review_misses(payload, active, undecided):
    group = payload["formula"]
    if payload.get("pins") or group.get("positions"):
        return
    counts = Counter(r["id"] for r in active)
    skip = set().union(
        *(payload.get(k) or () for k in ("history", "protected", "fragment_locks", "matching_assignments"))
    )
    rows = [
        r
        for r in active
        if counts[r["id"]] == 1
        and r["id"] not in skip
        and (issue := undecided.get(r["id"]))
        and issue.get("code") == "template_mismatch"
        and not issue.get("options")
    ]
    if not rows:
        return
    core = molecule(group["core"])
    if not core or core.GetNumAtoms() > 256:
        return
    try:
        x_count = atom_variable_count(group)
        layout = linked_r_layout(core) if not x_count else None
        spec = solver._prepare_core(core, layout) if layout else None
        queries = _fixed_queries(core, spec, x_count)
        lengths = {f"R{n}" for n in chain_length_sites(core)}
    except (ValueError, RuntimeError):
        return
    end = monotonic() + BATCH_SECONDS
    for row in rows:
        checkpoint()
        deadline = min(end, monotonic() + ROW_SECONDS)
        if monotonic() >= end:
            _annotate(undecided[row["id"]], dict(kind="mapping_limit", sites=[], core_atoms=[]))
            continue
        try:
            result = _review_one(group, core, queries, spec, lengths, row, deadline)
            if monotonic() >= deadline:
                raise TimeoutError
        except (CandidateSearchLimit, solver._SearchLimited, TimeoutError):
            result = dict(kind="mapping_limit", sites=[], core_atoms=[])
        except (ValueError, RuntimeError, KeyError, IndexError, OverflowError):
            # An optional explanation is not evidence for a change of assignment.
            continue
        if result:
            _annotate(undecided[row["id"]], result)

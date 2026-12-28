"""Deterministic chain splitting and local reconstruction checks."""
from collections import defaultdict
from contextlib import contextmanager
from functools import lru_cache
from rdkit import Chem, rdBase
from markush.errors import InvalidInput
from markush.infrastructure.ai_preview import checkpoint
from markush.chem.term_semantics import CandidateSearchLimit, ChemicalExclusion, ReconstructionUncertain
from markush.chemistry import atom_variable_count, molecule, rebuild, serialize_draft_mol, split_linked_r_values
from .linked_topology import linked_r_chain, hydrogen_cut_pairs, isotope_hydrogen, split_fragments
from .linked_positions import ring_hydrogen_cuts


def chain_sites(edges):
    return list(dict.fromkeys(site for edge in edges for site in (edge.near_site, edge.far_site)))


class NonIndependentFragment(InvalidInput):
    """The requested port cannot be isolated as a single-ended fragment."""


def single_anchor_fragment(parts, edge, linked):
    """Rejoin a linked assignment or extract its unsplit precursor, preserving unrelated terms."""
    if linked:
        pair = [next((p for p in parts if p.startswith(site + "=")), None)
                for site in chain_sites(linked)]
        if not all(pair):
            raise ValueError("没有完整的相连取值。")
        combined = molecule(pair[0].split("=", 1)[1])
        for part in pair[1:]:
            combined = Chem.CombineMols(combined, molecule(part.split("=", 1)[1]))
        with rdBase.BlockLogs():
            joined = Chem.molzip(combined)
            if Chem.SanitizeMol(joined, catchErrors=True):
                raise ValueError("原切口不能无损合并。")
            fragment = molecule(Chem.MolToSmiles(Chem.RemoveHs(joined)))
        ordinary = [s for s in parts if s not in pair]
    else:
        matches = []
        for part in parts:
            if "=" in part and part.startswith("X"):
                continue
            mol = molecule(part)
            if mol is None:
                continue
            ports = [a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()]
            if ports == [edge.anchor]:
                matches.append((part, mol))
        if len(matches) != 1:
            raise NonIndependentFragment("请选择单个独立片段。联合成环或多端片段不能按单端拆分。")
        term, fragment = matches[0]
        ordinary = [s for s in parts if s != term]
    if not fragment or len(Chem.GetMolFrags(fragment)) != 1 or [
            a.GetAtomMapNum() for a in fragment.GetAtoms() if not a.GetAtomicNum()] != [edge.anchor]:
        raise ValueError("片段的连接端不完整。")
    return fragment, ordinary


def skip_linker(fragment, edge):
    if edge.bond_type != "SINGLE":
        return None
    anchor = next((atom for atom in fragment.GetAtoms()
                   if not atom.GetAtomicNum() and atom.GetAtomMapNum() == edge.anchor), None)
    if (anchor is None or anchor.GetDegree() != 1 or anchor.GetNeighbors()[0].GetAtomicNum() <= 1
            or anchor.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE):
        return None
    tail = Chem.Mol(fragment)
    tail.GetAtomWithIdx(anchor.GetIdx()).SetAtomMapNum(edge.join)
    return f"[*:{edge.anchor}]-[*:{edge.join}]", Chem.MolToSmiles(tail)


def chain_candidates(original, edges, *, terminal_hydrogen=False, optional_bond=False):
    """Enumerate successive cuts rooted at the incoming port, keeping each ring intact."""
    budget = 256
    stack = [((), original, False)]
    candidates = []
    while stack:
        prefix, tail, used_optional = stack.pop()
        if len(prefix) == len(edges):
            if used_optional == optional_bond:
                candidates.append((*prefix, tail))
            continue
        fragment = molecule(tail)
        remaining = len(edges) - len(prefix)
        minimum = 1 if optional_bond else remaining + int(not terminal_hydrogen)
        if fragment is None:
            continue
        # At most one explicit hydrogen can occupy the terminal position.
        heavy = fragment.GetNumHeavyAtoms()
        if heavy < minimum and (heavy + 1 < minimum or not any(isotope_hydrogen(a) for a in fragment.GetAtoms())):
            continue
        edge = edges[len(prefix)]
        options = split_fragments(fragment, edge, allow_hydrogen=terminal_hydrogen and remaining == 1)
        next_cuts = [(near, far, used_optional) for near in sorted(options) for far in sorted(options[near])]
        if optional_bond and (skipped := skip_linker(fragment, edge)):
            next_cuts.append((*skipped, True))
        budget -= len(next_cuts)
        if budget < 0:
            return (), "可能的切口过多，请先核对该类结构的切分位置。"
        stack.extend(((*prefix, near), far, optional) for near, far, optional in next_cuts)
    return sorted(set(candidates)), ""


@lru_cache(maxsize=256)
def terminal_hydrogen_paths(original, edges):
    """Find partial cuts that leave an intact ring at the last connection."""
    if not original or len(edges) < 2 or edges[-1].bond_type != "SINGLE":
        return ()
    partial, _ = chain_candidates(original, edges[:-1])
    paths = []
    for *prefix, terminal in partial:
        fragment = molecule(terminal)
        atoms = tuple(atom.GetIdx() + 1 for atom in fragment.GetAtoms()
                      if atom.IsInRing() and atom.GetAtomicNum() > 1 and atom.GetTotalNumHs())
        if atoms:
            paths.append((tuple(prefix), terminal, atoms))
            if len(paths) > 12:
                return ()
    return tuple(paths)


def pending_terminal_hydrogen_paths(pending, edges):
    remaining = len(pending["sites"]) - 1
    if remaining < 2 or pending["cuts"]:
        return ()
    return terminal_hydrogen_paths(pending["original"], edges[-remaining:])


def number_terminal_atoms(smiles):
    fragment = molecule(smiles)
    for atom in fragment.GetAtoms():
        if atom.GetAtomicNum() > 1:
            atom.SetAtomMapNum(atom.GetIdx() + 1)
    return Chem.MolToSmiles(fragment)


def execute_terminal_hydrogen_rule(paths, edge, rule):
    if not isinstance(rule, dict) or set(rule) != {"path", "atom"}:
        return None
    selection, number = rule["path"], rule["atom"]
    if type(selection) is not int or type(number) is not int or not 1 <= selection <= len(paths):
        return None
    prefix, terminal, atoms = paths[selection - 1]
    if number not in atoms:
        return None
    pairs = set(hydrogen_cut_pairs(molecule(terminal), edge, [number - 1]))
    if len(pairs) != 1:
        return None
    (pair,) = pairs
    return (*prefix, *pair)


def matches_before_chain_extension(current, previous, edges):
    old_mol = molecule(previous)
    if old_mol is None:
        return False
    old_edges = linked_r_chain(old_mol)
    if len(old_edges) >= len(edges):
        return False
    removed = {int(edge.far_site[1:]) for edge in edges[len(old_edges):]}
    trimmed = Chem.RWMol(molecule(current))
    indexes = [atom.GetIdx() for atom in trimmed.GetAtoms()
               if not atom.GetAtomicNum() and atom.GetAtomMapNum() in removed]
    for index in reversed(indexes):
        trimmed.RemoveAtom(index)
    return serialize_draft_mol(trimmed) == serialize_draft_mol(old_mol)


@lru_cache(maxsize=2048)
def chain_value(smiles):
    part = molecule(smiles)
    if part is not None and (part.GetNumHeavyAtoms() or any(isotope_hydrogen(a) for a in part.GetAtoms())):
        return Chem.MolToSmiles(part)
    return None


def chain_pattern(parts, sites):
    values, _ = split_linked_r_values(parts)
    return tuple(chain_value(values[site]) for site in sites)


def reference_matcher(references):
    """Intersect reference rows at every retained position, without enumerating gap subsets."""
    index = defaultdict(int)
    for number, pattern in enumerate(references):
        if all(pattern):
            for position, value in enumerate(pattern):
                index[position, value] |= 1 << number

    def supported(pattern):
        matches = None
        for position, value in enumerate(pattern):
            if value is None:  # A verified direct connection or terminal H.
                continue
            rows = index.get((position, value), 0)
            matches = rows if matches is None else matches & rows
            if not matches:
                return False
        return bool(matches)

    return supported


@contextmanager
def cut_review(identifier, flag):
    """One unresolved candidate revokes uniqueness for this row, not its neighbours."""
    context = {}
    try:
        yield context
    except CandidateSearchLimit as error:
        flag(identifier, str(error), code="search_limited", **context)
    except (ReconstructionUncertain, RuntimeError):
        flag(identifier, "切分候选核算发生异常，尚未核完本条归属。", code="calculation_failed", **context)


def verified_cut(group, parts, target, join):
    checkpoint()
    if len(parts) > 100 or any(len(part) > 4000 for part in parts):
        raise CandidateSearchLimit("候选片段超过长度或数量上限，请核对变量边界。")
    try:
        return join(group["core"], parts, x_sites=atom_variable_count(group),
                    atom_choices=group.get("atom_choices"), input_key=target) == target
    except ChemicalExclusion:
        return False
    except (RuntimeError, ValueError) as error:
        raise ReconstructionUncertain("切分候选未能核算。") from error


def chain_split_plan(group, records, edges, *, review_cut=None, terminal_rule=None, independent=False,
                     join=rebuild):
    """Apply only uniquely verified cuts, or one explicitly selected cut for a review group."""
    sites = chain_sites(edges)
    valid = {item["id"]: item["key"] for item in records if not item["problems"]}
    assignments, pending = {}, defaultdict(list)
    options_by_tail = lru_cache(maxsize=256)(chain_candidates)
    preserved = 0
    references, optional_rows = set(), []

    def verifies(parts, identifier):
        return identifier in valid and verified_cut(group, parts, valid[identifier], join)

    def flag(identifier, reason, *, original=None, locations=(), cuts=(), ring=(), direct=(), code=None):
        pending[original, locations, tuple(cuts), tuple(ring), tuple(direct), reason, code].append(identifier)

    for identifier, parts in group["assignments"].items():
        checkpoint()
        with cut_review(identifier, flag) as context:
            try:
                values, ordinary = split_linked_r_values(parts)
            except ValueError as exc:
                flag(identifier, str(exc))
                continue
            if identifier not in valid:
                flag(identifier, "该编号的输入仍待确认。")
            elif values and set(values) == set(sites):
                if verifies(parts, identifier):
                    preserved += 1
                    references.add(chain_pattern(parts, sites))
                else:
                    flag(identifier, "当前取值未能拼回原分子，请核对已有片段。")
            else:
                if values and set(values) == set(sites[:len(values)]):
                    offset = len(values) - 1
                    tail = values[sites[offset]]
                    prefix = [*ordinary, *(f"{site}={values[site]}" for site in sites[:offset])]
                elif not values:
                    offset = 0
                    attached = [part for part in ordinary if (mol := molecule(part)) is not None
                                and any(not a.GetAtomicNum() and a.GetAtomMapNum() == edges[0].anchor for a in mol.GetAtoms())]
                    tail = attached[0] if len(attached) == 1 else None
                    prefix = [part for part in ordinary if part != tail]
                else:
                    tail = None
                fragment = molecule(tail)
                if fragment is None:
                    flag(identifier, "找不到完整且唯一的起始片段，请核对已有取值。")
                    continue
                tail = Chem.MolToSmiles(fragment)
                tail_sites = tuple(sites[offset:])
                tail_edges = edges[offset:]
                context.update(original=tail, locations=tail_sites)

                def verified_cuts(cuts):
                    verified = {}
                    for cut in cuts:
                        candidate = [*prefix, *(f"{site}={value}" for site, value in zip(tail_sites, cut, strict=True))]
                        if verifies(candidate, identifier):
                            verified[cut] = candidate
                    return verified

                if terminal_rule is not None:
                    paths = terminal_hydrogen_paths(tail, tail_edges)
                    cut = execute_terminal_hydrogen_rule(paths, tail_edges[-1], terminal_rule)
                    verified = verified_cuts((cut,)) if cut else {}
                    if cut in verified:
                        assignments[identifier] = verified[cut]
                    else:
                        flag(identifier, "建议的环上 H 位点无法用于该原片段或回拼失败。", original=tail, locations=tail_sites)
                    continue

                candidates, reason = options_by_tail(tail, tail_edges)
                verified = verified_cuts(candidates)
                fallback_h = False
                if not verified and not reason:
                    fallback, reason = options_by_tail(tail, tail_edges, terminal_hydrogen=True)
                    verified = verified_cuts(fallback)
                    fallback_h = True
                chosen = review_cut
                if chosen is None and len(verified) == 1 and not fallback_h:
                    chosen, = verified
                    references.add(chain_pattern(verified[chosen], sites))
                if chosen in verified:
                    assignments[identifier] = verified[chosen]
                    continue
                ring_hydrogen = {}
                if not verified and not reason and len(tail_sites) == 2:
                    # Keep the established prefix. Ring H positions always require explicit selection.
                    ring_hydrogen = verified_cuts(sorted(ring_hydrogen_cuts(fragment, edges[offset])))
                if review_cut in ring_hydrogen:
                    assignments[identifier] = ring_hydrogen[review_cut]
                    continue
                direct_bonds = {}
                if not reason and (not verified or fallback_h or review_cut is not None):
                    candidates, optional_reason = options_by_tail(
                        tail, tail_edges, terminal_hydrogen=True, optional_bond=True)
                    direct_bonds = verified_cuts(candidates)
                    if review_cut in direct_bonds:
                        assignments[identifier] = direct_bonds[review_cut]
                        continue
                    reason = optional_reason
                if reason:
                    # chain_candidates emits a reason only on exhaustion of its state budget.
                    raise CandidateSearchLimit(reason)
                if (review_cut is None and not reason and not ring_hydrogen
                        and (direct_bonds or (fallback_h and verified))):
                    optional_rows.append((identifier, tail, tail_sites, verified, direct_bonds))
                    continue
                reason = reason or ("有多种可回拼的切法，请确认变量归属。" if verified else
                                    "保留前面的取值后，可核对末位取 H 的环上位置。" if ring_hydrogen else
                                    "候选可用单键代替相连变量，请确认对应位置。" if direct_bonds else
                                    "没有找到能按通式键型切开并完整回拼的切法。")
                flag(identifier, reason, original=tail, locations=tail_sites,
                     cuts=verified, ring=ring_hydrogen, direct=direct_bonds)

    # Only complete, independently verified rows can supply evidence. Do not
    # combine different molecules' fragments or learn from another fallback.
    # In a candidate catalog a peer may be excluded or withdrawn at any time.
    # Show all viable cuts, including terminal H versus direct on a two-site tail.
    supported = reference_matcher(()) if independent else reference_matcher(references)
    for identifier, tail, tail_sites, hydrogen, direct in optional_rows:
        matches = {cut: parts for cut, parts in direct.items() if supported(chain_pattern(parts, sites))}
        h_matches = [parts for parts in hydrogen.values() if supported(chain_pattern(parts, sites))]
        if len(matches) + len(h_matches) == 1:
            assignments[identifier] = h_matches[0] if h_matches else next(iter(matches.values()))
        elif not matches and len(hydrogen) == 1 and (not direct or (not independent and len(tail_sites) == 2)):
            # With just the final edge left, keep the existing atom at its
            # site. For a longer tail an internal single bond can instead
            # retain the terminal group, and a unique H cut proves neither.
            assignments[identifier] = next(iter(hydrogen.values()))
        else:
            reason = ("同批结构支持多种省略位置，请核对单键或末位 H 的归属。" if matches or h_matches else
                      "单键直连与末位取 H 都能回拼，请确认变量归属。" if hydrogen and direct else
                      "有多种可回拼的切法，请确认变量归属。" if hydrogen else
                      "候选可用单键代替相连变量，请确认对应位置。")
            flag(identifier, reason, original=tail, locations=tail_sites, cuts=hydrogen, direct=matches or direct)

    return {"assignments": assignments, "preserved": preserved, "total": len(group["assignments"]),
            "pending_groups": [
                {"original": original, "sites": locations, "cuts": cuts, "reason": reason, "ids": ids,
                 **({"code":code} if code else {}),
                 **({"ring_hydrogen_cuts": ring_cuts} if ring_cuts else {}),
                 **({"optional_bond_cuts": direct_cuts} if direct_cuts else {})}
                for (original, locations, cuts, ring_cuts, direct_cuts, reason, code), ids in pending.items()
            ]}

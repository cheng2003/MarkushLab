"""Factor only proved single-anchor terminal assignments before multiplying cut choices."""
from collections import defaultdict
from math import factorial, prod

from rdkit import Chem

from markush.chemistry import LINKED_R_VALUE, is_atom_variable, molecule, split_linked_r_values
from .site_equivalence import _projected, _sibling_sets, branch_rank, free_permutations
from markush.revisions.mutations import combo_key


def _branch(mol, matched, anchor, index):
    """Rank one side of a real cut. Reject rings and other paths to the scaffold."""
    bond = mol.GetBondWithIdx(index)
    if (bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE
            or bond.GetBondDir() != Chem.BondDir.NONE or bond.GetStereo() != Chem.BondStereo.STEREONONE):
        return None
    outside = bond.GetOtherAtomIdx(anchor)
    broken = Chem.FragmentOnBonds(mol, [index], dummyLabels=[(0, 0)])
    fragment = next(indices for indices in Chem.GetMolFrags(broken) if outside in indices)
    if matched.intersection(fragment):
        return None
    ends = [i for i in fragment if not broken.GetAtomWithIdx(i).GetAtomicNum()]
    if len(ends) != 1:
        return None
    broken.GetAtomWithIdx(ends[0]).SetAtomMapNum(1)
    return branch_rank(molecule(Chem.MolFragmentToSmiles(broken, list(fragment), isomericSmiles=True)))


def _preferred(parts, ports):
    ranks = {}
    for term in parts:
        if is_atom_variable(term) or LINKED_R_VALUE.fullmatch(term):
            continue
        mol = molecule(term)
        if not mol:
            return None
        ends = [a for a in mol.GetAtoms() if not a.GetAtomicNum()]
        if len(ends) == 1 and (site := ends[0].GetAtomMapNum()) in ports:
            ranks[site] = branch_rank(mol)
    return tuple(ranks[k] for k in ports) if ranks.keys() == set(ports) else None


class PortSearch:
    """Job-local proof inputs. Raw decomposition and explicit manual menus opt out."""

    def __init__(self, sets, protected, preferred, trace, keep_pair):
        self.sets = sets
        self.protected = protected
        self.preferred = preferred or {}
        self.trace = trace
        self.keep_pair = keep_pair
        self.reduced = defaultdict(set)

    def reduce(self, key, mol, matched, anchor, ports, bonds, choices):
        # Use the original source atom, not just the achiral drawing. This
        # path does not try to reconstruct parity for a labelled stereocentre.
        root = mol.GetAtomWithIdx(anchor)
        if (key in self.protected or len(choices) < 2 or mol.GetStereoGroups()
                or root.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
                or any(b.GetBondDir() != Chem.BondDir.NONE or b.GetStereo() != Chem.BondStereo.STEREONONE
                       for b in root.GetBonds())):
            return choices
        siblings = self.sets.get(frozenset(ports))
        if not siblings or not bonds:
            return choices
        try:
            ranks = [_branch(mol, matched, anchor, index) for index in bonds]
            if None in ranks:
                return choices
            default = (False, 0, "[H][*:1]")
            target = tuple(sorted([*ranks, *([default] * (len(ports) - len(bonds)))]))
            if key in self.preferred:
                target = _preferred(self.preferred[key] or (), siblings)
                if target is None:
                    return choices
            for order in choices:
                assigned = dict(zip(order, ranks, strict=True))
                if tuple(assigned.get(k, default) for k in siblings) == target:
                    self.reduced[key].update(siblings)
                    if self.trace:
                        self.trace.rows[key]["factored_sites"] = sorted(self.reduced[key])
                    return [order]
        except (ValueError, RuntimeError, OverflowError) as error:
            if self.trace:
                self.trace.error(key, "PortSearch.reduce", error, stage="candidates")
            # Full enumeration under the original limits is always the fallback.
        return choices

    def recover(self, group, row, candidates):
        """Recompute a saved direct link or terminal H before testing an exact match.

        Never copy saved terms into the result. Only recut a current, verified
        candidate with the same ordinary branches. An explicit swap needs both
        orientations of this same cut, not another full Cartesian search.
        """
        from markush.substituents.drawing.alternatives import reviewed_cuts
        from .site_equivalence import exchange_targets

        key = row["id"]
        prior = self.preferred.get(key)
        if not prior or key in self.protected or not split_linked_r_values(prior)[0]:
            return
        targets = {combo_key(prior)}
        if self.keep_pair:
            other = exchange_targets(group, prior, include_closures=True).get(tuple(self.keep_pair))
            if other:
                targets.add(other)
        from markush.linked_r_batch import chain_sites, linked_r_chain, verified_cut
        from markush.chemistry import rebuild
        from .candidates import inner_recuts

        missing = targets.difference(candidates)
        if not missing:
            return
        edges = linked_r_chain(molecule(group["core"]))
        for target in sorted(missing):
            ordinary = combo_key(split_linked_r_values(target)[1])
            sources = [parts for parts in candidates.values()
                       if combo_key(split_linked_r_values(parts)[1]) == ordinary]
            for source in sources:
                # Each prefix can produce a distinct legitimate direct inner
                # link. The two-site terminal recipe cannot reproduce it.
                try:
                    options = (inner_recuts(source, edges, chain_sites(edges)) if len(edges) > 1
                               else reviewed_cuts(group, source, row["key"], trace=self.trace,
                                                  key=key, stage="candidates"))
                    match = next((v for v in options if combo_key(v) == target), None)
                    if match and verified_cut(group, match, row["key"], rebuild):
                        yield match
                        break
                except (ValueError, RuntimeError) as error:
                    if self.trace:
                        self.trace.error(key, "recover", error, stage="candidates")
                    # A failed proof must not substitute another current cut.
                    break

    def check(self, group, row, options):
        """A locally ordered branch still needs complete, row-specific projection."""
        key = row["id"]
        if key not in self.reduced:
            return None
        try:
            if key in self.preferred and combo_key(self.preferred[key] or ()) not in map(combo_key, options):
                return "prior_unresolved", "原归属未能按本图重现，请核对之前的选择。"
            if not all(_projected(row, group, option) for option in options):
                return "ownership_pending", "有连接位置未能对应到原分子，请单独核对。"
        except (ValueError, RuntimeError, OverflowError) as error:
            if self.trace:
                self.trace.error(key, "_projected", error, stage="candidates")
            return "calculation_failed", "连接位置核算发生异常，请重新试算或单独核对。"
        return None


def port_search(group, *, protected=(), preferred=None, trace=None, keep_pair=()):
    # Small problems keep the original complete enumeration so the diagnostics
    # can show every before/after choice. Multi-ended searches keep 8 full rows.
    sets = _sibling_sets(group)
    if sets and group.get("combinations"):
        # Only factor a complete symmetric group. A swap depending on another
        # position must stay in the bounded, explicit enumeration.
        maps = free_permutations(group)
        sets = [ports for ports in sets
                if len({tuple(m[p] for p in ports) for m in maps}) == factorial(len(ports))]
    if not sets:
        return None
    blocked = set(protected)
    saved = dict(preferred or {})
    if isinstance(protected, dict):
        for key, item in protected.items():
            # Exclusion is a decision about application, not a requested
            # ordering of equivalent arms. Preserve it in resolve_choices.
            if item and item.get("excluded") and not item.get("chosen") and key not in saved:
                blocked.discard(key)
            if item and item.get("chosen") and not item.get("excluded"):
                saved[key] = item["chosen"]
                blocked.discard(key)
    blocked.update(group.get("partial_evidence") or ())
    if prod(factorial(len(s)) for s in sets) <= 8:
        if not any(parts and any(LINKED_R_VALUE.fullmatch(t) for t in parts) for parts in saved.values()):
            return None
        sets = []
    eligible = {frozenset(s): s for s in sets if not set(keep_pair).intersection(s)}
    return PortSearch(eligible, blocked, saved, trace, keep_pair)

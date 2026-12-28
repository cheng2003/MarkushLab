"""Bottom-up family proposals. No parent inherits the chemistry proof of a child."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil
from time import monotonic

from rdkit import Chem, DataStructs
from rdkit.Chem import rdFingerprintGenerator

from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import MAX_ROWS, molecule
from markush.revisions.mutations import combo_key
from markush.revisions.validation import consistent_reference
from .topology_candidates import _backbone, _branches, _validate, discover_topologies
from .total_formula import checked_total_candidate


@dataclass
class _Node:
    index: int
    leaves: tuple[int, ...]
    group: dict
    key: tuple
    core_fp: object
    sample_fp: object
    ring_sizes: tuple
    cuts: tuple
    verified: bool = False


def _cuts(core):
    """Indices into families differing at a single pendant attachment.

    An index is only a neighbourhood hint. It is never used to populate
    assignments or to infer that two atoms are interchangeable.
    """
    if core.GetNumAtoms() > 256 or not core.GetRingInfo().NumRings() or len(Chem.GetMolFrags(core)) != 1:
        return ()
    keep = _backbone(core, False)
    signatures = set()
    for branches in _branches(core, keep, set()).values():
        for _, start, outside in branches:
            if any(not core.GetAtomWithIdx(i).GetAtomicNum() for i in outside):
                continue
            cut = Chem.RWMol(core)
            cut.ReplaceAtom(start, Chem.Atom(0))
            for i in sorted(outside - {start}, reverse=True):
                cut.RemoveAtom(i)
            signatures.add(Chem.MolToSmiles(cut))
            if len(signatures) == 12:
                return tuple(sorted(signatures))
    return tuple(sorted(signatures))


def _edges(nodes, deep, deadline):
    """Rebuild neighbourhoods from the *current* drawings after each level.

    The second fingerprint uses an observed molecule near the median size.
    Core condensation can otherwise make a long linker look like one atom.
    Only retain a bounded list of prospective partners per node.
    """
    cores = [n.core_fp for n in nodes]
    samples = [n.sample_fp for n in nodes]
    ranked = {}
    for node in nodes:
        checkpoint()
        if monotonic() >= deadline:
            raise TimeoutError
        a = DataStructs.BulkTanimotoSimilarity(node.core_fp, cores)
        b = DataStructs.BulkTanimotoSimilarity(node.sample_fp, samples)
        options = []
        for other, core, sample in zip(nodes, a, b, strict=True):
            if other is node:
                continue
            same_shape = node.ring_sizes == other.ring_sizes
            if not same_shape and max(core, sample) < .20:
                continue
            score = .5*core + .35*sample + .15*same_shape
            options.append((-score, other.key, other))
        ranked[node.index] = sorted(options)[:16 if deep else 8]
    return ranked


def _blocks(nodes, ranked):
    """Prefer balanced levels. Try larger unions too, even after a pair fails.

    Missing cross-combinations can make a pair expand its scope while the
    entire family is a closed set. Never permanently mark such edges invalid.
    """
    # A Cartesian product of substituents gives a row family and a column
    # family. Pairing whichever molecules look closest can repeatedly form
    # incomplete rectangles with forbidden combinations. Try those whole
    # rows/columns first and rebuild the cut index on the accepted parents.
    cuts = defaultdict(list)
    for node in nodes:
        for key in node.cuts:
            cuts[key].append(node)
    for family in sorted(cuts.values(), key=len, reverse=True):
        if 2 <= len(family) < len(nodes):
            yield family
    width = max(2, min(10, ceil(len(nodes) ** .5)))
    seeds = sorted((n for n in nodes if ranked[n.index]), key=lambda n: (ranked[n.index][0][0], n.key))
    taken = set()
    for seed in seeds:
        if seed.index in taken:
            continue
        peers = [p for _, _, p in ranked[seed.index] if p.index not in taken][:width-1]
        if peers:
            block = [seed, *peers]
            yield block
            taken.update(n.index for n in block)
    families = defaultdict(list)
    for node in nodes:
        families[node.ring_sizes].append(node)
    for family in families.values():
        if len(family) > 2:
            yield family
    if len(nodes) > 2 and len(families) > 1:
        yield nodes
    # A failed larger block may still contain subfamilies. Interleave by
    # neighbour rank so that one difficult series cannot use all trials.
    for rank in range(max((len(ranked[n.index]) for n in seeds), default=0)):
        for seed in seeds:
            if len(ranked[seed.index]) > rank:
                yield [seed, ranked[seed.index][rank][2]]


def _same_drawing(group, members, deadline, stats):
    """Re-fit the core without access to any previously stored assignments."""
    candidate = {**group, "name": "合并系列", "assignments": {}}
    alignment = _validate(candidate, members, deadline, stats, members[0]["id"])
    if consistent_reference(alignment):
        return candidate, alignment
    return None


def _hypotheses(block, members, deadline, deep, stats):
    drawings = set()
    for kind, group, alignment in discover_topologies(members, deadline=deadline, deep=deep, trace=stats):
        drawings.add((group["core"], str(group.get("atom_choices"))))
        yield kind, group, alignment
    # A prior parent can itself describe the new family. This also handles
    # acyclic molecular series with an already drawn common formula.
    common = len({n.group["core"] for n in block}) == 1
    for node in block:
        group = node.group
        if node.ring_sizes and len(block) >= 3 and not common:
            continue
        if not any(group["assignments"].values()):
            continue
        key = group["core"], str(group.get("atom_choices"))
        if key in drawings or len(drawings) >= 3:
            continue
        drawings.add(key)
        fitted = _same_drawing(group, members, deadline, stats)
        if fitted:
            yield "variable" if group.get("x_sites") or group.get("x1") else "literal", *fitted


class _Search:
    def __init__(self, records, count, deadline, deep, limits, trace):
        self.records = records
        self.rows = {r["id"]: r for r in records}
        self.deadline, self.deep, self.limits = deadline, deep, limits
        self.count = count
        self.generator = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=1024, includeChirality=True)
        self.shapes = {}
        self.tried = set()
        self.rejections = Counter()
        self.untouched = {}
        self.cap = min(256, max(96, 3*count)) if deep else min(128, max(24, 2*count))
        self.stats = trace.setdefault("topology", {})

    def tick(self):
        checkpoint()
        if monotonic() >= self.deadline:
            raise TimeoutError

    def node(self, index, leaves, group, verified=False):
        keys = []
        for identifier in group["assignments"]:
            self.tick()
            key = self.rows[identifier]["key"]
            if key not in self.shapes:
                mol = molecule(key)
                if mol is None:
                    raise ValueError("invalid input molecule")
                rings = tuple(sorted(map(len, mol.GetRingInfo().AtomRings())))
                self.shapes[key] = mol.GetNumHeavyAtoms(), rings, self.generator.GetFingerprint(mol)
            keys.append((self.shapes[key][0], key, identifier))
        keys.sort()
        _, rings, sample = self.shapes[keys[len(keys)//2][1]]
        mol = molecule(group["core"])
        if mol is None:
            raise ValueError("invalid source group")
        core = self.generator.GetFingerprint(mol)
        return _Node(index, leaves, group, keys[0], core, sample, rings, _cuts(mol), verified)

    def members(self, block):
        ids = [key for n in block for key in n.group["assignments"]]
        return [self.rows[i] for i in sorted(ids, key=lambda i: (self.rows[i]["key"], i))]

    def join(self, block):
        from .design import assess, ring_size, shape

        members = self.members(block)
        rings = [self.shapes[r["key"]][1] for r in members]
        shared = Counter(rings[0])
        for sizes in rings[1:]:
            shared &= Counter(sizes)
        minimum = min((max(sizes, default=0) for sizes in rings))
        seen = set()
        candidates = []
        for kind, group, alignment in _hypotheses(block, members, self.deadline, self.deep, self.stats):
            self.tick()
            if not consistent_reference(alignment):
                self.rejections["position"] += 1
                continue
            key = group["core"], str(group.get("atom_choices"))
            if key in seen:
                continue
            seen.add(key)
            candidate = checked_total_candidate(members, group, alignment)
            if not candidate:
                self.rejections["rebuild"] += 1
                continue
            core = molecule(candidate["group"]["core"])
            if core.GetRingInfo().NumRings() < shared.total() or ring_size(core) < minimum:
                self.rejections["ring_loss"] += 1
                continue
            # Folding a constant substituent changes the drawing. Re-prove
            # the final locations rather than reusing the old projection.
            if candidate["group"]["core"] != group["core"]:
                fitted = _same_drawing(candidate["group"], members, self.deadline, self.stats)
                if not fitted or not _same_terms(candidate["group"], fitted[0]):
                    self.rejections["position"] += 1
                    continue
                candidate["alignment"] = fitted[1]
            candidates.append((shape(candidate), kind, candidate))
        for _, kind, candidate in sorted(candidates, key=lambda item: item[0], reverse=True):
            self.tick()
            checked = assess(members, [candidate["group"]], candidate["alignment"], kind, self.limits)
            if checked and checked["summary"]["clean"]:
                return checked
            self.rejections["scope"] += 1
        if not seen:
            self.rejections["no_fit"] += 1
        return None

    def retained(self, node):
        # A successful union of two series says nothing about an untouched
        # third one. Re-prove its locations (or explicitly leave it pending).
        if node.verified:
            return True
        if node.index not in self.untouched:
            self.tick()
            group = node.group
            if not any(group["assignments"].values()) and len(group["assignments"]) == 1:
                valid = True  # a fixed structure will be checked by assess()
            elif len(Chem.GetMolFrags(molecule(group["core"]))) > 1:
                valid = False  # requires a separate reference check across the components
            else:
                try:
                    fitted = _same_drawing(group, self.members([node]), self.deadline, self.stats)
                    valid = bool(fitted and _same_terms(group, fitted[0]))
                except (ValueError, RuntimeError):
                    valid = False
            self.untouched[node.index] = valid
        return self.untouched[node.index]

    def snapshot(self, nodes, level, last):
        from .design import assess

        if len(nodes) == 1:
            option = last
        else:
            pending = [key for n in nodes if not self.retained(n) for key in n.group["assignments"]]
            alignment = dict(status="incomplete" if pending else "consistent", review_ids=[], unassessed_ids=pending,
                             message=("保留的原分组尚需单独核对变量位置。" if pending else
                                      "合并系列及保留的原分组已分别核对，全部编号均保留。"))
            groups = [dict(n.group, name=f"系列 {i}") for i, n in enumerate(nodes, 1)]
            self.tick()
            option = assess(self.records, groups, alignment, "merged", self.limits)
        if not option:
            return None
        summary = option["summary"]
        summary.update(merge_level=level, source_groups=self.count)
        if len(nodes) > 1 and (level > 1 or all(n.verified for n in nodes)):
            summary["title"] = f"第 {level} 层合并，保留 {len(nodes)} 组"
        return option


def _same_terms(old, new):
    return old["assignments"].keys() == new["assignments"].keys() and all(
        combo_key(parts) == combo_key(new["assignments"][key]) for key, parts in old["assignments"].items())


def plan_hierarchy(records, groups, deadline, deep, limits, trace):
    """Return independently audited, selectable levels, coarsest clean one first."""
    if (not 2 <= len(groups) <= len(records) <= MAX_ROWS
            or len({r["id"] for r in records}) != len(records)
            or any(not r["key"] or r["problems"] for r in records)
            or any(not g["assignments"] or g.get("sub_definitions") or g.get("partial_evidence")
                   or g.get("combinations") is not None for g in groups)
            or Counter(key for g in groups for key in g["assignments"]) != Counter(r["id"] for r in records)):
        return []
    search = _Search(records, len(groups), deadline, deep, limits, trace)
    levels, steps, choices = [], [], []
    try:
        nodes = [search.node(i, (i,), group) for i, group in enumerate(groups, 1)]
        while len(nodes) > 1:
            search.tick()
            # Keep even adversarial one-pair-at-a-time inputs bounded. Every
            # published level carries complete plans for all source rows.
            if len(levels) >= (12 if deep else 8):
                trace["merge_limited"] = True
                break
            nodes.sort(key=lambda n: n.key)
            peers = _edges(nodes, deep, deadline)
            staged, used, parents = [], set(), []
            level = len(levels) + 1
            for block in _blocks(nodes, peers):
                search.tick()
                if any(n.index in used for n in block):
                    continue
                leaves = tuple(sorted(i for n in block for i in n.leaves))
                if leaves in search.tried:
                    continue
                if len(search.tried) >= search.cap:
                    trace["merge_limited"] = True
                    break
                search.tried.add(leaves)
                try:
                    accepted = search.join(block)
                except (ValueError, RuntimeError):
                    search.rejections["calculation_failed"] += 1
                    continue
                if not accepted:
                    continue
                identifier = len(groups) + len(steps) + len(staged) + 1
                parent = search.node(identifier, leaves, accepted["groups"][0], True)
                parents.append(parent)
                children = [n.index for n in block]
                used.update(children)
                last = accepted
                staged.append({"level": level, "node": identifier, "children": children,
                               "from": [list(n.leaves) for n in block], "to": list(leaves),
                               "rows": len(parent.group["assignments"]), "kind": accepted["kind"], "source": "merge"})
            if not staged:
                break
            before = len(nodes)
            nodes = sorted(parents + [n for n in nodes if n.index not in used], key=lambda n: n.key)
            option = search.snapshot(nodes, level, last)
            if not option:
                trace["merge_failed"] = True
                break
            steps.extend(staged)
            levels.append(dict(level=level, before=before, after=len(nodes), rows=len(records),
                               step_count=len(staged), design_id=option["id"], clean=option["summary"]["clean"]))
            choices.append(option)
            if trace.get("merge_limited"):
                break
    except TimeoutError:
        trace["merge_limited"] = True
    except (ValueError, RuntimeError):
        trace["merge_failed"] = True
    trace.update(merge_steps=steps, merge_levels=levels, merge_trials=len(search.tried),
                 merge_rejections=dict(search.rejections))
    return sorted(choices, key=lambda x: (not x["summary"]["clean"], len(x["groups"])))

"""Read-only chemistry tools for a single Stage 1 snapshot. No SDK or storage access."""
from collections import Counter, defaultdict
from functools import lru_cache

from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import direct_bond_type, molecule, split_linked_r_values
from markush.substituents.matching.cut_preferences import check_preference, site_names
from markush.linked_r_batch import (chain_split_plan, linked_r_chain, linked_r_graph, position_choices,
                             verify_chain_families)
from markush.substituents.matching.linked_graph import graph_split_plan
from markush.substituents.matching.candidates import linked_terms
from markush.revisions.mutations import combo_key
from markush.substituents.matching.repair import preview_repair, repair_group
from markush.chem.term_semantics import absent_site

MAX_FAMILIES = 60
MAX_PREFERENCE_ROWS = 240
CUTS = ("cuts", "optional_bond_cuts", "ring_hydrogen_cuts")


@lru_cache(maxsize=4096)
def cut_signature(smiles):
    """Structural evidence only. Keep element, isotope and orientation at each endpoint."""
    if absent_site(smiles):
        return ("absent", 0, 0, ())
    mol = molecule(smiles)
    if mol is None:
        raise ValueError("切口片段无法解析。")
    direct = direct_bond_type(mol)
    if direct:
        return ("direct", 0, 0, (str(direct),))
    ends = []
    for port in mol.GetAtoms():
        if port.GetAtomicNum() or port.GetDegree() != 1:
            continue
        atom, = port.GetNeighbors()
        ends.append((port.GetAtomMapNum(), atom.GetSymbol(), atom.GetIsotope(),
                     str(port.GetBonds()[0].GetBondType()), atom.IsInRing(), atom.GetIsAromatic(),
                     atom.GetFormalCharge()))
    if not ends:
        raise ValueError("切口片段缺少有效端点。")
    kind = "fragment" if mol.GetNumHeavyAtoms() else "hydrogen"
    return (kind, mol.GetNumHeavyAtoms(), mol.GetRingInfo().NumRings(), tuple(sorted(ends)))


def describe_cut(sites, signatures):
    def label(sig):
        if sig[0] == "absent":
            return "不存在"
        if sig[0] == "direct":
            return {"SINGLE":"单键直连", "DOUBLE":"双键直连", "TRIPLE":"三键直连"}.get(sig[3][0], "直连")
        if sig[0] == "hydrogen":
            return {2:"氘", 3:"氚"}.get(sig[3][0][2], "氢")
        return f"{sig[1]} 个重原子" + (f"、{sig[2]} 个环" if sig[2] else "")
    title = "，".join(f"{s} 留 {label(part)}" for s,part in zip(sites, signatures, strict=True))
    return title, "按图中各连接端核对取值，重原子数不含端点和氢。"


@lru_cache(maxsize=4096)
def _composition(smiles):
    kind, heavy, rings, ends = cut_signature(smiles)
    if kind == "absent":
        return "不存在"
    if kind == "direct":
        return {"SINGLE":"单键直连", "DOUBLE":"双键直连", "TRIPLE":"三键直连"}[ends[0]]
    if kind == "hydrogen":
        return {2:"氘", 3:"氚"}.get(ends[0][2], "氢")
    mol = molecule(smiles)
    atoms = [a for a in mol.GetAtoms() if a.GetAtomicNum()>1]
    counts = Counter(a.GetSymbol() for a in atoms)
    # Include ports for branching, but not for composition or the number of rings.
    counts_text = "".join(f"{n}{s}" for s,n in sorted(counts.items()))
    features = []
    if rings:
        features.append(f"{rings}环")
    if any(a.GetIsAromatic() for a in atoms):
        features.append("芳香")
    if any(not a.IsInRing() and sum(n.GetAtomicNum()!=1 for n in a.GetNeighbors())>=3
           and a.GetHybridization().name=="SP3" for a in atoms):
        features.append("有分支")
    multiple = set()
    for bond in mol.GetBonds():
        symbol = {2:"=",3:"≡"}.get(bond.GetBondTypeAsDouble())
        a,b = bond.GetBeginAtom(),bond.GetEndAtom()
        if symbol and a.GetAtomicNum() and b.GetAtomicNum():
            multiple.add(symbol.join(sorted((a.GetSymbol(),b.GetSymbol()))))
    features.extend(sorted(multiple))
    for atom in atoms:
        if atom.GetIsotope():
            features.append(f"{atom.GetIsotope()}{atom.GetSymbol()}")
        if atom.GetFormalCharge():
            features.append(f"{atom.GetSymbol()}{atom.GetFormalCharge():+d}")
    if len(atoms)==1:
        a, = atoms
        if not a.GetIsotope() and not a.GetFormalCharge() and not a.GetNumRadicalElectrons():
            label = {("C",3):"甲基", ("C",2):"亚甲基", ("O",1):"羟基", ("N",2):"氨基"}.get(
                (a.GetSymbol(),a.GetTotalNumHs(includeNeighbors=True)))
            if label and all(b.GetBondTypeAsDouble()==1 for b in a.GetBonds()):
                features.append(label)
    return counts_text + ("("+"、".join(features)+")" if features else "")


POSITION_LABELS = {
    "after_first_ring":"首环后切开，内侧保留连接段及首个环系",
    "after_unit_1":"第一段后切开，内侧只保留最靠近母核的基团段",
    "before_last_unit":"末段前切开，外侧只保留最后一个基团段",
    "two_unit_exact":"分界位于两段基团之间",
}


def _positions(group, records, pending):
    """Use a common position only when every pending row has that exact verified option."""
    if len(pending)<2:
        return []
    by_cut, lookup = {}, {}
    for n, row in enumerate(pending, 1):
        checkpoint()
        if len(row["cuts"])<2 or not row["original"]:
            return []
        for key in row["ids"]:
            terms = linked_terms(row, group["assignments"][key])
            for i, (parts,cut) in enumerate(zip(terms,row["cuts"]),1):
                by_cut[key,combo_key(parts)] = i
                lookup[key,i] = (n,dict(original=row["original"], sites=row["sites"], ids=[key],
                                        option=i, cut=cut))
    result = []
    for rule in position_choices(group,records,verified_options=by_cut):
        if rule["options_by_id"].keys() != group["assignments"].keys():
            continue
        collected = {}
        for key, option in rule["options_by_id"].items():
            n, member = lookup[key,option]
            if (n,option) in collected:
                collected[n,option][1]["ids"].append(key)
            else:
                collected[n,option] = n,member
        result.append((rule["id"], list(collected.values())))
    return result if len(result)>1 else []


def _families(pending):
    """Never resolve repeated placements of the same environment by enumeration order."""
    families = defaultdict(list)
    for index, row in enumerate(pending, 1):
        checkpoint()
        if row.get("more_segments") or not row.get("sites") or not row.get("original"):
            continue
        options = list(dict.fromkeys(tuple(c) for name in CUTS for c in row.get(name, ())))
        if len(options) < 2:
            continue
        seen = defaultdict(list)
        for number, cut in enumerate(options, 1):
            signature = tuple(map(cut_signature, cut))
            seen[signature].append((number, cut))
        for signature, matches in seen.items():
            if len(matches) != 1:
                continue
            (number, cut), = matches
            key = (tuple(row["sites"]), signature)
            families[key].append((index, dict(original=row["original"], sites=row["sites"], ids=row["ids"],
                                              option=number, cut=cut)))
    return sorted(families.items(), key=lambda item: -sum(len(m["ids"]) for _,m in item[1]))


class CutEvidence:
    """Aggregate chemical evidence from either first drawing or saved-revision trials."""

    def summary(self, checked):
        """Expose actual allocations, never ask the model to simulate overlapping orders."""
        allocations = Counter()
        for member in checked["recommendations"]:
            code = member["code"]
            if self.positions:
                text = self.labels[code]["label"]
            else:
                text = "，".join(f"{s}={_composition(cut)}" for s,cut in
                                zip(member["sites"],member["cut"],strict=True))
            allocations[code,text] += len(member["ids"])
        return [dict(code=code, count=count, allocation=text) for (code,text),count in allocations.items()]

    def inspect(self, codes):
        """Compute extra RDKit evidence, reporting only aggregate ranges and positive examples."""
        result = []
        for code in codes:
            checkpoint()
            members = self.members[code]
            examples = []
            for parts in self._examples:
                sites = members[0]["sites"]
                if all(s in parts for s in sites):
                    examples.append(tuple(cut_signature(parts[s]) for s in sites))
            segments = []
            for column in zip(*(m["cut"] for m in members), strict=True):
                counts = []
                for part in set(column):
                    fragment = molecule(part)
                    atoms = [a for a in fragment.GetAtoms() if a.GetAtomicNum()]
                    counts.append((sum(a.GetAtomicNum()==6 for a in atoms), sum(a.GetIsAromatic() for a in atoms),
                                   sum(a.IsInRing() for a in atoms), sum(a.GetFormalCharge() for a in atoms)))
                segments.append({field:[min(ns),max(ns)] for field,ns in
                                 zip(("carbons","aromatic_atoms","ring_atoms","charge"),zip(*counts),strict=True)})
            observed = {tuple(map(cut_signature,m["cut"])) for m in members}
            hits = sum(s in observed for s in examples)
            result.append(dict(code=code, sites=list(members[0]["sites"]), ranges=segments,
                               matching_taught=hits, taught_checked=len(examples)))
        return result

    def structure_examples(self, trials):
        """Opt-in only. Use up to three distinct verified structures. Never send input IDs or labels."""
        passed = [t for t in trials if t["passed"]]
        distinct, examples = set(), []
        for row in self.records:
            key = row["id"]
            if key not in self.target["assignments"] or row["problems"] or row["key"] in distinct:
                continue
            choices = {}
            for trial in passed:
                parts = trial["proposal"]["assignments"].get(key)
                if parts:
                    choices[trial["trial"]] = split_linked_r_values(parts)[0]
            if choices:
                examples.append(dict(molecule=row["key"], by_trial=choices))
                distinct.add(row["key"])
            if len(examples)==3:
                break
        return examples

    @staticmethod
    def compare(first, second):
        """Differences refer to verified alternatives; row names and fragment strings stay local."""
        left, right = (trial["proposal"]["assignments"] for trial in (first, second))
        different = Counter()
        changed = 0
        for key in left.keys() & right.keys():
            if combo_key(left[key]) == combo_key(right[key]):
                continue
            changed += 1
            a, b = (split_linked_r_values(parts)[0] for parts in (left[key], right[key]))
            different.update(s for s in a.keys() | b.keys() if a.get(s) != b.get(s))
        return dict(trials=[first["trial"],second["trial"]], changed=changed, by_site=dict(sorted(different.items())),
                    only_first=len(left.keys()-right.keys()), only_second=len(right.keys()-left.keys()))


class CutTools(CutEvidence):
    """A private catalog maps opaque P codes back to exact server-generated cuts."""

    def __init__(self, rules, records, previous, request, protected_ids, taught_ids, *, cache=None, snapshot=None):
        original = repair_group(rules, request.group)
        saved = original["assignments"]
        working = request.assignments if request.assignments is not None else saved
        if working.keys() != saved.keys() or any(len(parts) > 100 for parts in working.values()):
            raise ValueError("请使用当前通式的完整编号与取值。")
        excluded = set(request.excluded_ids)
        if not excluded <= saved.keys():
            raise ValueError("排除的编号不属于当前通式。")
        manual = {k for k in working if combo_key(working[k]) != combo_key(saved[k])}
        if manual.intersection(protected_ids):
            raise ValueError("手动调整涉及已保护的归属，请先单独核对。")
        verified = set(previous["verified_ids"])
        self.protected = excluded | manual | verified | set(protected_ids)
        self.rules, self.records, self.previous = rules, records, previous
        self.group = {**original, "assignments":working}
        remaining = {k:v for k,v in working.items() if k not in self.protected}
        self.target = {**self.group, "assignments":remaining}
        self._verified_cuts = {}  # bound to this one immutable comparison snapshot
        core = molecule(original["core"])
        self.graph = linked_r_graph(core, strict=True)
        self.edges = self.graph.edges if self.graph else linked_r_chain(core)
        if not self.edges:
            raise ValueError("请选择相连变量进行比较。")
        self._examples = []
        for key in (set(taught_ids) & verified & saved.keys()) - excluded - manual:
            values, _ = split_linked_r_values(saved[key])
            self._examples.append(values)
        # Snapshot includes user, revision, records, decisions and the complete working copy.
        # Reuse only the enumerated local cuts, never a model response or a live RDKit object.
        key = (snapshot,"chemistry")
        cacheable = cache is not None and snapshot is not None
        entry = cache.get(key) if cacheable else None
        self.catalog_hit = entry is not None
        if entry is not None:
            self.pending, self.positions, self.skipped, self.members, self.labels = entry
            # The cache is JSON. A later order can need a new full trial even
            # when the catalog is warm. Both validators key cuts by tuple.
            for members in self.members.values():
                for member in members:
                    member["cut"] = tuple(member["cut"])
            return
        self._enumerate(records,remaining)
        if cacheable and self.members:
            cache.put(key,[self.pending,self.positions,self.skipped,self.members,self.labels])

    def _enumerate(self,records,remaining):
        if not remaining:
            self.pending = []
        elif self.graph:
            self.pending = graph_split_plan(self.target, records, self.graph)["pending_groups"]
        else:
            self.pending = chain_split_plan(self.target, records, self.edges, independent=True)["pending_groups"]
        positions = (_positions(self.target,records,self.pending)
                     if not self.graph and len(self.edges)==1 else [])
        self.positions = bool(positions)
        families = positions or _families(self.pending)
        self.skipped = max(0, len(families) - MAX_FAMILIES)
        self.members, self.labels = {}, {}
        displayed = site_names(self.group["core"])
        for i, (key, members) in enumerate(families[:MAX_FAMILIES], 1):
            code = f"P{i}"
            self.members[code] = [dict(m,code=code) for _,m in members]
            if self.positions:
                label = POSITION_LABELS[key]
                reason = "按相同位置重新核对每条分子，逐条确认切口后再计算整批。"
            else:
                sites, signature = key
                label, reason = describe_cut([displayed.get(k,k) for k in sites], signature)
            self.labels[code] = dict(label=label, reason=reason, families=[code])

    def matching_untried(self, instruction, active, expired):
        """Find a unique remaining whole-batch cut. A match still needs a full trial."""
        if self.graph or self.positions or self.skipped:
            return None
        pending = self.target["assignments"]
        codes = [code for code in self.members if code not in active]
        if not codes or not pending or len(codes)*len(pending) > MAX_PREFERENCE_ROWS:
            return None
        match = None
        for code in codes:
            checkpoint()
            assignments = {}
            for member in self.members[code]:
                for key in member["ids"]:
                    if expired() or key not in pending or key in assignments:
                        return None
                    choices = linked_terms({**member, "cuts":[member["cut"]]}, pending[key])
                    if len(choices) != 1:
                        return None
                    assignments[key] = choices[0]
            if assignments.keys() != pending.keys():
                return None
            proposal = dict(classes=[self.labels[code]], assignments=assignments)
            ok, _ = check_preference(instruction, self.target["core"], proposal)
            if ok is None or (ok and match is not None):
                return None
            if ok:
                match = code
        return match

    def trial(self, order, source):
        proposal = verify_chain_families(self.target, self.records, self.edges, self.pending, self.members,
                                         [self.labels[c] for c in order], source=source, skipped=self.skipped,
                                         graph=self.graph, verified_cuts=self._verified_cuts)
        if self.protected.intersection(proposal["assignments"]):
            raise ValueError("该方案触及受保护的编号，已停止试算。")
        return preview_repair(self.rules, self.records, self.previous, self.group, proposal)

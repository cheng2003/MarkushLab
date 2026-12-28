"""Build selectable whole-row plans from the same verified cuts used by the editors.

A family is a review unit. A plan is an explicit mapping from input ID to a
local family option, never an ordinal shared across different menus.
"""
from collections import defaultdict
from functools import lru_cache

from rdkit import Chem, rdBase

from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import (atom_variable_count, direct_bond_type, molecule, rebuild,
                        serialize_draft_mol, split_linked_r_values)
from markush.substituents.matching.linked_positions import choose_cut_for_strategy, segment_fragment_units
from markush.substituents.matching.linked_review import chain_cut_end
from markush.substituents.matching.linked_solver import (NonIndependentFragment, chain_sites, chain_split_plan, matches_before_chain_extension,
                            single_anchor_fragment, skip_linker, verified_cut)
from markush.substituents.matching.linked_topology import linked_r_chain, linked_r_components
from markush.substituents.matching.candidates import MAX_ROW_CHOICES, solve_rows
from markush.revisions.mutations import combo_key, remap_ports
from markush.chem.term_semantics import CandidateSearchLimit, ReconstructionUncertain


def _tree_extension(core, previous):
    """Prune new leaves. Require the identical earlier drawing, including labels and bonds."""
    def numbers(mol):
        return {a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()}

    added = numbers(core) - numbers(previous)
    if not added:
        return False
    current,old = linked_r_components(core),linked_r_components(previous)
    if not current or any(n!=1 or g.closures for g,n in (*current,*old)):
        return False
    leaves = {int(e.far_site[1:]) for g,_ in current for e in g.edges}
    if not added <= leaves:
        return False
    trimmed = Chem.RWMol(core)
    for atom in reversed(list(core.GetAtoms())):
        if not atom.GetAtomicNum() and atom.GetAtomMapNum() in added:
            trimmed.RemoveAtom(atom.GetIdx())
    return serialize_draft_mol(trimmed)==serialize_draft_mol(previous)


def extension_sources(formula, groups):
    """An unchanged, uniquely rooted subgraph only. A different X domain is a new problem."""
    core = molecule(formula["core"])
    edges = linked_r_chain(core)
    def domain(g):
        return atom_variable_count(g), {k:sorted(v) for k,v in (g.get("atom_choices") or {}).items()}

    result = []
    for group in groups:
        if (group.get("combinations") is not None or group.get("sub_definitions")
                or domain(group) != domain(formula)):
            continue
        previous = molecule(group["core"])
        old = linked_r_chain(previous)
        if edges:
            if (len(old) >= len(edges) or any(
                    (a.near_site,a.far_site,a.bond_type) != (b.near_site,b.far_site,b.bond_type)
                    for a,b in zip(old, edges))):
                continue
            if not matches_before_chain_extension(formula["core"],group["core"],edges):
                continue
        elif not _tree_extension(core,previous):
            continue
        if group.get("assignments"):
            result.append({k:group.get(k) for k in ("core","x_sites","atom_choices","assignments")})
    return result


def _uncut_reference(group, edges, rows):
    """Independently solve the drawing before a first split, never guess from option order."""
    from markush.substituents.matching.site_equivalence import collapse
    core = Chem.RWMol(molecule(group["core"]))
    removed = {e.far_site for e in edges}
    for atom in reversed(list(core.GetAtoms())):
        if not atom.GetAtomicNum() and f"R{atom.GetAtomMapNum()}" in removed:
            core.RemoveAtom(atom.GetIdx())
    base = dict(group, core=serialize_draft_mol(core))
    from markush.substituents.matching.port_search import port_search
    search = port_search(base)
    solved, pending = solve_rows(base, rows, search=search)
    # Only a proven orbit of unnamed, interchangeable, achiral sibling ports
    # may supply a reference orientation. It is still an opt-in proposal.
    folded = collapse(base, rows, solved, pending)
    return dict(base, assignments=solved), set(folded) | (solved.keys() & search.reduced.keys() if search else set())


def _split_values(parts, sites):
    values, regular = split_linked_r_values(parts)
    if set(sites) != values.keys():
        raise ValueError("相连变量的端点不完整。")
    return values, combo_key(regular)


def _parts(ordinary, sites, cut):
    return [*ordinary, *(f"{s}={v}" for s,v in zip(sites,cut,strict=True))]


def _join_at(left, right, port):
    """Join one interface. A direct link transfers its outside port to the other end."""
    for link, other in ((left,right),(right,left)):
        order = direct_bond_type(link)
        if not order:
            continue
        ports = {a.GetAtomMapNum() for a in link.GetAtoms()}
        targets = [a for a in other.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == port]
        if (port not in ports or len(ports) != 2 or len(targets) != 1
                or order != Chem.BondType.SINGLE or targets[0].GetDegree() != 1
                or targets[0].GetBonds()[0].GetBondType() != order):
            raise ValueError("不能无损合并直连端口。")
        targets[0].SetAtomMapNum((ports-{port}).pop())
        return other
    with rdBase.BlockLogs():
        joined = Chem.molzip(left,right)
        if joined is None or Chem.SanitizeMol(joined,catchErrors=True):
            raise ValueError("新增变量未能合回原位置")
    return Chem.RemoveHs(joined)


@lru_cache(maxsize=64)
def _old_edges(previous):
    return tuple(e for g,_ in linked_r_components(molecule(previous)) for e in g.edges)


def _contract(parts, edges, previous):
    """Join only the newly added branches and compare the complete old assignment."""
    old = _old_edges(previous)
    old_sites = set(chain_sites(old))
    old_ports = {(e.near_site,e.far_site):e.join for e in old}
    values,ordinary = split_linked_r_values(parts)
    ports = {}
    for edge in reversed(edges):
        a,b = edge.near_site,edge.far_site
        if (a,b) in old_ports:
            ports[edge.join] = old_ports[a,b]
            continue
        joined = _join_at(molecule(values[a]), molecule(values.pop(b)), edge.join)
        values[a] = Chem.MolToSmiles(joined,isomericSmiles=True)
    terms = [f"{s}={v}" if s in old_sites else v for s,v in values.items()]
    return combo_key([*ordinary,*remap_ports(terms,ports)])


def _unique_cut(segment, mode, remaining):
    if mode == "back":
        index = segment["unit_count"] - remaining
        return next((c for c in segment["cuts"] if c["index"] == index),None)
    return choose_cut_for_strategy(segment,mode)


def _policies(edges, labels, start):
    """One policy per positional intention, independent of path length or R numbering."""
    names = [labels[s] for s in chain_sites(edges)]
    # A strategy specifies every interface, including those after a selected ring.
    count = len(edges) - start
    if count >= 2:
        yield ("after_first_ring", "after_unit_1"), f"{names[start]} 保留首环，之后从近端逐段切分"
        yield ("after_first_ring", "back"), f"{names[start]} 保留首环，之后从末端逐段切分"
        yield ("after_unit_1", "after_first_ring"), f"{names[start]} 取第一段，之后依次保留下一环系"
        yield ("after_unit_1", "back"), "第一段单列，其余从末端逐段切分"
    else:
        yield ("after_first_ring",), f"{names[start]} 保留第一个环系"
    yield ("after_unit_1",), (f"第一段归 {names[start]}，其余归 {names[-1]}" if count == 1
                             else f"从近端逐段切分，余下归 {names[-1]}")
    yield ("back",), (f"最后一段归 {names[-1]}，其余归 {names[start]}" if count == 1
                      else f"从末端逐段切分，余下归 {names[start]}")


@lru_cache(maxsize=4096)
def _composition(smiles):
    """A visible fragment description, used only for explicit whole-row proposals."""
    fragment = molecule(smiles)
    atoms = [a for a in fragment.GetAtoms() if a.GetAtomicNum()]
    if not atoms or any(a.GetFormalCharge() or a.GetIsotope() or a.GetAtomicNum()==1 for a in atoms):
        return None
    if len(atoms)==1 and atoms[0].GetAtomicNum()!=6:
        return "单个"+atoms[0].GetSymbol()
    if any(a.GetIsAromatic() for a in atoms):
        return "含芳环"
    if any(a.IsInRing() for a in atoms):
        return "含非芳环"
    if all(a.GetAtomicNum()==6 and str(a.GetHybridization())=="SP3" for a in atoms):
        return "饱和碳链"
    return "无环含"+"、".join(sorted({a.GetSymbol() for a in atoms}))


class BatchCuts:
    def __init__(self, group, records, sources, history, all_history, *, first=False):
        self.group = group
        self.records = records
        self.history = history
        self.all_history = all_history
        core = molecule(group["core"])
        self.chain = linked_r_chain(core)
        components = linked_r_components(core)
        self.edges = tuple(e for g,_ in components for e in g.edges)
        self.supported = all(n == 1 and not g.closures for g,n in components)
        self.sites = chain_sites(self.edges)
        self.sources = {k:src for src in sources for k in src["assignments"]}
        self.first = first
        self.references = set()
        self.equivalent = set()
        self.paths = {}
        self.direct_paths = defaultdict(dict)
        self.reopened = {}
        self.skip = defaultdict(list)
        self.eligible = set()
        self.segments = lru_cache(maxsize=2048)(
            lambda tail,edge: segment_fragment_units(molecule(tail),edge,reject_ties=True))

    def _start(self, key, row, item, options):
        """Return unchanged terms, fixed near fragments and the remaining original tail."""
        if key in self.sources:
            src = self.sources[key]
            before = src["assignments"][key]
            if not verified_cut(src,before,row["key"],rebuild):
                raise ValueError("原稿取值未通过还原")
            old = linked_r_chain(molecule(src["core"]))
            if not old:
                fragment, ordinary = single_anchor_fragment(before,self.chain[0],False)
                return combo_key(ordinary), (), Chem.MolToSmiles(fragment, isomericSmiles=True)
            ports = {o.join:n.join for o,n in zip(old,self.chain)}
            values, ordinary = _split_values(remap_ports(before,ports),chain_sites(old))
            return ordinary,tuple(values[s] for s in self.sites[:len(old)]),values[self.sites[len(old)]]
        initial = item.get("unsplit")
        if initial:
            fragment, ordinary = single_anchor_fragment(initial,self.chain[0],False)
        else:
            # A supplemental direct link may have reopened a previously unique cut.
            fragment, ordinary = single_anchor_fragment(options[0],self.chain[0],self.chain)
        return combo_key(ordinary),(),Chem.MolToSmiles(fragment, isomericSmiles=True)

    def _tail_choices(self, row, ordinary, prefix, tail):
        """Ask the existing independent chain solver, including its explicit H/direct alternatives."""
        key = row["id"]
        original = _parts(ordinary,self.sites[:len(prefix)+1],(*prefix,tail))
        plan = chain_split_plan({**self.group,"assignments":{key:original}}, [row], self.chain, independent=True)
        if key in plan["assignments"]:
            yield plan["assignments"][key]
        for item in plan["pending_groups"]:
            if item.get("code") == "search_limited":
                raise CandidateSearchLimit(item["reason"])
            if item.get("code") == "calculation_failed":
                raise ReconstructionUncertain(item["reason"])
            for kind in ("cuts","ring_hydrogen_cuts","optional_bond_cuts"):
                for cut in item.get(kind,()):
                    yield _parts(ordinary,self.sites,(*prefix,*cut))

    def _walk(self, start, modes):
        ordinary,prefix,tail = start
        cuts = list(prefix)
        for i,edge in enumerate(self.chain[len(prefix):]):
            seg = self.segments(tail,edge)
            mode = modes[min(i,len(modes)-1)]
            cut = _unique_cut(seg,mode,len(self.chain)-len(cuts))
            if seg.get("ambiguous_axis") and (mode=="back" or not cut):
                return None,None
            if not cut or cut.get("is_hydrogen"):
                return None,(ordinary,tuple(cuts),tail)
            cuts.append(cut["near"])
            tail = cut["far"]
        return combo_key(_parts(ordinary,self.sites,(*cuts,tail))),None

    def _extend(self, row, item, options):
        """Only add solver-verified alternatives for a demonstrated or positional prefix."""
        key = row["id"]
        start = self._start(key,row,item,options)
        prefix = start[1]
        self.paths[key] = start
        existing = {combo_key(parts):parts for parts in options}
        prefixes = {start} if prefix else set()
        # Also cover first drawings with no saved prefix. A ring can be terminal
        # or a single atom can leave H. Do not silently choose either expression.
        for modes,_ in _policies(self.chain,{s:s for s in self.sites},len(prefix)):
            _,stopped = self._walk(start,modes)
            if not stopped:
                continue
            ordinary, fixed, tail = stopped
            remaining = self.chain[len(fixed):]
            segment = self.segments(tail,remaining[0])
            if any(not cut.get("is_hydrogen") for cut in segment["cuts"]):
                continue
            if len(remaining)==1:
                prefixes.add(stopped)
            elif fixed:
                # The same boundary may be followed by several omitted units.
                # Never iterate over arbitrary subsets or move a retained atom.
                run = []
                for edge in remaining:
                    pair = skip_linker(molecule(tail),edge)
                    if not pair:
                        break
                    direct,tail = pair
                    run.append(direct)
                else:
                    result = _parts(ordinary,self.sites,(*fixed,*run,tail))
                    signature = combo_key(result)
                    if signature in existing or verified_cut(self.group,result,row["key"],rebuild):
                        existing.setdefault(signature,result)
                        self.direct_paths[key][modes] = (len(fixed),signature)
                        if len(existing)>MAX_ROW_CHOICES:
                            raise CandidateSearchLimit("补充直连候选达到上限。")
        for partial in sorted(prefixes):
            for result in self._tail_choices(row,*partial):
                if not prefix and not item.get("unsplit"):
                    # A unique heavy cut reopened only to compare a direct
                    # link must not introduce a new terminal H convention.
                    values,_ = split_linked_r_values(result)
                    if not molecule(values[self.sites[-1]]).GetNumHeavyAtoms():
                        continue
                signature = combo_key(result)
                existing.setdefault(signature,result)
                if len(existing) > MAX_ROW_CHOICES:
                    raise CandidateSearchLimit("补充原切口候选达到上限。")
        return list(existing.values())

    def prepare(self, auto, pending, *, trace=None):
        self.allowed = {}
        if not self.supported:
            self.skip["闭环或多锚点，请核对连接方向"] = [k for k,v in pending.items() if v["options"]]
            return
        # Two-site menus already have positional shortcuts. Enable cumulative
        # choices only when a positional pick would leave a group of short tails.
        short_group = False
        if len(self.chain) == 1:
            def short(item):
                return (item.get("unsplit") and item["options"] and not item.get("alignments")
                        and all(not all(molecule(s).GetNumHeavyAtoms() for s in split_linked_r_values(p)[0].values())
                                for p in item["options"]))
            short_group = sum(bool(short(v)) for k,v in pending.items() if k not in self.all_history) >= 2
        if self.first and self.chain:
            unresolved = [r for r in self.records if r["id"] not in self.all_history
                          and r["id"] not in self.sources and (v := pending.get(r["id"]))
                          and v["options"] and not any(v.get(k) for k in ("alignments","unsplit","inner_link"))]
            if unresolved:
                try:
                    source, self.equivalent = _uncut_reference(self.group, self.chain, unresolved)
                    self.references = set(source["assignments"])
                    self.sources.update(dict.fromkeys(self.references, source))
                except (ValueError, RuntimeError) as error:
                    if trace:
                        for row in unresolved:
                            trace.error(row["id"], "_uncut_reference", error, stage="batch")
                    # Optional proof only. Leave the original choices and diagnostics intact.
                    self.skip["原片段复核未完成"].extend(r["id"] for r in unresolved)
        for row in self.records:
            checkpoint()
            key = row["id"]
            item = pending.get(key,{})
            options = item.get("options") or ([auto[key]] if key in auto else [])
            # A supplemental direct link or H may not be enumerated when
            # reopening. Require the exact saved assignment and a new rebuild.
            prior = self.history.get(key,{}).get("chosen")
            if prior and (options or item.get("code")=="prior_unresolved"):
                saved = (self.all_history[key].get("state") or {}).get("parts")
                if saved and list(combo_key(saved)) == list(prior) and not any(
                        combo_key(o)==tuple(prior) for o in options):
                    try:
                        if len(options)<MAX_ROW_CHOICES and verified_cut(self.group,saved,row["key"],rebuild):
                            pending[key] = dict(options=[*options,saved], reason="原拆分已按本图重新还原，请核对。")
                            auto.pop(key,None)
                    except (RuntimeError, ValueError) as error:
                        if trace:
                            trace.error(key, "verified_cut", error, stage="batch")
                        self.skip["原切口复核未完成"].append(key)
            if not options:
                continue
            if key in self.history:
                continue
            if key in self.all_history and key not in self.sources:
                self.skip["已有其他通式的人工记录，保留原选择"].append(key)
                if key in auto:
                    pending[key] = dict(options=[auto.pop(key)],reason="原稿有人工选择，请单独核对。")
                continue
            if item.get("alignments") or (key not in auto and key not in self.sources
                    and not (item.get("unsplit") or item.get("inner_link"))):
                self.skip["骨架或其他位置有多种归属"].append(key)
                continue
            # The existing two-site position panel owns ordinary single cuts.
            if len(self.chain)==1 and (key in auto or (item.get("unsplit") and not short_group)) and key not in self.sources:
                continue
            # Replay the menu's directed walk on conventional heavy cuts too.
            # Only a different verified allocation should reopen an automatic row.
            if key in auto and key not in self.sources and not self.chain:
                continue
            try:
                contexts = {_split_values(v,self.sites)[1] for v in options}
                if len(contexts) != 1 and key not in self.sources:
                    raise ValueError("其他位置有多种归属")
                if self.chain:
                    options = self._extend(row,item,options)
                if key in self.sources:
                    src = self.sources[key]
                    before = src["assignments"][key]
                    if not self.chain and not verified_cut(src,before,row["key"],rebuild):
                        raise ValueError("原稿取值未通过还原")
                    expected = combo_key(before)
                    # The independent tail solver deliberately stops when it
                    # finds ordinary cuts. A verified direct link from the full
                    # graph is equally valid if it contracts to this exact owner.
                    self.allowed[key] = {combo_key(o) for o in options
                                         if _contract(o,self.edges,src["core"]) == expected}
                if key in self.allowed and not self.allowed[key]:
                    raise ValueError("沿用上次切口后没有可用候选")
            except (ValueError,RuntimeError) as exc:
                if trace:
                    trace.error(key, "BatchCuts.prepare", exc, stage="batch")
                self.paths.pop(key,None)
                reason = ("联合成环或多端片段，请核对全部连接端" if isinstance(exc,NonIndependentFragment)
                          else "原切口或连接端未核完，需单独核对")
                self.skip[reason].append(key)
                if isinstance(exc,(CandidateSearchLimit,ReconstructionUncertain)):
                    code = "search_limited" if isinstance(exc,CandidateSearchLimit) else "calculation_failed"
                    pending[key] = dict(options=[],code=code,reason=str(exc))
                    auto.pop(key,None)
                elif key in auto:
                    pending[key] = dict(options=[auto.pop(key)],reason="未能核对原切口，请单独确认。")
                continue
            if key in auto and len(options)==1 and key not in self.all_history:
                continue
            if key in auto or len(options) != len(item["options"]):
                if key in auto:
                    self.reopened[key] = combo_key(auto[key])
                reason = ("常规切口和保留前段的切法均可还原，请核对各段归属。" if len(options)>1
                          else "保留原切口后请确认新增位置。")
                pending[key] = dict(item, options=options, reason=reason)
                auto.pop(key,None)
            self.eligible.add(key)

        # A lone alternative with no batch or prior instruction to reconcile
        # keeps the normal single-molecule workflow. Explicit review is separate.
        if len(self.eligible)==1 and self.reopened:
            key, = self.eligible
            if key not in self.sources:
                token = self.reopened.pop(key)
                auto[key] = next(p for p in pending.pop(key)["options"] if combo_key(p)==token)
                self.eligible.remove(key)

    def permits(self, key, signature):
        """Both position shortcuts and full plans must prove the same old assignment."""
        if key in self.sources:
            return key in self.eligible and signature in self.allowed.get(key, ())
        return key not in self.all_history

    def _positions(self, key, choices, labels, plans):
        start = self.paths[key]
        offset = len(start[1])
        for modes,title in _policies(self.chain,labels,offset):
            sig,stopped = self._walk(start,modes)
            carried = "、".join(labels[s] for s in self.sites[:offset])
            title = (f"保留 {carried}，" if carried else "") + title
            if sig in choices:
                plans["position",title][key] = choices[sig]
            elif modes in self.direct_paths.get(key, {}):
                first, signature = self.direct_paths[key][modes]
                if signature in choices:
                    names = "、".join(labels[s] for s in self.sites[first:-1])
                    detail = f"{title}，末段不足时 {names} 用单键直连，完整余段归 {labels[self.sites[-1]]}"
                    plans["direct",detail][key] = choices[signature]
            elif stopped and len(stopped[1]) == len(self.chain)-1:
                ordinary,prefix,tail = stopped
                cuts = self.segments(tail,self.chain[-1])["cuts"]
                if cuts and not cuts[0].get("is_hydrogen"):
                    continue
                # An explicit second decision. Keep exactly the same prefix, not
                # just any direct/H option that happens to occur in this row.
                fixed = set(combo_key(_parts(ordinary,self.sites[:-2],prefix)))
                kinds = defaultdict(list)
                for parts,option in choices.items():
                    if not fixed.issubset(parts):
                        continue
                    values,_ = split_linked_r_values(parts)
                    near,far = (molecule(values[s]) for s in self.sites[-2:])
                    if direct_bond_type(near)==Chem.BondType.SINGLE and far.GetNumHeavyAtoms():
                        kinds["direct"].append(option)
                    elif (near.GetNumHeavyAtoms() and far.GetNumAtoms()==2
                          and any(a.GetAtomicNum()==1 and not a.GetIsotope() for a in far.GetAtoms())):
                        kinds["hydrogen"].append(option)
                lead = "、".join(labels[s] for s in self.sites[:-2])
                prefix_mode = modes[0] if offset < len(prefix) else "saved"
                for kind,opts in kinds.items():
                    if len(opts) != 1:
                        continue
                    near,far = (labels[s] for s in self.sites[-2:])
                    context = {"saved":f"保留 {lead}" if lead else "保留完整片段", "after_first_ring":"保留首环",
                               "after_unit_1":"保留近端分段", "back":"从末端分段"}[prefix_mode]
                    detail = f"{near} 用单键直连，剩余归 {far}" if kind=="direct" else f"剩余归 {near}，{far} 取氢"
                    if len(self.chain)-offset>2:
                        context = title+"，末段不足时"
                    plans[kind,context+"，"+detail][key] = opts[0]

    def menu(self, families, labels):
        from markush.substituents.matching.linked_review import describe_cut_environments
        positions,classes,roles = defaultdict(dict),defaultdict(dict),defaultdict(dict)
        inherited = []
        reopened = {}
        for family in families:
            for key in family["ids"]:
                if key not in self.eligible:
                    continue
                checkpoint()
                choices = {}
                for option in family["options"]:
                    parts = combo_key(option["assignments"][key])
                    if parts == self.reopened.get(key):
                        reopened[key] = option["key"]
                    if self.permits(key, parts):
                        choices[parts] = option["key"]
                if key in self.allowed and key not in self.references:
                    inherited.append(key)
                if key in self.paths:
                    self._positions(key,choices,labels,positions)
                    # An intact terminal unit can require any number of consecutive
                    # zero-atom linkers. Only group an exact, unique, verified run.
                    self._direct_runs(key,choices,labels,positions)
                if key in self.allowed and len(choices)==1:
                    parts,option = next(iter(choices.items()))
                    values,_ = split_linked_r_values(parts)
                    if all(molecule(v).GetNumHeavyAtoms() for v in values.values()):
                        positions["position","保留原切口，新增位置仅有一种已核验的常规切法"][key] = option
                matches,compositions = defaultdict(list),defaultdict(list)
                for parts,option in choices.items():
                    values,_ = split_linked_r_values(parts)
                    signature = tuple(_composition(values[s]) for s in self.sites)
                    if all(signature):
                        compositions[signature].append(option)
                    ends = tuple((chain_cut_end(values[e.near_site],e.join,e.anchor),
                                  chain_cut_end(values[e.far_site],e.join)) for e in self.edges)
                    if all(a and b and a[0] not in ("H","*") and b[0] not in ("H","*") for a,b in ends):
                        matches[ends].append(option)
                for ends,hits in matches.items():
                    if len(hits)==1:
                        classes[ends][key] = hits[0]
                for signature,hits in compositions.items():
                    if len(hits)==1:
                        roles[signature][key] = hits[0]
        plans,seen = [],set()

        def add(kind,title,options,detail=""):
            signature = tuple(sorted(options.items()))
            if signature in seen or not options:
                return
            seen.add(signature)
            plans.append(dict(id=f"B{len(plans)+1}",kind=kind,title=title,detail=detail,options_by_id=options))

        for (kind,title),options in positions.items():
            if len(options)>1 or kind!="position":
                add(kind,title,options)
        for signature,options in sorted(roles.items(),key=lambda kv:(-len(kv[1]),kv[0])):
            if len(options)<2:
                break
            add("role","，".join(f"{labels[s]} {value}" for s,value in zip(self.sites,signature)),options)
        for ends,options in sorted(classes.items(),key=lambda kv:(-len(kv[1]),kv[0])):
            if len(options)<2:
                break
            boundary,detail = describe_cut_environments(ends)
            detail += " 各切口两端的杂化类型依次为 " + "、".join(f"{a[2]}–{b[2]}" for a,b in ends) + "。"
            add("class",boundary,options,detail)
        return dict(plans=plans, inherited_ids=inherited, reopened=reopened, skipped=dict(self.skip),
                    reference_ids=sorted(self.references & self.eligible),
                    equivalent_ids=sorted(self.equivalent & self.eligible),
                    edges=[[labels[e.near_site],labels[e.far_site]] for e in self.edges])

    def _direct_runs(self, key, choices, labels, plans):
        offset = len(self.paths[key][1])
        omitted = self.sites[offset:-1]
        if not omitted or any(key in ids for (kind,_),ids in plans.items() if kind=="direct"):
            return
        options = []
        for parts, option in choices.items():
            values, _ = split_linked_r_values(parts)
            if sum(bool(molecule(values[s]).GetNumHeavyAtoms()) for s in self.sites[offset:]) > 1:
                return
            if (all(direct_bond_type(molecule(values[s])) == Chem.BondType.SINGLE for s in omitted)
                    and molecule(values[self.sites[-1]]).GetNumHeavyAtoms()):
                options.append(option)
        if len(options)==1:
            names = "、".join(labels[s] for s in omitted)
            lead = "保留原切口，" if offset else ""
            title = f"{lead}{names} 用单键直连，完整余段归 {labels[self.sites[-1]]}"
            plans["direct",title][key] = options[0]

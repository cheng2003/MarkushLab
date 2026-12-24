"""Check cut boundaries on the fully reassembled molecule, independent of candidate ordering."""
from collections import Counter, deque
from dataclasses import dataclass, replace
import json
import re

from rdkit import Chem

from markush.chemistry import (ASSIGNMENT_TERM, DIRECT_ASSIGNMENT_TERMS, DIRECT_BONDS, is_atom_variable,
                        rebuild_molecule, split_linked_r_values)


# Context matters. Neutral amines exclude acyl, sulfonyl, imine and aromatic nitrogen.
ANCHORS = {
    "胺氮": "[N;X3;+0;!$([N]-[C,S,P]=[O,S,N]);!$([N]-[N,O,S,P]);!$([N]-[!#6;!#1])]",
    "酰胺氮": "[NX3;+0]-[CX3](=[OX1])",
    "磺酰胺氮": "[NX3;+0]-[SX4](=[OX1])(=[OX1])",
    "醚氧": "[OX2;H0](-[#6;!$(C=O)])-[#6;!$(C=O)]",
    "羰基碳": "[CX3](=[OX1])",
    "饱和碳": "[C;X4;+0]",
    "氧": "[#8]", "氮": "[#7]", "碳": "[#6]", "硫": "[#16]",
}
QUERIES = {name:Chem.MolFromSmarts(pattern) for name,pattern in ANCHORS.items()}
ATOM = "(" + "|".join(ANCHORS) + ")"
BEGINS = re.compile(r"(R[1-9]\d*)(?:从|以)(母核外侧的|靠母核的|末端的|远端的)?" + ATOM + r"(?:原子)?(?:开始|起)")
ENDS = re.compile(r"(?:直?到|截至)(?:紧挨|紧邻)?" + ATOM + r"(?:前的|之前的|相邻的|的)" + ATOM + r"(?:原子)?(?:为止)?")
REST = re.compile(r"(?:("+"|".join(ANCHORS)+r")及)?(?:剩余|其余|余下|剩下)(?:的?(?:部分|片段))?(?:都|全部)?(?:归|归入|给|留给|放在|放入)(R[1-9]\d*)")
SPECIAL = ("直链亚烷基", "单个杂原子")


@dataclass(frozen=True)
class Boundary:
    start: str | None = None
    end: str | None = None
    following: str | None = None


@dataclass(frozen=True)
class Region:
    """A directed region of a single, linear sequence of R sites."""
    kind: str
    head: str | None = None
    following: str | None = None
    methyl: bool = False
    direct: bool = False
    count: int = 0


_NEAR = r"(?:靠近?母核|母核旁|母核外侧|核边)的?"
_FAR = r"(?:远端|末端|最外侧)的?"
_HEAD = r"(胺氮|氨基|氧|醚氧|硫)"
_TO_SITE = re.compile(r"(.+?)(?:全部|都|整体)?(?:记入|记为|放在|归入|归|给|为)(R[1-9]\d*)")
_FROM_SITE = re.compile(r"(R[1-9]\d*)(?:固定为|只表示|只取|仅取|只留|仅留|保留|为|是|=)(.+)")
_CONTAINS = re.compile(r"(R[1-9]\d*)(?:要|需)?(?:包含|含有|含)(.+)")
_RING = re.compile(_FAR + r"(?:取代或未取代的)?(苯环|芳环|芳香环)(?:(?:及|和|连同)环上的?取代基)?")
_METHYL = r"(?:其)?氮上的?甲基"
_CARBONS = r"(?:中间)?碳链(?:(?:及|和)(?:其|碳)?支链)?"
_METHYLENES = re.compile(r"([一二两三四五六七八九1-9])个亚甲基")
_RING_BOND = re.compile(r"(?:两环|两个芳环)直接相连时(R[1-9]\d*)(?:记为|为|取)单键")


def _region(clause, sites):
    """Consume the complete predicate. No unparsed qualifiers may confer a match."""
    contains = False
    if match := _CONTAINS.fullmatch(clause):
        site, phrase = match.groups()
        contains = True
    elif match := _FROM_SITE.fullmatch(clause):
        site, phrase = match.groups()
    elif match := _TO_SITE.fullmatch(clause):
        phrase, site = match.groups()
        if re.fullmatch(r"中间含"+ATOM+"的部分", phrase):
            phrase = phrase[3:-3]
            if site not in sites[1:-1]:
                return None
            contains = True
    else:
        return None
    if site not in sites:
        return None
    if contains:
        if phrase in ANCHORS:
            return site, Region("contains", head=phrase)
        if (match := _RING.fullmatch(phrase)) and site == sites[-1]:
            return site, Region("contains_ring", head=match[1])
        return None
    if re.match(r"(?:从)?"+_NEAR, phrase) and site != sites[0]:
        return None
    if phrase.startswith("中间") and site not in sites[1:-1]:
        return None
    if match := _METHYLENES.fullmatch(re.sub("^"+_NEAR, "", phrase)):
        digit = match[1].replace("两","二")
        count = int(digit) if digit.isascii() else 1+"一二三四五六七八九".index(digit)
        return site, Region("alkylene", count=count)
    if site!=sites[-1] and re.fullmatch(_CARBONS, phrase):
        return site, Region("chain")
    if re.fullmatch(r"(?:胺氮|氨基)(?:和|及|连同)"+_METHYL, phrase):
        return site, Region("amino", head="胺氮", methyl=True)
    if match := re.fullmatch(_NEAR+_HEAD+r"(?:及|和|连同)(?:其后|后面)(?:相连)?的"+_CARBONS, phrase):
        return site, Region("chain", head="胺氮" if match[1]=="氨基" else match[1])
    if match := re.fullmatch(r"从"+_NEAR+_HEAD+r"起(?:至|到)"+ATOM+r"(?:前|之前)的碳", phrase):
        return site, Region("chain", head="胺氮" if match[1]=="氨基" else match[1], following=match[2])
    if re.fullmatch(r"两个芳(?:香)?环之?间的连接基", phrase) and len(sites)==2 and site==sites[0]:
        return site, Region("linker")
    # A ring including its substituents is not interchangeable with an
    # instruction to keep only that ring. Leave exclusive wording for review.
    if site != sites[-1] or re.match(r"R[1-9]\d*(?:只|仅)",clause):
        return None
    if match := _RING.fullmatch(phrase):
        return site, Region("ring", head=match[1])
    if match := re.fullmatch(r"醚氧(?:连同|及|和)"+_RING.pattern, phrase):
        return site, Region("aryloxy", head=match[1])
    if re.fullmatch(r"(?:"+_FAR+r")?芳氧基", phrase):
        return site, Region("aryloxy", head="芳环")
    return None


def _modifier(clause, previous, sites):
    if previous is None:
        return None
    site, rule, _, text = previous
    if isinstance(rule, Region):
        if rule.kind=="chain" and rule.head=="胺氮" and re.fullmatch(r"(?:包括|包含)"+_METHYL, clause):
            return site, replace(rule, methyl=True), True, text+"，"+clause
        if rule.kind=="chain" and re.fullmatch(r"碳(?:上的)?支链(?:一起|一并)保留", clause):
            return site, rule, True, text+"，"+clause
        if rule.kind=="linker" and (match := _RING_BOND.fullmatch(clause)) and site==match[1]:
            return site, replace(rule, direct=True), True, text+"，"+clause
    if (isinstance(rule, Boundary) and rule.start=="胺氮" and site==sites[-1]
            and clause in ("含氮环保持完整", "含氮环整体保留")):
        return site, Region("amine_tail", head="胺氮"), True, text+"，"+clause
    return None


def edge_constraints(clauses, sites):
    """Consume complete directed clauses only. Reject dangling or contradictory endpoints."""
    result, rest = [], []
    previous = None
    for clause in clauses:
        if updated := _modifier(clause, previous, sites):
            result[-1] = updated
        elif parsed := _region(clause, sites):
            result.append((*parsed, True, clause))
        elif match := BEGINS.fullmatch(clause):
            site, direction, symbol = match.groups()
            if site not in sites or (direction and site != (
                    sites[-1] if direction.startswith(("末端","远端")) else sites[0])):
                return None, []
            result.append((site, Boundary(start=symbol), True, clause))
        elif match := ENDS.fullmatch(clause):
            if not previous or not isinstance(previous[1], Boundary) or not previous[1].start:
                return None, []
            site = result[-1][0]
            if site == sites[-1]:
                return None, []
            following, end = match.groups()
            result.append((site, Boundary(end=end,following=following), True, clause))
        elif match := REST.fullmatch(clause):
            start, site = match.groups()
            if (site != sites[-1] or clause!=clauses[-1] or not (result or rest)
                    or any(k==site for k,*_ in result)):
                return None, []
            if start:
                result.append((site, Boundary(start=start), True, clause))
            else:
                result.append((site, Boundary(), True, clause))
        else:
            rest.append(clause)
            previous = None
            continue
        previous = result[-1]
    return result, rest


def trace(core, parts, sites, atom_choices=None):
    count = sum(map(is_atom_variable, parts))
    mol = rebuild_molecule(core, parts, trace=True, x_sites=count, atom_choices=atom_choices)
    owned = {site:set() for site in sites}
    for atom in mol.GetAtoms():
        if atom.HasProp(ASSIGNMENT_TERM):
            site = atom.GetProp(ASSIGNMENT_TERM).partition("=")[0]
            if site in owned:
                owned[site].add(atom.GetIdx())
    return mol, owned


def atoms(mol, kind):
    # The first atom is the owner. The rest of each SMARTS only establishes context.
    return {m[0] for m in _matches(mol, QUERIES[kind])}


def _matches(mol, query):
    matches = mol.GetSubstructMatches(query, maxMatches=4097)
    if len(matches)>4096:
        raise ValueError("原子环境匹配超出核对上限")
    return matches


def crossing(mol, left, right):
    pairs = [(i,a.GetIdx()) for i in left for a in mol.GetAtomWithIdx(i).GetNeighbors()
             if a.GetIdx() in right]
    if len(pairs)!=1:
        return None
    a,b = pairs[0]
    edge = mol.GetBondBetweenAtoms(a,b)
    return (a,b) if edge.GetBondType()==Chem.BondType.SINGLE and not edge.IsInRing() else None


_ELEMENTS = {6:"碳", 7:"氮", 8:"氧", 9:"氟", 15:"磷", 16:"硫", 17:"氯", 35:"溴", 53:"碘"}
_CENTRES = {k:QUERIES[k] for k in ("胺氮","酰胺氮","磺酰胺氮","醚氧","羰基碳","饱和碳")}
_CENTRES["磺酰基硫"] = Chem.MolFromSmarts("[SX4;+0](=[OX1])(=[OX1])")

# Whole multi-atom units, shared with the explicit clause checker. Every
# atom in a match must be owned by the same site, including the halogens.
WHOLE_GROUPS = {
    "脲桥": Chem.MolFromSmarts("[NX3;+0]-[CX3;+0](=[OX1;+0])-[NX3;+0]"),
    "氰基": Chem.MolFromSmarts("[CX2;+0]#[NX1;+0]"),
    "硝基": Chem.MolFromSmarts("[NX3;+1](=[OX1;+0])-[OX1;-1]"),
    "磺酰基": _CENTRES["磺酰基硫"],
    **{prefix+element+"甲基": Chem.MolFromSmarts(f"[CX4;+0;H{3-count}]" + f"(-[{atom}X1;+0])"*count)
       for element,atom in zip("氟氯溴碘", ("F","Cl","Br","I"))
       for count,prefix in enumerate(("", "二", "三"), 1)},
}


def _local_groups(mol, members):
    """A centre can qualify from its neighbours even when the whole group is split."""
    names = []
    for a in members:
        symbol = _ELEMENTS.get(a.GetAtomicNum(), a.GetSymbol())
        names.append({symbol, "环"+symbol} if a.IsInRing() else {symbol})
    groups = [(name, set(hit)) for name, query in WHOLE_GROUPS.items() if name != "磺酰基"
              for hit in _matches(mol, query)]
    for kind, query in _CENTRES.items():
        for hit in _matches(mol, query):
            names[hit[0]].add(kind)
            if kind in ("羰基碳","磺酰基硫"):
                groups.append((kind[:-1], set(hit)))
    for a, kinds in zip(members, names, strict=True):
        # Do not absorb a separately assigned hydrogen (or isotope) into the
        # neighbouring term, e.g. -CH2- followed by R3=H is not R2=methyl.
        if any(n.GetAtomicNum()==1 for n in a.GetNeighbors()):
            continue
        h = a.GetTotalNumHs()
        if "饱和碳" in kinds:
            if h==2:
                kinds.add("亚甲基")
            elif h==3:
                kinds.add("甲基")
                for n in a.GetNeighbors():
                    if n.GetAtomicNum()==8 and n.GetTotalDegree()==2 and not n.GetFormalCharge():
                        groups.append(("甲氧基", {a.GetIdx(), n.GetIdx()}))
                    if n.GetAtomicNum()==7:
                        groups.append(("氮及所连甲基", {a.GetIdx(), n.GetIdx()}))
        if ("氮" in kinds and h == 1 and a.GetDegree() == 2 and a.GetTotalValence() == 3
                and not a.GetIsAromatic() and not a.GetFormalCharge() and not a.GetNumRadicalElectrons()):
            kinds.add("NH")
        if "氧" in kinds and h==1 and a.GetTotalDegree()==2 and not a.GetFormalCharge():
            kinds.add("羟基")
    return names, groups


def _ring_facts(mol, ids):
    for ring in mol.GetRingInfo().AtomRings():
        if not ids.issuperset(ring):
            continue
        members = [mol.GetAtomWithIdx(i) for i in ring]
        elements = {a.GetAtomicNum() for a in members}
        yield "含环"
        if elements != {6}:
            yield "含杂环"
        if 7 in elements:
            yield "含氮环"
        if all(mol.GetBondBetweenAtoms(i, ring[k-1]).GetIsAromatic() for k,i in enumerate(ring)):
            yield "含芳环"
            if elements=={6} and len(ring)==6:
                yield "含苯环"
        elif all(b.GetBondType()==Chem.BondType.SINGLE for a in members for b in a.GetBonds()):
            yield "含饱和环"
            if 7 in elements:
                yield "含饱和含氮环"


def _saturated_bicycle(mol, ids, neighbors):
    """Classify only an entire saturated carbocyclic ring system of cycle rank two."""
    for i in ids:
        atom = mol.GetAtomWithIdx(i)
        if (atom.GetAtomicNum()!=6 or not atom.IsInRing() or atom.GetFormalCharge()
                or atom.GetNumRadicalElectrons() or atom.GetTotalValence()!=4):
            return None
        if any(b.GetBondType()!=Chem.BondType.SINGLE or b.IsInRing()!=(b.GetOtherAtomIdx(i) in ids)
               for b in atom.GetBonds()):
            return None
    degree = {i:len(neighbors[i] & ids) for i in ids}
    heads = {i for i,d in degree.items() if d!=2}
    if sorted(degree[i] for i in heads) not in ([3,3],[4]):
        return None
    # Removing both bridgeheads leaves one component per non-empty path.
    # A shared edge in a fused system contributes a zero-length path.
    lengths = [0] if len(heads)==2 and neighbors[next(iter(heads))] & heads else []
    todo = ids - heads
    while todo:
        component = set()
        stack = [todo.pop()]
        while stack:
            i = stack.pop()
            component.add(i)
            more = neighbors[i] & todo
            stack.extend(more)
            todo.difference_update(more)
        if any(not neighbors[h].intersection(component) for h in heads):
            return None
        lengths.append(len(component))
    if len(lengths)!=len(heads)+1:
        return None
    bridge = len(heads)==2
    return ("双环" if bridge else "螺")+"["+".".join(map(str,sorted(lengths,reverse=bridge)))+"]"


def _directed_facts(mol, ids, scaffold, neighbors, names, facts):
    # Determine direction from the rebuilt graph, never from R numbering or SMILES order.
    # The segment may have siblings, a zero-atom parent or more than one scaffold anchor.
    boundary = [(i,j) for i in ids for j in neighbors[i] - ids]
    reached = set(scaffold)
    stack = list(scaffold)
    while stack:
        new = neighbors[stack.pop()] - ids - reached
        stack.extend(new)
        reached.update(new)
    starts = [(i,j) for i,j in boundary if j in reached]
    if len(starts)!=1:
        return
    start, _ = starts[0]
    facts.update("从"+s+"起" for s in names[start])
    benzene = ("含苯环" in facts and len(ids)==6
               and all(not mol.GetAtomWithIdx(i).GetFormalCharge()
                       and not mol.GetAtomWithIdx(i).GetNumRadicalElectrons()
                       and mol.GetRingInfo().NumAtomRings(i)==1 for i in ids))
    if len(boundary)==1 and mol.GetAtomWithIdx(start).IsInRing():
        facts.add("环及全部外侧取代基")
        if benzene:
            facts.add("仅苯基")
    if len(boundary)==2:
        end, = [i for i,j in boundary if j not in reached]
        facts.update("到"+s+"止" for s in names[end])
        if benzene and start!=end:
            distance = len(Chem.GetShortestPath(mol,start,end))-1
            if distance in (1,2,3):
                facts.add("仅"+"邻间对"[distance-1]+"亚苯基")
        if len(ids)==2 and start!=end and all("碳" in names[i] and
                not mol.GetAtomWithIdx(i).IsInRing() and not mol.GetAtomWithIdx(i).GetFormalCharge()
                for i in ids):
            kind = mol.GetBondBetweenAtoms(start,end).GetBondType()
            if kind == Chem.BondType.TRIPLE:
                facts.add("仅碳碳三键")
            if kind == Chem.BondType.DOUBLE:
                facts.add("仅碳碳双键")
    # A side carbon must belong to this very segment. An outgoing branch port,
    # carbonyl oxygen or ring closure does not count.
    if len(boundary)>2:
        return
    path = set()
    if len(boundary)==2:
        path = {start} if start==end else set(Chem.GetShortestPath(mol,start,end))
    for i in path or ids:
        a = mol.GetAtomWithIdx(i)
        if a.IsInRing() or not names[i].intersection(("饱和碳","胺氮","酰胺氮","磺酰胺氮")):
            continue
        if sum(mol.GetAtomWithIdx(j).GetAtomicNum()>1 for j in neighbors[i])<3:
            continue
        branches = (neighbors[i] & ids) - path
        if not path:
            # A terminal chain needs two outward carbon arms. Halogens on a
            # linear chain must not establish a second carbon direction.
            if i != start:
                branches.discard(Chem.GetShortestPath(mol, start, i)[-2])
            if sum("碳" in names[j] for j in branches)<2:
                continue
        if any("饱和碳" in names[j] and not mol.GetAtomWithIdx(j).IsInRing() for j in branches):
            facts.add("含支链")
            if "饱和碳" in names[i]:
                facts.add("含碳支链")


def segment_facts(core, parts, atom_choices=None) -> dict[str, frozenset[str]]:
    """Positive facts for linked R values. Facts alone never certify a candidate or a cut."""
    values, _ = split_linked_r_values(parts)
    if not values:
        raise ValueError("没有可追溯的相连变量。")
    mol, owned = trace(core, parts, values, atom_choices)
    members = [mol.GetAtomWithIdx(i) for i in range(mol.GetNumAtoms())]
    neighbors = [{n.GetIdx() for n in a.GetNeighbors()} for a in members]
    scaffold = {a.GetIdx() for a in members if not a.HasProp(ASSIGNMENT_TERM)
                or is_atom_variable(a.GetProp(ASSIGNMENT_TERM))}
    direct = {term: DIRECT_BONDS[b.GetBondType()]+"直连" for b in mol.GetBonds()
              if b.HasProp(DIRECT_ASSIGNMENT_TERMS) and b.GetBondType() in DIRECT_BONDS
              for term in json.loads(b.GetProp(DIRECT_ASSIGNMENT_TERMS))}
    names, groups = _local_groups(mol, members)
    result = {}
    for site, ids in owned.items():
        if not ids:
            key = f"{site}={values[site]}"
            if key not in direct:
                raise ValueError("未能证实直连键。")
            result[site] = frozenset([direct[key]])
            continue
        heavy = {i for i in ids if members[i].GetAtomicNum()>1}
        if not heavy:
            atom = members[next(iter(ids))]
            isotope = atom.GetIsotope()
            if len(ids)!=1 or isotope not in (0,1,2,3) or atom.GetFormalCharge():
                raise ValueError("氢原子归属不明确。")
            result[site] = frozenset([("氢","氢","氘","氚")[isotope]])
            continue
        facts = {f"重原子数{len(heavy)}", f"碳数{sum('碳' in names[i] for i in heavy)}"}
        facts.update("含"+s for i in heavy for s in names[i])
        if len(ids)==1:
            facts.update("仅"+s for s in names[next(iter(ids))])
        for name, group in groups:
            if group <= ids:
                facts.add("含"+name)
                if group==ids:
                    facts.add("仅"+name)
        if all("饱和碳" in names[i] and not members[i].IsInRing() for i in ids):
            facts.add("饱和碳链")
            if all("亚甲基" in names[i] for i in ids):
                facts.add("直链亚烷基")
                if len(ids)==2:
                    facts.add("仅亚乙基")
            elif len(ids)==2 and {"含亚甲基","含甲基"} <= facts:
                facts.add("仅乙基")
        facts.update(_ring_facts(mol, ids))
        if "含饱和环" in facts and (ring := _saturated_bicycle(mol, ids, neighbors)):
            facts.add("仅"+ring)
        _directed_facts(mol, ids, scaffold, neighbors, names, facts)
        result[site] = frozenset(facts)
    return result


def lesson_boundary(core, parts, atom_choices=None):
    """Compare the two sides of every taught cut on the reconstructed molecule.
    A repeated chemical boundary cannot be located from this example alone.
    """
    values, _ = split_linked_r_values(parts)
    mol, owned = trace(core, parts, values, atom_choices)
    owner = {i:s for s,ids in owned.items() for i in ids}

    def endpoint(atom):
        # Preserve aromaticity, adjacent multiple bonds and the neighbouring
        # heteroatoms of a carbonyl, even if they belong to another site.
        multiple, hetero = [], []
        for bond in atom.GetBonds():
            if bond.GetIsAromatic():
                continue
            element = bond.GetOtherAtom(atom).GetAtomicNum()
            if bond.GetBondType()!=Chem.BondType.SINGLE:
                multiple.append((str(bond.GetBondType()),element))
            elif element not in (1,6):
                hetero.append(element)
        # Adjacent substituents can change without altering a saturated
        # spacer. At acyl and sulfonyl centres they determine its role.
        acyl = any(element in (8,16) for _,element in multiple)
        methyl = atom.GetAtomicNum()==6 and atom.GetTotalNumHs()==3
        aryl_link = atom.GetAtomicNum()!=6 and any(a.GetIsAromatic() for a in atom.GetNeighbors())
        return (atom.GetAtomicNum(),atom.GetIsotope(),atom.GetFormalCharge(),methyl,aryl_link,
                atom.GetIsAromatic(),atom.IsInRing(),tuple(sorted(multiple)),tuple(sorted(hetero)) if acyl else ())

    # Count occurrences outwards from the one scaffold connection. An
    # N-C bond on the far side of a tertiary amine is not another C-N entry.
    starts = [i for i in owner for a in mol.GetAtomWithIdx(i).GetNeighbors() if a.GetIdx() not in owner]
    if len(starts)!=1:
        return None
    depth = {starts[0]:0}
    queue = deque(starts)
    while queue:
        i = queue.popleft()
        for atom in mol.GetAtomWithIdx(i).GetNeighbors():
            j = atom.GetIdx()
            if j in owner and j not in depth:
                depth[j] = depth[i]+1
                queue.append(j)
    if len(depth)!=len(owner):
        return None
    roles = {i:endpoint(mol.GetAtomWithIdx(i)) for i in owner}
    counts, cuts = Counter(), []
    for bond in mol.GetBonds():
        i, j = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if i not in owner or j not in owner:
            continue
        if depth[i]==depth[j] or bond.IsInRing():
            if owner[i]!=owner[j]:
                return None
            continue
        if depth[i] > depth[j]:
            i,j = j,i
        edge = str(bond.GetBondType()), roles[i], roles[j]
        counts[edge] += 1
        if owner[i]!=owner[j]:
            cuts.append((owner[i],owner[j],edge))
    if cuts and all(counts[edge]==1 for _,_,edge in cuts):
        return tuple(sorted(cuts))


def _ring(mol, ids, kind):
    """An unqualified terminal ring must identify one unfused aromatic ring."""
    rings = [set(r) for r in mol.GetRingInfo().AtomRings()
             if ids.intersection(r) and all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in r)]
    if len(rings)!=1 or not rings[0] <= ids:
        return set()
    ring, = rings
    if any(mol.GetRingInfo().NumAtomRings(i)!=1 for i in ring):
        return set()
    if kind=="苯环" and (len(ring)!=6 or any(mol.GetAtomWithIdx(i).GetAtomicNum()!=6 for i in ring)):
        return set()
    return ring


def _chain(mol, ids, start, end, rule):
    carbons = ids - {start} if rule.head else ids
    if any(mol.GetAtomWithIdx(i).IsInRing() for i in ids):
        return False
    if not carbons <= atoms(mol, "饱和碳"):
        return False
    if rule.kind=="alkylene":
        return (len(ids)==rule.count and
                all(mol.GetAtomWithIdx(i).GetTotalNumHs(includeNeighbors=True)==2 for i in ids))
    if not rule.head:
        return bool(carbons)
    # An N-alkyl branch is not a carbon branch along the selected path. Only an
    # explicitly retained methyl may sit on the N outside the through path.
    neighbours = {a.GetIdx() for a in mol.GetAtomWithIdx(start).GetNeighbors()} & carbons
    if rule.kind=="amino":
        if end!=start or neighbours!=carbons:
            return False
        branches = neighbours
    else:
        if end not in carbons:
            return False
        path = Chem.GetShortestPath(mol, start, end)
        if not path or not set(path)<=ids:
            return False
        branches = neighbours - {path[1]}
    return not branches or (rule.methyl and len(branches)==1 and
                             mol.GetAtomWithIdx(next(iter(branches))).GetTotalNumHs()==3)


def _evaluate_region(mol, owned, sites, site, rule):
    pos = sites.index(site)
    ids = owned[site]
    chain = set().union(*owned.values())
    scaffold = set(range(mol.GetNumAtoms())) - chain
    previous = next((owned[s] for s in reversed(sites[:pos]) if owned[s]), scaffold)
    following = owned[sites[pos+1]] if pos+1 < len(sites) else set()
    if rule.kind=="contains":
        return bool(ids & atoms(mol,rule.head))
    if rule.kind=="contains_ring":
        return bool(_ring(mol,ids,rule.head))
    if not ids:
        # A direct single bond has no owned atom. Both aromatic endpoints and
        # the non-ring single bond itself must be present on the final graph.
        edge = crossing(mol,previous,following)
        return bool(rule.kind=="linker" and rule.direct and edge
                    and all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in edge))
    entry = crossing(mol,previous,ids)
    if not entry:
        return False
    start = entry[1]
    if rule.kind in ("ring","aryloxy"):
        ring = _ring(mol,ids,rule.head)
        if rule.kind=="ring":
            return start in ring
        return start in atoms(mol,"醚氧") and bool(crossing(mol,{start},ring))
    if rule.head and start not in atoms(mol,rule.head):
        return False
    if rule.kind=="amine_tail":
        return all(set(r) <= ids for r in mol.GetRingInfo().AtomRings()
                   if chain.intersection(r) and any(mol.GetAtomWithIdx(i).GetAtomicNum()==7 for i in r))
    exit_edge = crossing(mol,ids,following)
    if not exit_edge:
        return False
    end, other = exit_edge
    if rule.kind=="linker":
        if not all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in (entry[0],other)):
            return False
        path = {start} if start==end else set(Chem.GetShortestPath(mol,start,end))
        return path==ids and not any(mol.GetAtomWithIdx(i).IsInRing() for i in ids)
    if rule.following and other not in atoms(mol,rule.following):
        return False
    return _chain(mol,ids,start,end,rule)


def evaluate(mol, owned, sites, site, rule):
    ids = owned[site]
    if isinstance(rule, Region):
        return _evaluate_region(mol,owned,sites,site,rule)
    if rule in SPECIAL:
        group = [mol.GetAtomWithIdx(i) for i in ids if mol.GetAtomWithIdx(i).GetAtomicNum()>1]
        if rule=="单个杂原子":
            return len(group)==1 and group[0].GetAtomicNum()!=6
        if not group or any(a.GetAtomicNum()!=6 or a.GetFormalCharge() or a.GetIsAromatic()
                            or a.GetHybridization()!=Chem.HybridizationType.SP3 or a.IsInRing()
                            or a.GetTotalNumHs(includeNeighbors=True)!=2 for a in group):
            return False
        return True
    pos = sites.index(site)
    if rule.start:
        previous = (owned[sites[pos-1]] if pos else
                    set(range(mol.GetNumAtoms())) - set().union(*owned.values()))
        edge = crossing(mol,previous,ids)
        return bool(edge and edge[1] in atoms(mol,rule.start))
    if rule.end:
        edge = crossing(mol, ids, owned[sites[pos+1]])
        return bool(edge and edge[0] in atoms(mol,rule.end) and edge[1] in atoms(mol,rule.following))
    # The terminal variable is explicitly the remainder. No additional atom requirement.
    return True

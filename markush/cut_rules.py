"""Check cut boundaries on the fully reassembled molecule, independent of candidate ordering."""
from dataclasses import dataclass, replace
import re

from rdkit import Chem

from .chemistry import ASSIGNMENT_TERM, is_atom_variable, rebuild_molecule


# Context matters. Neutral amines exclude acyl, sulfonyl, imine and aromatic nitrogen.
_ANCHORS = {
    "胺氮": "[N;X3;+0;!$([N]-[C,S,P]=[O,S,N]);!$([N]-[N,O,S,P]);!$([N]-[!#6;!#1])]",
    "酰胺氮": "[NX3;+0]-[CX3](=[OX1])",
    "磺酰胺氮": "[NX3;+0]-[SX4](=[OX1])(=[OX1])",
    "醚氧": "[OX2;H0](-[#6;!$(C=O)])-[#6;!$(C=O)]",
    "羰基碳": "[CX3](=[OX1])",
    "饱和碳": "[C;X4;+0]",
    "氧": "[#8]", "氮": "[#7]", "碳": "[#6]", "硫": "[#16]",
}
QUERIES = {name:Chem.MolFromSmarts(pattern) for name,pattern in _ANCHORS.items()}
ATOM = "(" + "|".join(_ANCHORS) + ")"
BEGINS = re.compile(r"(R[1-9]\d*)(?:从|以)(母核外侧的|靠母核的|末端的|远端的)?" + ATOM + r"(?:原子)?(?:开始|起)")
ENDS = re.compile(r"(?:直?到|截至)(?:紧挨|紧邻)?" + ATOM + r"(?:前的|之前的|相邻的|的)" + ATOM + r"(?:原子)?(?:为止)?")
REST = re.compile(r"(?:("+"|".join(_ANCHORS)+r")及)?(?:剩余|其余|余下)(?:部分|片段)?(?:归|归入|给|留给)(R[1-9]\d*)")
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
        if phrase in _ANCHORS:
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
    matches = mol.GetSubstructMatches(QUERIES[kind],maxMatches=4097)
    if len(matches)>4096:
        raise ValueError("原子环境匹配超出核对上限")
    return {m[0] for m in matches}


def crossing(mol, left, right):
    pairs = [(i,a.GetIdx()) for i in left for a in mol.GetAtomWithIdx(i).GetNeighbors()
             if a.GetIdx() in right]
    if len(pairs)!=1:
        return None
    a,b = pairs[0]
    edge = mol.GetBondBetweenAtoms(a,b)
    return (a,b) if edge.GetBondType()==Chem.BondType.SINGLE and not edge.IsInRing() else None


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

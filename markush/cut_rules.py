"""Check cut boundaries on the fully reassembled molecule, independent of candidate ordering."""
from dataclasses import dataclass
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
BEGINS = re.compile(r"(R[1-9]\d*)(?:从|以)(?:母核外侧的|靠母核的)?" + ATOM + r"(?:原子)?(?:开始|起)")
ENDS = re.compile(r"(?:直?到|截至)(?:紧挨|紧邻)?" + ATOM + r"(?:前的|之前的|相邻的|的)" + ATOM + r"(?:原子)?(?:为止)?")
REST = re.compile(r"(?:("+"|".join(_ANCHORS)+r")及)?(?:剩余|其余|余下)(?:部分|片段)?(?:归|归入|给|留给)(R[1-9]\d*)")
SPECIAL = ("直链亚烷基", "单个杂原子")


@dataclass(frozen=True)
class Boundary:
    start: str | None = None
    end: str | None = None
    following: str | None = None


def edge_constraints(clauses, sites):
    """Consume complete directed clauses only. Reject dangling or contradictory endpoints."""
    result, rest = [], []
    for clause in clauses:
        if match := BEGINS.fullmatch(clause):
            site, symbol = match.groups()
            if site not in sites:
                return None, []
            result.append((site, Boundary(start=symbol), True, clause))
        elif match := ENDS.fullmatch(clause):
            if not result:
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


def evaluate(mol, owned, sites, site, rule):
    ids = owned[site]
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

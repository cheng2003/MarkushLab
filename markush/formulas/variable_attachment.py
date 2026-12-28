"""Bounded position variation on a labelled, connected drawing.

Indices are one-based in the canonical template. They are never indices of a
target molecule, a browser selection, or a separately canonicalised variant.
"""
from markush.errors import InvalidInput
from base64 import b64encode
from functools import lru_cache
from hashlib import sha256
from itertools import product
from math import prod
import json
from xml.sax.saxutils import escape

from rdkit import Chem, rdBase
from rdkit.Chem.Draw import rdMolDraw2D

from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import (_svg_ring_labels, ring_labels, atom_variable_count, core_site_labels, draft_attachment_atoms,
                        draw_variable_labels, molecule, normalize_markush_smiles,
                        validated_formula_smiles)
from markush.chem.sites import checked_atom_sites
from markush.contracts import PositionRule

MAX_PLACEMENTS = 512
MAX_VARIANTS = 256


def _identity(group):
    value = [group["core"], atom_variable_count(group),
             {k:sorted(v) for k,v in (group.get("atom_choices") or {}).items()}]
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _safe_atom(atom):
    # Substitution must not guess an isotope, a lone pair, a charge, or a
    # stereochemical direction. Mapped atoms may also be variable X sites.
    return (atom.GetAtomicNum() > 1 and not atom.GetAtomMapNum()
            and not atom.GetFormalCharge() and not atom.GetNumRadicalElectrons()
            and not atom.GetNumExplicitHs()
            and atom.GetChiralTag() == Chem.ChiralType.CHI_UNSPECIFIED
            and all(b.GetStereo() == Chem.BondStereo.STEREONONE
                    and b.GetBondDir() == Chem.BondDir.NONE for b in atom.GetBonds()))


def _component(atom):
    found, stack = {atom.GetIdx()}, [atom]
    while stack:
        for other in stack.pop().GetNeighbors():
            if other.GetAtomicNum() and other.GetIdx() not in found:
                found.add(other.GetIdx())
                stack.append(other)
    return found


def _layout(group):
    core = group["core"]
    if normalize_markush_smiles(core) != core:
        raise InvalidInput("请先重新识别通式，再选择连接位置。")
    mol = molecule(core)
    checked_atom_sites(mol, group.get("atom_choices"))
    names = core_site_labels(mol)
    ends = {}
    free = {a.GetIdx() for a in mol.GetAtoms() if _safe_atom(a) and a.GetNumImplicitHs()
            and all(n.GetAtomicNum() for n in a.GetNeighbors())}
    for site, var in sorted(draft_attachment_atoms(mol).items()):
        for bond in var.GetBonds():
            anchor = bond.GetOtherAtom(var)
            if (not _safe_atom(anchor) or bond.GetBondType() != Chem.BondType.SINGLE
                    or bond.GetIsAromatic() or any(n.GetIdx()!=var.GetIdx() and not n.GetAtomicNum()
                                                   for n in anchor.GetNeighbors())):
                continue
            idx = anchor.GetIdx()
            choices = (_component(anchor) & free) | {idx}
            if len(choices) < 2:
                continue
            # Keep the full cyclic order for hit testing. Only the filtered
            # targets belong in a placement rule, never the display polygon.
            rings, paths = [], []
            for ring in mol.GetRingInfo().AtomRings():
                if idx not in ring or any(not mol.GetAtomWithIdx(i).GetAtomicNum() for i in ring):
                    continue
                targets = sorted(i+1 for i in ring if i in choices)
                if len(targets)>1:
                    rings.append(targets)
                    paths.append([i+1 for i in ring])
            ends[site,idx+1] = dict(site=site, label=names[site], anchor=idx+1, variable=var.GetIdx()+1,
                                    targets=sorted(i+1 for i in choices),
                                    rings=rings, ring_paths=paths)
    return mol, ends


def _drawing(mol,group):
    drawer = rdMolDraw2D.MolDraw2DSVG(900,430)
    drawer.drawOptions().padding = .09
    draw_variable_labels(mol,drawer.drawOptions(),x_sites=atom_variable_count(group))
    for atom in mol.GetAtoms():
        if atom.HasProp("atomNote"):
            atom.ClearProp("atomNote")
    return drawer


def diagram(group):
    mol, ends = _layout(group)
    drawer = _drawing(mol,group)
    drawer.DrawMolecule(mol)
    drawer.FinishDrawing()
    points = []
    for atom in mol.GetAtoms():
        p = drawer.GetDrawCoords(atom.GetIdx())
        points.append(dict(number=atom.GetIdx()+1, element=atom.GetSymbol(),
                           x=round(p.x/9,3), y=round(p.y/4.3,3)))
    svg = _svg_ring_labels(drawer.GetDrawingText(),ring_labels(mol)).replace("iso-8859-1","UTF-8")
    return dict(core=group["core"],basis=_identity(group),ends=list(ends.values()),points=points,
                svg=b64encode(svg.encode()).decode("ascii"))


def scope_diagram(group):
    """A numbered reference diagram, never used as proof of an observed combination."""
    mol = molecule(group["core"])
    rule = group["positions"]
    labels = core_site_labels(mol)
    ports = draft_attachment_atoms(mol)
    drawer = _drawing(mol,group)
    targets, lines, variable_bonds = set(), [], []
    for end in rule["ends"]:
        site,anchor = end["site"],end["anchor"]
        targets.update(end["targets"])
        bond = mol.GetBondBetweenAtoms(ports[site].GetIdx(),anchor-1)
        variable_bonds.append(bond.GetIdx())
        lines.append(f'{labels[site]}（原位 {anchor}）→ '+ "、".join(map(str,end["targets"])))
    allowed = [i-1 for i in sorted(targets)]
    for idx in sorted(set(allowed) | {e["anchor"]-1 for e in rule["ends"]}):
        mol.GetAtomWithIdx(idx).SetProp("atomNote",str(idx+1))
    drawer.drawOptions().annotationFontScale = .72
    drawer.DrawMolecule(mol,highlightAtoms=allowed,highlightBonds=[],
                        highlightAtomColors={i:(.65,.92,.83) for i in allowed})
    drawer.FinishDrawing()
    svg = _svg_ring_labels(drawer.GetDrawingText(),ring_labels(mol)).replace("iso-8859-1","UTF-8")
    for idx in variable_bonds:
        svg = svg.replace(f"class='bond-{idx} ",f"stroke-dasharray='6 4' class='bond-{idx} ")
    # Embed the constraints in the downloadable copy as well. An unqualified
    # picture could silently turn a whitelist into a Cartesian product.
    notes = ["选位范围示意 · 虚线为原连接方向，每端只选一处。位置编号只对应本图。",*lines]
    if rule.get("pairs"):
        notes.append("按以上端点顺序，仅允许下列组合")
        notes.extend("、".join(map(str,row)) for row in rule["pairs"])
    else:
        notes.append("允许不冲突的组合。")
    notes.append("该图仅表示匹配范围，不代表均有实例。")
    rows = [line[i:i+54] for line in notes for i in range(0,len(line),54)]
    height = 440+24*len(rows)
    svg = svg.replace("height='430px'",f"height='{height}px'").replace("viewBox='0 0 900 430'",f"viewBox='0 0 900 {height}'")
    legend = "".join(f'<text x="20" y="{442+24*i}" font-size="15" fill="#18465d">{escape(text)}</text>'
                     for i,text in enumerate(rows))
    return b64encode(svg.replace("</svg>",legend+"</svg>").encode()).decode("ascii")


def validate_rule(group, rule):
    spec = PositionRule.model_validate(rule)
    if spec.basis != _identity(group):
        raise InvalidInput("主图或原子变量已经变化，请重新指定可变连接位点。")
    mol, ends = _layout(group)
    ordered, used = [], set()
    for entry in spec.ends:
        key = entry.site,entry.anchor
        end = ends.get(key)
        if (not end or key in used or len(set(entry.targets))!=len(entry.targets)
                or not set(entry.targets) <= set(end["targets"])):
            raise InvalidInput("连接端重复或目标位置不可用，请核对键型、占位、立体及可取代的氢。")
        used.add(key)
        ordered.append(end)
    if spec.pairs:
        if len({tuple(p) for p in spec.pairs}) != len(spec.pairs):
            raise InvalidInput("指定的连接位置组合重复。")
        for row in spec.pairs:
            if (len(row)!=len(ordered) or len(set(row))!=len(row)
                    or any(n not in e.targets for n,e in zip(row,spec.ends))):
                raise InvalidInput("指定的位置组合不完整、重复占位或超出允许范围。")
    elif prod(len(e.targets) for e in spec.ends)>MAX_PLACEMENTS:
        raise InvalidInput(f"位置组合超过 {MAX_PLACEMENTS} 种，尚未计算。请缩小范围或指定组合。")
    return mol, ordered, spec


def _move(mol, ends, targets, count):
    """Only replace bonds to dummy ports, never mutate the template or the input."""
    clone = Chem.RWMol(mol)
    for end, n in zip(ends, targets, strict=True):
        if n != end["anchor"]:
            clone.RemoveBond(end["variable"]-1, end["anchor"]-1)
            clone.AddBond(end["variable"]-1, n-1, Chem.BondType.SINGLE)
    with rdBase.BlockLogs():
        if Chem.SanitizeMol(clone,catchErrors=True):
            raise InvalidInput("移动连接端后价态或芳香性无效，请缩小位置范围。")
    if any(a.GetIsAromatic()!=b.GetIsAromatic() or a.GetChiralTag()!=b.GetChiralTag()
           for a,b in zip(mol.GetAtoms(),clone.GetAtoms())):
        raise InvalidInput("新位置会改变芳香性或立体中心，请单独绘制。")
    core = validated_formula_smiles(clone,count)
    other = molecule(core)
    if (core_site_labels(other)!=core_site_labels(mol)
            or Chem.MolToSmiles(other)!=Chem.MolToSmiles(clone)):
        raise InvalidInput("具体连接图无法无损读回，请单独核对。")
    return core


def describe(group, rule, landing):
    names = core_site_labels(group["core"])
    return "，".join(f'{names[e["site"]]}（原位 {e["anchor"]}）→ {n}'
                    for e,n in zip(rule["ends"],landing,strict=True))


def expand(group, rule):
    mol, ends, spec = validate_rule(group,rule)
    values = [e.targets for e in spec.ends]
    unique = {}
    for row in spec.pairs or product(*values):
        checkpoint()
        if len(set(row)) != len(row):
            continue
        core = _move(mol, ends, row, atom_variable_count(group))
        # Preserve all witnesses for chemically identical placements, including
        # symmetry on a ring. The full labelled graph, not just the ring, is the key.
        if core not in unique:
            if len(unique)>=MAX_VARIANTS:
                raise InvalidInput("不同连接图过多，尚未完成计算。请指定组合后重试。")
            unique[core] = dict(core=core,landing=list(row),equivalents=[],
                                title=describe(group,spec.model_dump(),row))
        else:
            unique[core]["equivalents"].append(list(row))
    if not unique:
        raise InvalidInput("连接端会同时占用同一位置，请调整可选位置。")
    return list(unique.values())


def template(group):
    ref = group["attachment"]
    return dict(core=ref["template"],x_sites=atom_variable_count(group) or None,
                atom_choices=group.get("atom_choices"),positions=ref["rule"])


@lru_cache(maxsize=128)
def _check_saved(encoded):
    group = json.loads(encoded)
    main = template(group)
    mol, ends, spec = validate_rule(main, main["positions"])
    row = group["attachment"]["landing"]
    if (len(row)!=len(ends) or len(set(row))!=len(row)
            or any(v not in e.targets for v,e in zip(row,spec.ends))
            or (spec.pairs and row not in spec.pairs)
            or _move(mol,ends,row,atom_variable_count(main)) != group["core"]):
        raise InvalidInput("保存的落点与具体通式不一致，请从主图重新选择位置。")
    return True


def validate_case(group):
    fields = {k:group.get(k) for k in ("core","x_sites","x1","atom_choices","attachment")}
    _check_saved(json.dumps(fields,sort_keys=True))


def rename_template(group,site,label):
    """Mirror a display-only rename on the same port of this group's saved drawing."""
    main = template(group)
    mol = molecule(main["core"])
    draft_attachment_atoms(mol)[site].SetProp("atomLabel",label)
    main["core"] = validated_formula_smiles(mol,atom_variable_count(main))
    ref = group["attachment"]
    ref["template"] = main["core"]
    ref["rule"]["basis"] = _identity(main)
    validate_case(group)

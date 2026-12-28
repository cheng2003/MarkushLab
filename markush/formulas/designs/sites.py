"""Turn confirmed variable annotations into graph constraints without changing the source drawing."""
from markush.errors import InvalidInput
import re
from typing import Literal

from pydantic import Field
from rdkit import Chem, rdBase

from markush.chemistry import (CUSTOM_VAR_LABEL, atom_variable_positions, chain_length_sites, core_site_labels, molecule,
                        validated_formula_smiles, x1_atom)
from markush.contracts import Strict
from markush.chem.sites import checked_atom_sites
from markush.formulas.selection import Choices


def site_type(name, atom):
    for pattern, kind in ((r"[XYZ]\d*", "atom"), (r"L\d*", "link"), (r"环[A-Z]|Cy\d*", "ring"),
                          (r"[nmp]\d*|C\d+-C\d+", "length")):
        if re.fullmatch(pattern, name):
            return kind
    return "multiple" if atom.GetDegree() > 1 else "substituent"


class ResolveSite(Strict):
    port: int = Field(ge=1, strict=True)
    mode: Literal["aromatic", "hetero", "terminal", "length", "rename"]
    label: str = Field("", max_length=12)
    low: int = Field(ge=0, le=20, default=0, strict=True)
    high: int = Field(ge=1, le=20, default=3, strict=True)


class ResolveFormula(Strict):
    core: str = Field(min_length=1, max_length=4000)
    sites: list[ResolveSite] = Field(min_length=1, max_length=24)
    atom_choices: Choices | None = Field(None, max_length=12)


def resolve_sites(body):
    mol = molecule(body.core)
    if not mol or mol.GetNumAtoms() > 500:
        raise InvalidInput("请从载入预览重新指定变量。")
    checked_atom_sites(mol, body.atom_choices)
    labels = core_site_labels(mol)
    sites = {a.GetAtomMapNum():a for a in mol.GetAtoms() if not a.GetAtomicNum()}
    mapped, domains, seen = [], dict(body.atom_choices or {}), set()
    initial_count = len(domains)
    # X numbers are user-facing identities. Internal port order can change when
    # the molecule is serialized or when a drawing starts at a different atom.
    changing = [s.port for s in body.sites if s.mode in ("aromatic", "hetero", "terminal")]
    numbers = range(initial_count + 1, initial_count + len(changing) + 1)
    named = {port: n for n in numbers for port in changing if labels.get(port) == f"X{n}"}
    available = iter(n for n in numbers if n not in named.values())
    for item in sorted(body.sites, key=lambda s:s.port):
        atom = sites.get(item.port)
        if atom is None or item.port in seen:
            raise InvalidInput("变量无效或重复。")
        if item.mode == "rename":
            name = item.label.strip()
            if (not CUSTOM_VAR_LABEL.fullmatch(name) or re.fullmatch(r"[RX]\d+|C\d+-C\d+", name)
                    or name in labels.values() or name in (m["label"] for m in mapped)):
                raise InvalidInput("请输入未使用的变量名，如 Ra、L1 或环A。")
            atom.SetProp("atomLabel",name)
            seen.add(item.port)
            mapped.append(dict(original=labels[item.port],label=name,mode=item.mode))
            continue
        if item.mode == "terminal":
            if not terminal_double_bond(atom):
                raise InvalidInput("末端 O/S 必须通过一条双键连接真实骨架原子。")
        elif atom.GetDegree()!=2 or any(not a.GetAtomicNum() for a in atom.GetNeighbors()):
            raise InvalidInput("请选择互不重复、两端连接真实骨架原子的变量。")
        seen.add(item.port)
        if item.mode == "length":
            if item.low > item.high or atom.IsInRing() or any(b.GetBondType()!=Chem.BondType.SINGLE for b in atom.GetBonds()):
                raise InvalidInput("链长上下限或连接方式无效，只能对非环单键连接段指定数量。")
            name = f"C{item.low}-C{item.high}"
            atom.SetProp("atomLabel", name)
        else:
            if len(domains) >= 12:
                raise InvalidInput("单个通式最多定义 12 个原子位。")
            aromatic = item.mode == "aromatic"
            if aromatic and (not atom.IsInRing() or not all(b.IsInRing() for b in atom.GetBonds())):
                raise InvalidInput("CH/N 仅用于芳香环内位置。")
            if item.mode == "hetero" and any(b.GetBondType()!=Chem.BondType.SINGLE for b in atom.GetBonds()):
                raise InvalidInput("O/S 需要两个单键。")
            if atom.GetIsotope() or atom.GetFormalCharge() or atom.GetChiralTag()!=Chem.ChiralType.CHI_UNSPECIFIED:
                raise InvalidInput("带同位素、电荷或立体标记的位置请手动定义。")
            number = named[item.port] if item.port in named else next(available)
            name = f"X{number}"
            domains[name] = ["CH","N"] if aromatic else ["O","S"]
            atom.SetAtomicNum(6 if aromatic else 8)
            atom.SetNoImplicit(False)
            atom.SetAtomMapNum(number)
            if atom.HasProp("atomLabel"):
                atom.ClearProp("atomLabel")
            if aromatic:
                atom.SetIsAromatic(True)
                for bond in atom.GetBonds():
                    bond.SetBondType(Chem.BondType.AROMATIC)
                    bond.SetIsAromatic(True)
        mapped.append(dict(original=labels[item.port], label=name, mode=item.mode))
    with rdBase.BlockLogs():
        if Chem.SanitizeMol(mol,catchErrors=True):
            raise InvalidInput("指定元素后芳香性或价态不成立，原图未变。")
    result = validated_formula_smiles(mol,len(domains))
    parsed = molecule(result)
    if domains:
        positions = atom_variable_positions(parsed,len(domains),atom_choices=domains)
        for i,atom in positions.items():
            if i > initial_count and domains[f"X{i}"] == ["CH","N"] and not x1_atom(atom):
                raise InvalidInput("指定位置未形成有效的芳香 CH，原图未变。")
    for item in body.sites:
        if item.mode == "rename" and core_site_labels(parsed).get(item.port) != item.label.strip():
            raise InvalidInput("未能保留修改后的位点名称。")
        if item.mode == "length" and chain_length_sites(parsed).get(item.port) != (item.low,item.high,2):
            raise InvalidInput("数量变量未能保持两端连接。")
    return dict(core=result,x_sites=len(domains),atom_choices=domains or None,mapped=mapped)


def terminal_double_bond(atom):
    return (atom.GetDegree() == 1 and atom.GetNeighbors()[0].GetAtomicNum() > 0
            and atom.GetBonds()[0].GetBondType() == Chem.BondType.DOUBLE)

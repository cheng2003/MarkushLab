"""Read-only selection operations on the submitted canvas, never on a saved draft."""
from itertools import count
import re
from typing import Annotated, Literal

from fastapi import Depends
from pydantic import Field
from rdkit import Chem, rdBase

from ..contracts import Strict
from .. import structure_locks
from ..chemistry import (CUSTOM_VAR_LABEL, draft_attachment_atoms, draft_smiles_molecule,
                         parse_chain_length_label, read_molfile_with_custom_labels,
                         serialize_draft_mol, site_display_name, validated_formula_smiles)

Index = Annotated[int, Field(strict=True, ge=0, lt=1000)]
Choices = dict[str, list[Literal["CH", "C", "N", "O", "S"]]]


class StructurePin(Strict):
    core: str = Field(min_length=1, max_length=4000)
    atoms: list[Index] = Field(min_length=1, max_length=1000)
    x_sites: int = Field(0, strict=True, ge=0, le=12)
    atom_choices: Choices | None = Field(None, max_length=12)


class CanvasSelection(Strict):
    molfile: str = Field(min_length=1, max_length=100000)
    atom_count: int = Field(strict=True, ge=2, le=1000)
    # Zero-based atom positions in the complete V3000 block, not Ketcher IDs.
    atoms: list[Index] | None = Field(None, min_length=1, max_length=1000)
    bond: tuple[Index, Index] | None = None
    label: str | None = Field(None, min_length=1, max_length=12)
    merge: bool = Field(False, strict=True)
    pin: bool = Field(False, strict=True)
    atom_choices: Choices | None = Field(None, max_length=12)
    reference: str | None = Field(None, min_length=1, max_length=4000)


def install_selection(api, current):
    @api.post("/api/structure/selection")
    def select_scaffold(body: CanvasSelection, user=Depends(current)):
        try:
            with rdBase.BlockLogs():
                return preview_selection(body)
        except (RuntimeError, OverflowError, IndexError):
            raise ValueError("本机未能核对选区，请确认连接位置和立体标记后重试。") from None


def _zip(left, right, ports):
    """Rejoin just this cut, without interpreting named sites as zip handles."""
    both = Chem.CombineMols(left, right)
    for atom in both.GetAtoms():
        if not atom.GetAtomicNum() and atom.GetAtomMapNum() not in ports:
            atom.SetIntProp("_old_port", atom.GetAtomMapNum())
            atom.SetAtomMapNum(0)
    result = Chem.molzip(both)
    if result is None or Chem.SanitizeMol(result, catchErrors=True):
        raise ValueError("无法按原键型接回选区，请调整切口。")
    for atom in result.GetAtoms():
        if atom.HasProp("_old_port"):
            atom.SetAtomMapNum(atom.GetIntProp("_old_port"))
            atom.ClearProp("_old_port")
    Chem.AssignStereochemistry(result, cleanIt=True, force=True)
    return result


def _split(mol, keep, edges, ports):
    """Cut through the existing molecule so the attachment stereochemistry survives."""
    cut = Chem.FragmentOnBonds(mol, [b.GetIdx() for b in edges],
                               dummyLabels=[(port, port) for port in ports])
    for atom in cut.GetAtoms():
        if atom.GetIdx() >= mol.GetNumAtoms():
            atom.SetAtomMapNum(atom.GetIsotope())
            atom.SetIsotope(0)
    sides = [None, None]
    mapping = []
    fragments = Chem.GetMolFrags(cut, asMols=True, fragsMolAtomMapping=mapping)
    for piece, source in zip(fragments, mapping, strict=True):
        side = 0 if any(i in keep for i in source) else 1
        sides[side] = piece if sides[side] is None else Chem.CombineMols(sides[side], piece)
    return sides


def _check_label(mol, selected, label):
    if (not CUSTOM_VAR_LABEL.fullmatch(label) or re.fullmatch(r"[RX]\d+", label)
            or any(site_display_name(a) == label for a in draft_attachment_atoms(mol).values())):
        raise ValueError("请选择未使用的片段名称，例如 L、L1 或环A。")
    bounds = parse_chain_length_label(label)
    if label.startswith("C") and "-C" in label:
        if not bounds or not bounds[0] <= len(selected) <= bounds[1]:
            raise ValueError("碳链范围须在 0～20 内并包含当前选中碳数。")
        for idx in selected:
            atom = mol.GetAtomWithIdx(idx)
            if (atom.GetAtomicNum() != 6 or atom.GetDegree() > 2 or atom.GetIsotope()
                    or atom.GetFormalCharge() or atom.GetNumRadicalElectrons()
                    or atom.GetChiralTag() or any(b.GetBondType() != Chem.BondType.SINGLE for b in atom.GetBonds())):
                raise ValueError("可变碳链仅支持连续、无支化的普通单键碳链。")
    if label.startswith("环") and not any(set(ring) <= selected for ring in mol.GetRingInfo().AtomRings()):
        raise ValueError("请框选完整的环系后再设置环变量。")


def _merge_sites(mol, selected, sites, edges):
    # Only an explicit merge can consume a site. Never expand a user's selection.
    names = {site: site_display_name(a) for site, a in sorted(sites.items()) if a.GetIdx() in selected}
    if len(names) < 2 or not any(mol.GetAtomWithIdx(i).GetAtomicNum() > 1 for i in selected):
        raise ValueError("请一起框选至少两个编号 R 位和它们相连的骨架原子。")
    if any(not re.fullmatch(r"R[1-9]\d*", name) for name in names.values()):
        raise ValueError("只能合并编号 R 位，请保留已命名的链长、环或其他片段变量。")
    if any(not b.GetBeginAtom().GetAtomicNum() or not b.GetEndAtom().GetAtomicNum() for b in edges):
        raise ValueError("切口不能经过变量。请选全 R 位和它们相连的骨架，并保留其他变量的连接。")
    for idx in selected:
        atom = mol.GetAtomWithIdx(idx)
        if atom.GetAtomicNum() and atom.GetAtomMapNum():
            raise ValueError("选区含骨架 X 位，请保留该位置并调整合并范围。")
        if atom.GetChiralTag() or any(b.GetStereo() for b in atom.GetBonds()):
            raise ValueError("选区含立体标记，请保留立体中心和有构型的双键后再合并。")
    return names


def _contract(fixed, other, ports, label):
    # One or two bonds to the rest of the structure can become one named site.
    if len(Chem.GetMolFrags(other)) != 1 or len(ports) > 2:
        raise ValueError("请框选一个连续片段，选区与母核之间应有一或两条连接键。")
    # Record which new port touches each retained atom. Re-open the contracted
    # drawing below with that same orientation and demand exact reconstruction.
    connections = {}
    for atom in fixed.GetAtoms():
        if not atom.GetAtomicNum() and atom.GetAtomMapNum() in ports:
            idx = atom.GetNeighbors()[0].GetIdx()
            if idx in connections:
                raise ValueError("两端接回同一原子，不能合并为一个片段位。")
            connections[idx] = atom.GetAtomMapNum()
    site = ports[0]
    piece = Chem.RWMol()
    center = piece.AddAtom(Chem.Atom(0))
    for port in ports:
        dummy = Chem.Atom(0)
        dummy.SetAtomMapNum(port)
        piece.AddBond(center, piece.AddAtom(dummy), Chem.BondType.SINGLE)
    for idx, port in connections.items():
        fixed.GetAtomWithIdx(idx).SetIntProp("_connection", port)
    result = _zip(fixed, piece.GetMol(), ports)
    new_site, = [a for a in result.GetAtoms() if not a.GetAtomicNum() and not a.GetAtomMapNum()]
    new_site.SetAtomMapNum(site)
    if label:
        new_site.SetProp("atomLabel", label)
    edges = list(new_site.GetBonds())
    orientation = [b.GetOtherAtom(new_site).GetIntProp("_connection") for b in edges]
    reopened, _ = _split(result, set(range(result.GetNumAtoms())) - {new_site.GetIdx()}, edges, orientation)
    return result, reopened


def _candidate(mol, keep, label, *, merge=False):
    all_atoms = set(range(mol.GetNumAtoms()))
    selected = all_atoms - keep
    if not selected or not keep:
        raise ValueError("请保留部分骨架，并在选区外留出要替换的片段。")
    if not any(mol.GetAtomWithIdx(i).GetAtomicNum() > 1 for i in keep):
        raise ValueError("保留部分至少需要一个真实的骨架原子。")
    edges = [b for b in mol.GetBonds() if (b.GetBeginAtomIdx() in keep) != (b.GetEndAtomIdx() in keep)]
    sites = draft_attachment_atoms(mol)
    merged = _merge_sites(mol, selected, sites, edges) if merge else {}
    if not merge and any(not mol.GetAtomWithIdx(i).GetAtomicNum() or mol.GetAtomWithIdx(i).GetAtomMapNum()
                         for i in selected):
        raise ValueError("该切法会移除现有变量。请把已有变量和相连原子一起保留。")
    if (not edges or len(edges) > 32
            or any(b.GetBondType() != Chem.BondType.SINGLE or
                   not b.GetBeginAtom().GetAtomicNum() or not b.GetEndAtom().GetAtomicNum() for b in edges)):
        raise ValueError("请在真实原子之间的单键处分界，单次最多设置 32 个切口。")
    if not label and any(b.IsInRing() for b in edges):
        raise ValueError("选区切断了环，请保留完整环系。环内碳链长度可在变量设置中调整。")
    reserved = {a.GetAtomMapNum() for a in mol.GetAtoms()}
    names = {site_display_name(a) for a in sites.values()}
    available = (p for p in count(1) if p not in reserved and f"R{p}" not in names)
    ports = [next(available) for _ in edges]
    if ports[-1] > 1000:
        raise ValueError("本次可使用的连接位编号不足。")
    fixed, other = _split(mol, keep, edges, ports)
    if label:
        _check_label(mol, selected, label)
    if label or merge:
        candidate, fixed = _contract(fixed, other, ports, label)
    else:
        if len(Chem.GetMolFrags(fixed)) != 1:
            raise ValueError("请保留一段连续的母核。若要替换中间片段，可框选片段后设置 L。")
        candidate = fixed
    smiles = validated_formula_smiles(candidate)
    roundtrip = draft_smiles_molecule(smiles)
    if (roundtrip is None or serialize_draft_mol(roundtrip) != smiles
            or serialize_draft_mol(_zip(fixed, other, ports)) != serialize_draft_mol(mol)):
        raise ValueError("所选切口未能完整保留原结构或立体信息，请调整选区。")
    option = {"core": smiles, "atoms": sum(mol.GetAtomWithIdx(i).GetAtomicNum() > 1 for i in keep),
              "labels": [label] if label else [f"R{port}" for port in ports]}
    if merge:
        new_name = f"R{ports[0]}"
        expected = {n: site_display_name(a) for n, a in sites.items() if n not in merged}
        expected[ports[0]] = new_name
        actual = {n: site_display_name(a) for n, a in draft_attachment_atoms(roundtrip).items()}
        if actual != expected:
            raise ValueError("合并会改变其他变量，请调整选区。")
        option.update(labels=[new_name], merged=list(merged.values()))
    return option


def preview_selection(body):
    if body.pin and (not body.atoms or body.label or body.bond or body.merge):
        raise ValueError("请仅选择要锁定的骨架区域。")
    if body.merge and (not body.atoms or body.label or body.bond):
        raise ValueError("请单独框选要合并的 R 位和它们相连的骨架。")
    if (body.atoms is None) == (body.bond is None) or (body.bond and body.label):
        raise ValueError("请只选择要保留的原子、待替换的片段或一条切分键。")
    if not re.search(r"V3000\s*$", body.molfile, re.MULTILINE):
        raise ValueError("请使用当前画布的分子结构。")
    # Reject duplicate, reordered or non-sequential IDs before resolving custom labels.
    atom_block = body.molfile.partition("M  V30 BEGIN ATOM")[2].partition("M  V30 END ATOM")[0]
    atom_ids = re.findall(r"^M  V30 (\d+) ", atom_block, re.MULTILINE)
    if atom_ids != [str(i + 1) for i in range(body.atom_count)]:
        raise ValueError("画布原子编号不连续，请重新载入后再选择。")
    mol = read_molfile_with_custom_labels(body.molfile)
    if mol is None or mol.GetNumAtoms() != body.atom_count:
        raise ValueError("无法确定画布原子顺序，请移除显式氢或重新载入原图。")
    if (len(Chem.GetMolFrags(mol)) != 1 or Chem.GetMolSubstanceGroups(mol)
            or any(g.GetGroupType() != Chem.StereoGroupType.STEREO_ABSOLUTE for g in mol.GetStereoGroups())
            or any((a.HasQuery() and a.GetAtomicNum()) or a.GetNumRadicalElectrons() for a in mol.GetAtoms())
            or any(b.HasQuery() for b in mol.GetBonds())):
        raise ValueError("请只在一张连通结构上操作，暂不支持查询键、自由基、缩写组或相对立体组。")
    original = validated_formula_smiles(mol)
    if body.reference:
        reference = draft_smiles_molecule(body.reference)
        if reference is None or serialize_draft_mol(reference) != original:
            raise ValueError("画布与原分子不一致，请重新载入并核对立体信息。")
    chosen = body.bond or body.atoms
    if len(set(chosen)) != len(chosen) or max(chosen) >= body.atom_count:
        raise ValueError("选择的原子不存在或重复，请重新框选。")
    if body.pin:
        # Map through the actual canonical traversal. Never treat Ketcher's
        # V3000 order as the atom order of the subsequently parsed SMILES.
        import json
        Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)
        order = json.loads(mol.GetProp("_smilesAtomOutputOrder"))
        if sorted(order) != list(range(body.atom_count)):
            raise ValueError("选区原子顺序无法核对，请重新载入。")
        pinned = [i for i, atom in enumerate(order) if atom in chosen]
        reference = dict(core=original, atoms=pinned, x_sites=len(body.atom_choices or {}),
                         atom_choices=body.atom_choices or None)
        structure_locks.validate(reference, reference)
        return {"pin": reference}
    if body.atoms:
        keep = set(body.atoms)
        if body.label or body.merge:
            keep = set(range(body.atom_count)) - keep
        return {"original": original, "options": [_candidate(mol, keep, body.label, merge=body.merge)]}

    edge = mol.GetBondBetweenAtoms(*body.bond)
    if not edge or edge.IsInRing() or edge.GetBondType() != Chem.BondType.SINGLE:
        raise ValueError("请点选一条环外单键作为切口，环内位置请改用原子变量。")
    opened = Chem.RWMol(mol)
    opened.RemoveBond(*body.bond)
    possibilities = []
    reason = "所选键没有可保留的母核。"
    for part in Chem.GetMolFrags(opened):
        try:
            item = _candidate(mol, set(part), None)
        except ValueError as exc:
            reason = str(exc)
        else:
            if not any(item["core"] == prior["core"] for prior in possibilities):
                possibilities.append(item)
    if not possibilities:
        raise ValueError(reason)
    return {"original": original, "options": sorted(possibilities, key=lambda item: -item["atoms"])}

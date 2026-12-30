"""Read a single supplied formula, without starting a drawing or a scaffold job."""
from markush.errors import InvalidInput
from base64 import b64encode
from collections import Counter
from pathlib import Path
import re

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from fastapi import HTTPException
from rdkit import Chem, rdBase
from rdkit.Chem.Draw import rdMolDraw2D

from .sites import site_type, terminal_double_bond
from markush.chem.sites import POSITION_IMPORT_HELP, checked_atom_sites
from markush.chemistry import (_svg_ring_labels, ring_labels, draw_variable_labels, core_site_labels, custom_variable_label, draft_smiles_molecule,
                        linked_r_layout, molecule, read_molfile_with_custom_labels,
                        validated_formula_smiles)


SUPERSCRIPTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹ᵃᵇᶜ", "0123456789abc")


def _chemdraw(data, binary):
    labels = []
    if binary:
        if not data.startswith(b"VjCD0") or not Chem.HasChemDrawCDXSupport():
            raise InvalidInput("当前环境无法解析该 CDX，请在 ChemDraw 中另存为 CDXML。")
    else:
        try:
            tree = ElementTree.fromstring(data)
        except (ElementTree.ParseError, DefusedXmlException) as exc:
            raise InvalidInput("CDXML 文件无效或含不支持的外部引用。") from exc
        if tree.tag != "CDXML" or len(tree.findall(".//fragment")) != 1:
            raise InvalidInput("请在 ChemDraw 中展开缩写，只选择一个通式另存为 CDXML。")
        for node in tree.iter("n"):
            if node.get("NodeType") == "VariableAttachment":
                raise InvalidInput(POSITION_IMPORT_HELP)
            nickname = node.get("GenericNickname")
            if node.get("NodeType") in ("GenericNickname", "Nickname") or nickname:
                label = nickname or "".join(node.itertext()).strip()
                if not label:
                    raise InvalidInput("CDXML 中有未命名的变量，请先标注。")
                labels.append(label.translate(SUPERSCRIPTS))
            elif node.get("NodeType", "Element") != "Element":
                raise InvalidInput("含有无法核对的查询节点，请展开后再导入。")
        if any(tree.find(".//"+tag) is not None for tag in ("bracketedgroup", "scheme", "objecttag")):
            raise InvalidInput("文件含重复括号、反应或附加标记，请只导入单一明确的通式。")
    try:
        with rdBase.BlockLogs():
            pieces = Chem.MolsFromCDXML(data)
    except (RuntimeError, ValueError, OverflowError) as exc:
        raise InvalidInput("ChemDraw 结构无法解析，请检查原文件。") from exc
    if len(pieces) != 1:
        raise InvalidInput("请只选择一个完整的 ChemDraw 通式。")
    mol = pieces[0]
    if not binary and (mol.GetNumBonds() != len(tree.findall(".//b")) or
                       mol.GetNumAtoms() != len(tree.findall(".//n"))):
        raise InvalidInput("导入前后的原子或键数量不同，请检查缩写和连接端。")
    return mol, labels


def inspect_formula(filename, data, atom_choices=None, *, reopen=None):
    if not data or len(data) > 1024 * 1024:
        raise HTTPException(413, "请选择非空、大小不超过 1 MB 的结构文件。")
    ext = Path(filename).suffix.lower()
    notes, labels = [], []
    if ext in (".cdxml", ".cdx"):
        mol, labels = _chemdraw(data, ext == ".cdx")
        notes.append("请与 ChemDraw 原图逐一核对标签、连接端和立体键。页面文字和括号注释不参与匹配。")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InvalidInput("无法读取文本，请选择 UTF-8 编码的文件。") from exc
        if ext == ".mol":
            if text.count("M  END") != 1 or "$$$$" in text:
                raise InvalidInput("请选择只包含一张结构的 MOL 文件。")
            mol = read_molfile_with_custom_labels(text)
            notes.append("MOL 可能只保存了连接端号。请核对原图的自定义名称、连接顺序和手性。")
        elif ext in (".smi", ".txt", ".smiles"):
            if len(text.strip().splitlines()) != 1:
                raise InvalidInput("请只输入一行通式 SMILES。")
            # Convert only a displayed variable suffix, never isotope or charge notation.
            text = re.sub(r"\[(?:R|L|X|Y|Z)[⁰¹²³⁴⁵⁶⁷⁸⁹ᵃᵇᶜ]+\]",
                          lambda m: m[0].translate(SUPERSCRIPTS), text)
            mol = draft_smiles_molecule(text.strip())
        else:
            raise HTTPException(415, "支持 CDX、CDXML、MOL 和单行 SMILES。")
    if not mol or not mol.GetNumAtoms() or mol.GetNumAtoms() > 500:
        raise InvalidInput("无法完整读取通式，请检查结构与变量。单张图最多 500 个原子。")
    if any(b.HasProp("_MolFileBondEndPts") for b in mol.GetBonds()):
        raise InvalidInput(POSITION_IMPORT_HELP)
    if mol.GetStereoGroups() or Chem.GetMolSubstanceGroups(mol):
        raise InvalidInput("含增强立体组或结构括号，暂不能无损解析，请在画布中核对。")
    if any(b.HasQuery() for b in mol.GetBonds()):
        raise InvalidInput("暂不支持查询键，请在画布中明确连接关系。")
    if len(Chem.GetMolFrags(mol)) != 1:
        if ext not in (".smi", ".txt", ".smiles"):
            raise InvalidInput("请只选择一张完整通式。分段骨架请用带连接端的单行 SMILES 输入。")
        # validated_formula_smiles enforces the existing two-component R-port rule.
        notes.append("这是分段骨架。请核对两部分是否通过同组片段连接，不能将两张独立通式合并匹配。")
    used = {a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum()}
    # Reserve displayed R numbers before assigning unnamed ports, even when Ra precedes R1.
    used.update(int(m[1]) for a in mol.GetAtoms() if not a.GetAtomicNum() and a.HasProp("atomLabel")
                and (m := re.fullmatch(r"R([1-9]\d{0,8})", a.GetProp("atomLabel").translate(SUPERSCRIPTS))))
    free = (i for i in range(1, 1000) if i not in used)
    ignored = {}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum():
            if atom.HasQuery() or any(atom.HasProp(key) for key in ("molFileAlias", "atomLabel")):
                raise InvalidInput("检测到无法确认为普通原子的标签，请在画布上指定变量。")
            if atom.GetAtomMapNum() and not atom_choices:
                ignored[atom.GetIdx()] = atom.GetAtomMapNum()
                atom.SetAtomMapNum(0)
            continue
        if atom.HasProp("atomLabel"):
            label = atom.GetProp("atomLabel").translate(SUPERSCRIPTS)
            atom.SetProp("atomLabel", label)
            if not atom.GetAtomMapNum() and (match := re.fullmatch(r"R([1-9]\d{0,8})", label)):
                atom.SetAtomMapNum(int(match[1]))
                used.add(int(match[1]))
        if atom.HasProp("molFileAlias") and not atom.HasProp("atomLabel"):
            raise InvalidInput("MOL 中的变量别名未能保留，请检查标签后重新导入。")
        label = custom_variable_label(atom)
        if atom.HasProp("atomLabel") and not label and atom.GetProp("atomLabel") not in ("*", "dummyLabel"):
            raise InvalidInput("存在无法识别的变量标签，请改名后再载入。")
        if not atom.GetAtomMapNum():
            if not label:
                raise InvalidInput("存在未编号的连接端，请在原图中标注 R 位。")
            atom.SetAtomMapNum(next(free))
        if label == f"R{atom.GetAtomMapNum()}":
            atom.ClearProp("atomLabel")
        elif re.fullmatch(r"R\d+", label):
            raise InvalidInput("R 标签与连接端编号冲突，请检查原图。")
    if ignored:
        notes.append(f"检测到 {len(ignored)} 个普通原子映射号，尚未设为 X 位。若这些位置可变，请填写 X 位取值后重新识别。")
    checked_atom_sites(mol, atom_choices)
    count = len(atom_choices or {})
    core = validated_formula_smiles(mol, count)
    if reopen is not None and ignored:
        # The matching core deliberately drops ordinary atom maps. A reopened
        # intake must still let the user turn those numbers into X sites.
        original = Chem.Mol(mol)
        for index, number in ignored.items():
            original.GetAtomWithIdx(index).SetAtomMapNum(number)
        from markush.chem.sites import serialize_draft_mol
        reopen["text"] = serialize_draft_mol(original)
    parsed = molecule(core)
    names = core_site_labels(parsed)
    if not names and not count:
        if ignored:
            raise InvalidInput("只有普通原子映射号。若这些位置为 X，请在高级设置中填写取值后重新识别。")
        raise InvalidInput("未识别出取代位。请检查原图中的标签，或在画布上添加 R 位。")
    if names != core_site_labels(mol) or (labels and Counter(labels) != Counter(names.values())):
        raise InvalidInput("转换前后变量标签不一致，请核对原图后重试。")
    if Chem.MolToSmiles(mol, isomericSmiles=True) != Chem.MolToSmiles(parsed, isomericSmiles=True):
        raise InvalidInput("通式在转换后发生连接或立体信息变化。请重新检查原图。")
    linked = linked_r_layout(parsed)
    drawer = rdMolDraw2D.MolDraw2DSVG(680, 350)
    drawer.drawOptions().padding = .14
    # On the confirmation diagram only, label the source atoms before any
    # canonical reordering. These notes never enter the matching structure.
    diagram = Chem.Mol(mol) if ignored else parsed
    draw_variable_labels(diagram, drawer.drawOptions(), x_sites=count)
    for index, number in ignored.items():
        atom = diagram.GetAtomWithIdx(index)
        note = atom.GetProp("atomNote") + " " if atom.HasProp("atomNote") else ""
        atom.SetProp("atomNote", note + f":{number}")
    drawer.DrawMolecule(diagram)
    drawer.FinishDrawing()
    svg = _svg_ring_labels(drawer.GetDrawingText(), ring_labels(diagram))
    sites = []
    for atom in diagram.GetAtoms():
        if atom.GetAtomicNum():
            continue
        port = atom.GetAtomMapNum()
        pos = drawer.GetDrawCoords(atom.GetIdx())
        neighbors = [names[a.GetAtomMapNum()] for a in atom.GetNeighbors() if not a.GetAtomicNum()]
        sites.append(dict(x=round(pos.x/6.8,2), y=round(pos.y/3.5,2), neighbors=neighbors, label=names[port], port=port, index=atom.GetIdx(), bonds=atom.GetDegree(),
                          linked=f"R{port}" in linked, kind=site_type(names[port],atom),
                          ring=atom.IsInRing(), terminal=terminal_double_bond(atom),
                          two_singles=atom.GetDegree()==2 and all(b.GetBondType()==Chem.BondType.SINGLE for b in atom.GetBonds()),
                          configurable=terminal_double_bond(atom) or (atom.GetDegree()==2 and
                          all(a.GetAtomicNum() for a in atom.GetNeighbors()))))
    if any(not re.fullmatch(r"R\d+", site["label"]) for site in sites):
        notes.append("未指定含义的自定义标签保留为片段。请核对原子类型、环系和重复次数。")
    stereo = Chem.FindPotentialStereo(parsed)
    unspecified = sum(item.specified == Chem.StereoSpecified.Unspecified for item in stereo)
    if unspecified:
        notes.append(f"有 {unspecified} 处立体信息未指定，请对照原图。")
    return dict(core=core, sites=sites, x_sites=count, atom_choices=atom_choices or None,
                ignored_maps=list(ignored.values()), warnings=notes, stereo=len(stereo), unspecified=unspecified,
                diagram=b64encode(svg.encode()).decode("ascii"))

import csv
import io
import json
import logging
import re
import time
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations, count, product
from math import atan2, cos, hypot, pi, prod, sin

from .term_semantics import (CH_SITE, CandidateSearchLimit, ChemicalExclusion, ReconstructionUncertain, absent_site, remove_vacant,
                             validate_ch_sites)

from rdkit import Chem, rdBase
from rdkit.Chem import rdCoordGen, rdDepictor
from rdkit.Chem import rdFMCS, rdRGroupDecomposition as rgd
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Chem.Scaffolds import MurckoScaffold
from rdkit.Geometry import Point2D

MAX_ROWS = 1000
MOLECULE_ID_HEADERS = ("no.", "id", "编号", "no", "分子编号")
MAX_COMBINATIONS = 50_000
MAX_CROSS_SERIES_TRIALS = 8
MAX_ATOM_VARIABLE_TRIALS = 4
MAX_BRANCH_TRIALS = 12
MAX_REFINEMENT_SEEDS = 12
MAX_BONDS_FOR_TWO_CUTS = 24
MAX_BRIDGE_TRIALS = 8
MAX_OPTIONAL_SITE_TRIALS = 8
PROBE_ISOTOPES = (65000, 65001)  # Alignment markers; never written to a draft.
ATOM_VALUES = {"CH": 6, "N": 7}
ELEMENT_VALUES = {**ATOM_VALUES, "C": 6, "O": 8, "S": 16}
ATOM_VARIABLE = re.compile(r"^X(\d+)=(.*)$")
LINKED_R_VALUE = re.compile(r"^(R[1-9][0-9]*)=(.+)$")
DUMMY_ATOM = Chem.MolFromSmarts("[#0]")
POLAR_ATOM = Chem.MolFromSmarts("[#7,#8,#15,#16]")
ABLATION_PASSES = ("optional_site_candidates", "refine_weak_ring_groups", "add_variable_branch", "keep_distinct_aryl_structures")
PROPOSAL_PASSES = ("bridge_candidates", *ABLATION_PASSES, "compact_verified_layouts", "absorb_fixed_structures")
log = logging.getLogger(__name__)


def molecule(smiles):
    params = Chem.SmilesParserParams()
    params.parseName = False
    with rdBase.BlockLogs():
        return Chem.MolFromSmiles(smiles, params) if smiles else None


def identity(mol):
    mol = Chem.Mol(mol)
    for atom in mol.GetAtoms():
        atom.SetAtomMapNum(0)
    mol = Chem.RemoveHs(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)


def import_csv(data, *, retain_unspecified=False):
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), strict=True)
        headers = {key.strip().casefold(): key for key in (reader.fieldnames or [])}
        id_key = next((headers[x] for x in MOLECULE_ID_HEADERS if x in headers), None)
        if id_key is None or "smiles" not in headers:
            raise ValueError("CSV 表头需包含 no.（或 id / 编号）和 SMILES。")
        def rows():
            for row in reader:
                if None in row:
                    raise ValueError(f"第 {reader.line_num} 行存在多余列，请检查引号和分隔符。")
                yield reader.line_num, row.get(id_key) or "", row.get(headers["smiles"]) or ""

        return validate_molecule_rows(rows(), source="CSV", retain_unspecified=retain_unspecified)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("请使用 UTF-8 编码的标准 CSV。") from exc


def validate_molecule_rows(rows, *, source, retain_unspecified):
    records = []
    for line, number, raw in rows:
        if len(records) >= MAX_ROWS:
            raise ValueError(f"单批最多 {MAX_ROWS} 行。")
        number, raw = number.strip(), raw.strip()
        if len(number) > 100 or len(raw) > 4000:
            raise ValueError(f"第 {line} 行编号或结构超长。")
        mol = molecule(raw)
        problems = []
        if not number:
            problems.append("missing_id")
        if not raw:
            problems.append("blank_smiles")
        elif not mol or not mol.GetNumAtoms():
            problems.append("invalid_smiles")
        else:
            if len(Chem.GetMolFrags(mol)) > 1:
                problems.append("multiple_components")
            if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
                problems.append("query_atom_in_input")
            if mol.GetStereoGroups():
                problems.append("enhanced_stereo")
            if any(s.specified == Chem.StereoSpecified.Unspecified for s in Chem.FindPotentialStereo(mol)):
                problems.append("unspecified_stereo")
        records.append({"id": number, "line": line, "raw": raw,
                        "key": identity(mol) if mol else None, "problems": problems})
    if not records:
        raise ValueError(f"{source} 中没有分子。")
    counts = Counter(row["id"] for row in records)
    for row in records:
        if counts[row["id"]] > 1:
            row["problems"].append("duplicate_id")
        if retain_unspecified and "unspecified_stereo" in row["problems"]:
            row["problems"].remove("unspecified_stereo")
            row["warnings"] = ["unspecified_stereo"]
    return records


def labels(mol, core=False):
    counts = Counter()
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        site = atom.GetAtomMapNum()
        if site < 1:
            raise ValueError("连接原子缺少 R 位编号，例如 R3 对应 [*:3]。")
        if atom.GetDegree() != 1:
            raise ValueError(f"R{site} 的连接尚未定义为可回拼的片段。请明确变量的联合结构和接回位置。")
        if core and atom.GetNeighbors()[0].GetAtomicNum() == 0:
            raise ValueError(f"R{site} 直接连接另一个变量。请明确它们的联合结构及与骨架的连接位置。")
        counts[site] += 1
    return counts


def attachment_bond_types(mol):
    return {atom.GetAtomMapNum(): atom.GetBonds()[0].GetBondType()
            for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0}


FULLWIDTH_SMILES = str.maketrans("（）［］：＊＝＃｜　", "()[]:*=#| ")
RING_LABEL = r"环[A-Z]"
CUSTOM_VAR_LABEL = re.compile(rf"(?:[A-Za-z][A-Za-z0-9'_-]{{0,11}}|{RING_LABEL})")
CHAIN_LENGTH_LABEL = re.compile(r"^C(0|[1-9]\d?)-C([1-9]\d?)$")
CUSTOM_SITE_AAM_OFFSET = 1000
ELEMENT_SYMBOLS = frozenset(Chem.GetPeriodicTable().GetElementSymbol(z) for z in range(1, 119))
CUSTOM_BRACKET_VAR = re.compile(
    r"\[(" + RING_LABEL + r"|R[1-9]\d*[a-zA-Z][A-Za-z0-9']*|R(?!(?:e|h|u|n|f|g)\])[a-z][a-z0-9']*|[XYZLQ]\d*|[nmp][1-9]\d{0,7}|m|[AB][1-9]\d*|Ar\d*|Het\d*|Cy\d*|C(?:0|[1-9]\d?)-C[1-9]\d?)\]"
)
CUSTOM_CX_LABEL = re.compile(r"_?(" + CUSTOM_VAR_LABEL.pattern + ")")


def parse_chain_length_label(label):
    if not label:
        return None
    match = CHAIN_LENGTH_LABEL.fullmatch(label.strip())
    if not match:
        return None
    low, high = int(match[1]), int(match[2])
    if low > high or high < 1 or high > 20:
        return None
    return low, high


def chain_length_sites(mol):
    """Return {site_num: (low, high, degree)} for C<min>-C<max> carbon chain length variables."""
    if not mol:
        return {}
    result = {}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() != 0 or not atom.GetAtomMapNum():
            continue
        bounds = parse_chain_length_label(custom_variable_label(atom))
        if not bounds:
            continue
        degree = atom.GetDegree()
        if degree not in (1, 2):
            continue
        if not all(bond.GetBondType() == Chem.BondType.SINGLE for bond in atom.GetBonds()):
            continue
        result[atom.GetAtomMapNum()] = (*bounds, degree)
    return result
V3000_ATOM_LINE = re.compile(r'^(M  V30 )(\d+) ("[^"]+"|\S+)(\s+.*)$')


def custom_variable_label(atom):
    if atom.GetAtomicNum() == 0 and atom.HasProp("atomLabel"):
        raw = atom.GetProp("atomLabel").strip()
        if raw.startswith("_"):
            raw = raw[1:]
        if CUSTOM_VAR_LABEL.fullmatch(raw):
            return raw
        if not raw.isascii():
            raise ValueError("中文位点名只支持环A至环Z，请检查变量名。")
    return ""


def site_display_name(atom):
    return custom_variable_label(atom) or f"R{atom.GetAtomMapNum()}"


def core_site_labels(core_or_smiles):
    mol = molecule(core_or_smiles) if isinstance(core_or_smiles, str) else core_or_smiles
    if mol is None:
        return {}
    return {
        atom.GetAtomMapNum(): site_display_name(atom)
        for atom in mol.GetAtoms()
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() > 0
    }


def serialize_draft_mol(mol):
    cleaned = Chem.Mol(mol)
    has_custom = False
    for atom in cleaned.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.HasProp("atomLabel"):
            label = custom_variable_label(atom)
            site = atom.GetAtomMapNum()
            if not label or (site > 0 and label == f"R{site}"):
                atom.ClearProp("atomLabel")
            else:
                atom.SetProp("atomLabel", label)
                has_custom = True
    if has_custom:
        return Chem.MolToCXSmiles(cleaned, Chem.SmilesWriteParams(), Chem.CXSmilesFields.CX_ATOM_LABELS)
    return Chem.MolToSmiles(cleaned, isomericSmiles=True, canonical=True)


def read_molfile_with_custom_labels(molfile, *, original_isotopes=None, auto_number=True):
    """Parse V3000/V2000 molfiles preserving R-groups, custom variable labels, and encoded site ports."""
    if re.search(r"\bRGROUPS=\(\s*(?:[2-9]|[1-9]\d+)\s", molfile):
        raise ValueError("同一个连接位置只能指定一个 R 编号。请把相连的变量画成不同的 R 位。")
    lines = molfile.splitlines()
    header = next((index for index, line in enumerate(lines[:4]) if "V3000" in line or "V2000" in line), -1)
    if header < 0:
        return None
    normalized_lines = [""] * (3 - header) + lines
    v3000_custom = {}
    in_atom_block = False
    rewritten = []
    for line in normalized_lines:
        stripped = line.strip()
        if stripped == "M  V30 BEGIN ATOM":
            in_atom_block = True
            rewritten.append(line)
            continue
        if stripped == "M  V30 END ATOM":
            in_atom_block = False
            rewritten.append(line)
            continue
        if in_atom_block and (match := V3000_ATOM_LINE.match(line)):
            prefix, idx_str, token, rest = match.groups()
            if not token.isascii() and not re.fullmatch(RING_LABEL, token.strip('"')):
                raise ValueError("中文位点名只支持环A至环Z，请检查变量名。")
            custom = None
            if token.startswith('"') and token.endswith('"'):
                inner = token[1:-1].strip()
                if inner and not inner.startswith("[") and not inner.upper().startswith("NOT"):
                    if CUSTOM_VAR_LABEL.fullmatch(inner):
                        custom = inner
            elif (token not in ("*", "R", "R#", "A", "Q", "L", "LP")
                  and not token.startswith("[")
                  and not token.upper().startswith("NOT")
                  and token not in ELEMENT_SYMBOLS
                  and CUSTOM_VAR_LABEL.fullmatch(token)):
                custom = token
            if custom is not None:
                v3000_custom[int(idx_str)] = custom
                rewritten.append(f"{prefix}{idx_str} *{rest}")
                continue
        rewritten.append(line)

    with rdBase.BlockLogs():
        mol = Chem.MolFromMolBlock("\n".join(rewritten) + "\n")
    if mol is None or not mol.GetNumAtoms():
        return None

    isotopes = original_isotopes or {}
    for atom in mol.GetAtoms():
        one_based = atom.GetIdx() + 1
        if one_based in v3000_custom:
            atom.SetProp("atomLabel", v3000_custom[one_based])
        elif atom.GetAtomicNum() == 0 and atom.HasProp("molFileAlias"):
            alias = atom.GetProp("molFileAlias").strip()
            if CUSTOM_VAR_LABEL.fullmatch(alias):
                atom.SetProp("atomLabel", alias)
        if atom.GetAtomicNum() == 0 and (r_label := Chem.GetAtomRLabel(atom)):
            if atom.GetAtomMapNum() not in (0, r_label):
                raise ValueError("请保留原有的 R 位编号。")
            atom.SetAtomMapNum(r_label)
            if atom.GetIsotope() == r_label:
                atom.SetIsotope(isotopes.get(r_label, 0))
        elif atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() > CUSTOM_SITE_AAM_OFFSET:
            site = atom.GetAtomMapNum() - CUSTOM_SITE_AAM_OFFSET
            atom.SetAtomMapNum(site)
            if atom.GetIsotope() == site:
                atom.SetIsotope(isotopes.get(site, 0))

    # If a newly added custom variable is literally "R<n>" with no assigned port yet, honor port <n> when unused.
    used_ports = {atom.GetAtomMapNum() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() > 0}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() == 0 and (label := custom_variable_label(atom)):
            if match := re.fullmatch(r"R([1-9]\d*)", label):
                number = int(match[1])
                if number not in used_ports and number <= 2_147_483_647:
                    atom.SetAtomMapNum(number)
                    atom.ClearProp("atomLabel")
                    used_ports.add(number)

    if auto_number:
        next_port = 1
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() == 0 and custom_variable_label(atom):
                while next_port in used_ports:
                    next_port += 1
                atom.SetAtomMapNum(next_port)
                used_ports.add(next_port)
    return mol


def draft_smiles_molecule(text, *, auto_number=True):
    """Read Markush SMILES from RDKit, ChemDraw, Ketcher, or hand-typed R/wildcard notations."""
    if not text or len(text) > 4000:
        return None
    cleaned = text.strip().translate(FULLWIDTH_SMILES)
    smiles_part, separator, annotations = cleaned.partition("|")
    smiles = re.sub(r"\s+", "", smiles_part)
    if not smiles:
        return None

    # 1. Preserve custom bracketed Markush labels like [X1], [Y1], [Z], [R1a] first.
    # A pasted SMILES can contain arbitrary atom maps. Temporary markers must
    # never alias a real port (including R numbers supplied outside brackets).
    custom_tokens = {}
    occupied = {int(number) for number in re.findall(r"[0-9]+", smiles)}
    markers = (n for n in count(900001) if n not in occupied)

    def replace_custom(match):
        marker = next(markers)
        custom_tokens[marker] = match[1]
        return f"[*:{marker}]"

    smiles = CUSTOM_BRACKET_VAR.sub(replace_custom, smiles)

    # Bracketed atom tokens are atomic. Outside them, uppercase R followed by a
    # number is a site even when it immediately follows another atom (e.g. CCR1).
    def replace_r_site(match):
        token = match[0]
        if token == "[R]":
            return "[*]"
        site = re.fullmatch(r"R([1-9][0-9]*)", token.strip("[]"))
        return f"[*:{site[1]}]" if site else token

    smiles = re.sub(r"\[[^\[\]]*\]|R[1-9][0-9]*", replace_r_site, smiles)

    rebuilt_input = f"{smiles} |{annotations}" if separator else smiles
    mol = molecule(rebuilt_input)
    if mol is None:
        return None

    # Restore custom bracketed variable labels.
    if custom_tokens:
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() in custom_tokens:
                label = custom_tokens[atom.GetAtomMapNum()]
                if atom.HasProp("atomLabel") and atom.GetProp("atomLabel").removeprefix("_") != label:
                    raise ValueError("同一变量位置有两个不同的名称，请核对 SMILES 和附加标签。")
                atom.SetAtomMapNum(0)
                atom.SetProp("atomLabel", label)

    # Map ChemDraw/RDKit isotope-style dummy attachments ([1*], [2*]) when no map num is set.
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0 and not atom.GetAtomMapNum() and 1 <= atom.GetIsotope() <= 999:
            atom.SetAtomMapNum(atom.GetIsotope())
            atom.SetIsotope(0)

    # Read CXSMILES / drawing labels on dummy atoms (_R1, R1, R1a, X1, Y, etc.).
    for atom in mol.GetAtoms():
        if not atom.HasProp("atomLabel"):
            continue
        raw_label = atom.GetProp("atomLabel").strip()
        if atom.GetAtomicNum():
            if not raw_label.isascii():
                raise ValueError("环变量名只能标在通式中的变量位置，不能替换真实元素。")
            continue
        if match := re.fullmatch(r"_?R([1-9]\d*)", raw_label):
            number = int(match[1])
            if number > 2_147_483_647:
                raise ValueError("R 位编号过大。")
            if atom.GetAtomMapNum() == 0:
                atom.SetAtomMapNum(number)
                atom.ClearProp("atomLabel")
            elif atom.GetAtomMapNum() == number:
                atom.ClearProp("atomLabel")
            else:
                # Allow renaming an existing numbered port to another R<n> display label
                # (e.g. [*:6] displayed as R5) so existing assignments on port 6 stay intact.
                atom.SetProp("atomLabel", f"R{number}")
        elif match := CUSTOM_CX_LABEL.fullmatch(raw_label):
            atom.SetProp("atomLabel", match[1])

    # Auto-number any remaining unnumbered dummy atoms (*, [*], or custom-labeled dummies).
    if auto_number:
        used = {atom.GetAtomMapNum() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() > 0}
        next_number = 1
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0 and not atom.GetAtomMapNum():
                while next_number in used:
                    next_number += 1
                atom.SetAtomMapNum(next_number)
                used.add(next_number)
    return mol


def normalize_markush_smiles(text):
    """Parse any supported Markush SMILES input into canonical mapped SMILES for RDKit operations."""
    mol = draft_smiles_molecule(text, auto_number=True)
    if mol is None or not mol.GetNumAtoms():
        raise ValueError("无法解析通式 SMILES。请检查括号配对、环编号与键型；R 位可写作 [*:1]、[R1]、R1、* 或直接粘贴 ChemDraw SMILES。")
    return serialize_draft_mol(mol)


def draft_attachment_atoms(mol):
    sites = {}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        site = atom.GetAtomMapNum()
        if site < 1:
            raise ValueError("请给每个连接原子指定 R 位编号，例如 R3 对应 [*:3]。")
        if site in sites:
            raise ValueError(f"R{site} 重复出现。当前通式中每个 R 编号只能对应一个位置。")
        if not atom.GetDegree():
            raise ValueError(f"R{site} 尚未连接到结构上。")
        sites[site] = atom
    return sites


def _validate_draft_site_names(sites, x_sites=0):
    names = set()
    reserved_x = {f"X{i}" for i in range(1, x_sites + 1)}
    for atom in sites.values():
        name = site_display_name(atom)
        if name in reserved_x:
            raise ValueError(f"变量 {name} 与通式中的原子变量 {name} 重复，请改用其他变量名（例如 X{x_sites + 1}、Y1、Ra）。")
        if name in names:
            raise ValueError(f"变量 {name} 重复出现。当前通式中每个变量名只能对应一个位置。")
        names.add(name)


def draft_formula_molfile_to_smiles(molfile):
    mol = read_molfile_with_custom_labels(molfile)
    if mol is None:
        raise ValueError("请绘制有效的通式，检查原子、连接键和变量位置。")
    return validated_formula_smiles(mol)


def validated_formula_smiles(mol, x_sites=0):
    validate_core_components(mol)
    _validate_draft_site_names(draft_attachment_atoms(mol), x_sites)
    smiles = serialize_draft_mol(mol)
    if len(smiles) > 4000:
        raise ValueError("通式超出 SMILES 长度限制。")
    return smiles


def linked_r_layout(core):
    """Identify the numbered attachment ends for each R symbol with explicit links."""
    linked = {atom.GetIdx() for atom in core.GetAtoms() if atom.GetAtomicNum() == 0
              and (atom.GetDegree() > 1 or any(neighbor.GetAtomicNum() == 0 for neighbor in atom.GetNeighbors()))}
    if not linked:
        return {}
    draft_attachment_atoms(core)
    if not any(atom.GetAtomicNum() for atom in core.GetAtoms()):
        raise ValueError("相连 R 位的通式须包含接回的骨架原子。")
    reserved = {atom.GetAtomMapNum() for atom in core.GetAtoms()}
    unused = (number for number in count(1) if number not in reserved)
    layout = defaultdict(list)
    for bond in core.GetBonds():
        ends = (bond.GetBeginAtom(), bond.GetEndAtom())
        variables = [atom for atom in ends if atom.GetIdx() in linked]
        if not variables:
            continue
        variable = variables[0]
        # Keep the original R number for a sole connection back to the scaffold.
        external = len(variables) == 1 and sum(a.GetAtomicNum() != 0 for a in variable.GetNeighbors()) == 1
        port = variable.GetAtomMapNum() if external else next(unused)
        for variable in variables:
            other = bond.GetOtherAtom(variable)
            layout[f"R{variable.GetAtomMapNum()}"].append({
                "port": port, "bond_index": bond.GetIdx(), "bond_type": str(bond.GetBondType()),
                "target": f"R{other.GetAtomMapNum()}" if not other.GetAtomicNum() else "骨架",
                "atom_index": other.GetIdx() if other.GetAtomicNum() else None,
            })
    return dict(sorted(layout.items(), key=lambda item: int(item[0][1:])))


def linked_scaffold_notes(core):
    try:
        layout = linked_r_layout(core)
    except ValueError:
        return {}
    notes = defaultdict(list)
    for ports in layout.values():
        anchors = [port for port in ports if port["atom_index"] is not None]
        if len(anchors) > 1:
            for anchor in anchors:
                notes[anchor["atom_index"]].append(str(anchor["port"]))
    return {index: ",".join(numbers) for index, numbers in notes.items()}


def split_linked_r_values(parts):
    values, remaining = {}, []
    for part in parts:
        if match := LINKED_R_VALUE.fullmatch(part):
            site, value = match.groups()
            if site in values:
                raise ValueError(f"同一整组组合中重复定义 {site}。")
            values[site] = value
        else:
            remaining.append(part)
    return values, remaining


def linked_r_outer_bonds(core, layout):
    return {atom.GetAtomMapNum(): str(atom.GetBonds()[0].GetBondType()) for atom in core.GetAtoms()
            if not atom.GetAtomicNum() and atom.GetDegree() == 1 and f"R{atom.GetAtomMapNum()}" not in layout}


DIRECT_BONDS = {Chem.BondType.SINGLE: "单键", Chem.BondType.DOUBLE: "双键", Chem.BondType.TRIPLE: "三键"}


def direct_bond_type(fragment):
    if (fragment.GetNumAtoms() == 2 and fragment.GetNumBonds() == 1
            and all(not atom.GetAtomicNum() for atom in fragment.GetAtoms())):
        order = fragment.GetBondWithIdx(0).GetBondType()
        if order in DIRECT_BONDS:
            return order
    return None


class LinkedValueMismatch(ValueError):
    """A proposed cut violates the declared port schema, not an engine failure."""


def validate_linked_r_values(layout, values, outer_bonds):
    if missing := layout.keys() - values.keys():
        raise LinkedValueMismatch(f"请定义 {'、'.join(sorted(missing))} 的取值和连接端点。")
    if extra := values.keys() - layout.keys():
        raise LinkedValueMismatch(f"通式没有 {'、'.join(sorted(extra))} 的相连变量。")
    fragments = {}
    for site, ports in layout.items():
        fragment = molecule(values[site])
        if not fragment or len(Chem.GetMolFrags(fragment)) != 1:
            raise LinkedValueMismatch(f"{site} 的取值须为一个有效的连续片段。")
        expected = {entry["port"]: entry["bond_type"] for entry in ports}
        atoms = draft_attachment_atoms(fragment)
        if expected.keys() - atoms.keys() or any(atom.GetDegree() != 1 for atom in atoms.values()):
            names = "、".join(f"[*:{port}]" for port in expected)
            raise LinkedValueMismatch(f"{site} 的片段须各有一个 {names} 连接端点。")
        if direct_bond_type(fragment) in (Chem.BondType.DOUBLE, Chem.BondType.TRIPLE):
            # A direct bond is the entire value between two fixed scaffold
            # atoms. Never overwrite a prescribed multiple bond or a chain join.
            if (len(ports) != 2 or any(p["atom_index"] is None or p["bond_type"] != "SINGLE" for p in ports)):
                raise LinkedValueMismatch(f"{site} 的可变键需连接两个固定骨架原子，且不得改写预设键型。")
            fragments[site] = fragment
            continue
        for port, atom in atoms.items():
            bond = expected.get(port, outer_bonds.get(port))
            if bond is None:
                raise LinkedValueMismatch(f"{site} 的 [*:{port}] 端点在通式中没有对应连接。")
            if str(atom.GetBonds()[0].GetBondType()) != bond:
                raise LinkedValueMismatch(f"{site} 的 [*:{port}] 端点键型与通式不一致。")
        fragments[site] = fragment
    return fragments


def cut_linked_r_sites(core, layout, *, vacant=(), atom_choices=None):
    cuts = {entry["bond_index"]: entry["port"] for ports in layout.values() for entry in ports}
    # Cutting the existing bonds preserves stereochemistry around the scaffold atoms.
    scaffold = Chem.RWMol(Chem.FragmentOnBonds(core, list(cuts), dummyLabels=[(port, port) for port in cuts.values()]))
    linked_sites = {int(site[1:]) for site in layout}
    remove = set()
    for atom in core.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() in linked_sites:
            index = atom.GetIdx()
            remove.add(index)
            remove.update(neighbor.GetIdx() for neighbor in scaffold.GetAtomWithIdx(index).GetNeighbors())
    for atom in scaffold.GetAtoms():
        if atom.GetIdx() >= core.GetNumAtoms() and atom.GetIdx() not in remove:
            atom.SetAtomMapNum(atom.GetIsotope())
            atom.SetIsotope(0)
    for index in sorted(remove, reverse=True):
        scaffold.RemoveAtom(index)
    # Use the original bond indices for the cuts. Then remove only explicitly
    # absent, validated aromatic-N positions before testing the intermediate
    # scaffold: neutral aromatic N cannot retain a temporary third bond.
    result = remove_vacant(scaffold.GetMol(), vacant, atom_choices)
    with rdBase.BlockLogs():
        if Chem.SanitizeMol(result, catchErrors=True):
            raise ValueError("相连 R 位切分后无法保留有效的骨架连接。")
    return result


def validate_draft_structure(original, replacement, *, core=False, x_sites=0, atom_choices=None,
                             replacement_format="smiles", allow_drop_x=False):
    """Keep existing attachment references and allow drawings with variable definitions pending."""
    before = molecule(original)
    if replacement_format == "molfile":
        original_isotopes = ({atom.GetAtomMapNum(): atom.GetIsotope()
                              for atom in before.GetAtoms() if atom.GetAtomicNum() == 0}
                             if before else {})
        after = read_molfile_with_custom_labels(replacement, original_isotopes=original_isotopes, auto_number=core)
    else:
        after = draft_smiles_molecule(replacement, auto_number=core)
    if not before or not after or not after.GetNumAtoms():
        raise ValueError("请绘制有效的结构。")
    effective_x_sites = x_sites
    if core:
        validate_core_components(after)
        mapped = [a.GetAtomMapNum() for a in after.GetAtoms() if a.GetAtomMapNum() and a.GetAtomicNum()]
        if allow_drop_x and x_sites and not mapped:
            effective_x_sites = 0
        elif sorted(mapped) != list(range(1, x_sites + 1)):
            if allow_drop_x and x_sites:
                raise ValueError("请保留全部原有骨架 X 位，或清除全部 X 标记以改用普通通式。")
            raise ValueError("请保留原有的 X 位编号。")
        if effective_x_sites:
            atom_variable_positions(after, effective_x_sites, atom_choices=atom_choices)
    elif len(Chem.GetMolFrags(after)) != 1:
        raise ValueError("取代基须为一个连续的片段。")
    sites = draft_attachment_atoms(before)
    updated_sites = draft_attachment_atoms(after)
    if not core and not sites:
        raise ValueError("取代基缺少与原通式连接的 R 位。")
    if not core and (missing := sites.keys() - updated_sites.keys()):
        names = "、".join(f"R{site}" for site in sorted(missing))
        raise ValueError(f"修改后的结构必须保留原有的连接端点编号。当前缺少 {names}。")
    if core:
        _validate_draft_site_names(updated_sites, effective_x_sites)
    for site, atom in sites.items():
        if site not in updated_sites:
            continue
        if not core and atom.GetDegree() == 1 and atom.GetBonds()[0].GetBondType() not in {
                bond.GetBondType() for bond in updated_sites[site].GetBonds()}:
            raise ValueError(f"请保留 {site_display_name(atom)} 原有连接端点的键型。")
    edited = serialize_draft_mol(after) if core else Chem.MolToSmiles(after)
    if len(edited) > 4000:
        raise ValueError("修改后的结构超出 SMILES 长度限制。")
    before_text = serialize_draft_mol(before) if core else Chem.MolToSmiles(before)
    if before_text == edited:
        raise ValueError("修改前后是同一个结构。")
    return edited


def x1_atom(atom):
    """A neutral aromatic CH or pyridine-like N without an external bond."""
    number = atom.GetAtomicNum()
    return (number in (6, 7) and atom.GetIsAromatic() and atom.GetDegree() == 2
            and not (atom.GetFormalCharge() or atom.GetNumRadicalElectrons() or atom.GetIsotope())
            and atom.GetTotalNumHs() == (1 if number == 6 else 0)
            and all(bond.GetIsAromatic() for bond in atom.GetBonds()))


def atom_variable_count(group):
    return group.get("x_sites") or int(group.get("x1", False))


def atom_variable_positions(core, count, *, atom_choices=None, drawing=False):
    if atom_choices is not None and (set(atom_choices) != {f"X{i}" for i in range(1, count+1)}
            or any(not values or len(set(values)) != len(values)
                   or any(value not in ELEMENT_VALUES for value in values) for values in atom_choices.values())):
        raise ValueError("原子选项须逐一对应全部 X 位，且仅含已定义的元素取值。")
    positions = {}
    for atom in core.GetAtoms():
        number = atom.GetAtomMapNum()
        if not atom.GetAtomicNum() or not 1 <= number <= count:
            continue
        if number in positions:
            raise ValueError(f"X{number} 重复定义。")
        if atom_choices is not None:
            allowed = {ELEMENT_VALUES[value] for value in atom_choices[f"X{number}"]}
            if atom.GetAtomicNum() not in allowed or atom.GetFormalCharge() or atom.GetIsotope():
                raise ValueError(f"X{number} 的基准原子不符合已定义的元素选项。")
        elif not drawing and (not x1_atom(atom) or atom.GetAtomicNum() != 6):
            raise ValueError(f"X{number} 必须对应一个独立的芳环 CH 位置。")
        positions[number] = atom
    for number in range(1, count + 1):
        if number not in positions:
            raise ValueError(f"骨架缺少 X{number} 的 [cH:{number}] 芳环位置。")
    return positions


def is_atom_variable(term):
    return ATOM_VARIABLE.fullmatch(term) is not None


def set_x1_element(atom, number):
    atom.SetAtomicNum(number)
    atom.SetNumExplicitHs(0)
    atom.SetNoImplicit(False)


def validate_core_components(core):
    components = Chem.GetMolFrags(core)
    if len(components) > 2 or (len(components) == 2 and not all(
            any(core.GetAtomWithIdx(index).GetAtomicNum() == 0 for index in part) for part in components)):
        raise ValueError("骨架须连续，或由两个各有 R 位的部分组成。两个部分须通过同组片段连接。")


def rebuild(core_text, fragments, *, x1=False, x_sites=0, atom_choices=None):
    result = rebuild_molecule(core_text, fragments, x1=x1, x_sites=x_sites, atom_choices=atom_choices)
    try:
        return identity(result)
    except RuntimeError as exc:
        raise ReconstructionUncertain("回拼后的结构标识未能核算，请复核连接原子、键型或化合价。") from exc


ASSIGNMENT_TERM = "_markush_assignment_term"
DIRECT_ASSIGNMENT_TERMS = "_markush_direct_assignment_terms"


def _zip_direct_fragments(combined, direct_links, *, trace):
    """Resolve connected runs of zero-atom linkers to one bond per run."""
    neighbors = defaultdict(list)
    orders = {}
    for p1, p2, term, order in direct_links:
        if p1 == p2:
            raise ValueError("单键直接连接需要两个不同的端点。")
        neighbors[p1].append((p2, term))
        neighbors[p2].append((p1, term))
        orders[term] = order
    anchors_by_port = defaultdict(list)
    for atom in combined.GetAtoms():
        if not atom.GetAtomicNum() and atom.GetAtomMapNum() in neighbors:
            anchors_by_port[atom.GetAtomMapNum()].append(atom)
    remaining = set(neighbors)
    linked_atoms = {}
    while remaining:
        start = min(remaining)
        stack = [start]
        anchors = []
        terms = set()
        while stack:
            port = stack.pop()
            if port not in remaining:
                continue
            remaining.remove(port)
            if len(neighbors[port]) + len(anchors_by_port[port]) != 2:
                raise ValueError("单键直接连接缺少对应的骨架端点。")
            anchors.extend(anchors_by_port[port])
            for target, term in neighbors[port]:
                stack.append(target)
                terms.add(term)
        if len(anchors) != 2 or any(atom.GetDegree() != 1 for atom in anchors):
            raise ValueError("省略的连接段须有两个外部端点。")
        if any(atom.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE for atom in anchors):
            raise ValueError("省略的连接段两侧须以单键衔接。")
        if len(terms) > 1 and any(orders[term] != Chem.BondType.SINGLE for term in terms):
            raise ValueError("可变键不能和其他省略的连接段共用同一个位置。")
        order = orders[next(iter(terms))]
        ends = [atom.GetNeighbors()[0] for atom in anchors]
        pair = tuple(sorted(atom.GetIdx() for atom in ends))
        if pair[0] == pair[1]:
            raise ValueError("单键直接连接不能回到同一个原子。")
        if (pair in linked_atoms or combined.GetBondBetweenAtoms(*pair) is not None
                or any(not atom.GetAtomicNum() for atom in ends)):
            raise ValueError("单键直接连接须对应唯一的实际原子连接。")
        linked_atoms[pair] = sorted(terms)
        for anchor, end in zip(anchors, ends, strict=True):
            anchor.SetAtomMapNum(start)
            if order != Chem.BondType.SINGLE:
                anchor.GetBonds()[0].SetBondType(order)
            if trace:
                end.SetIntProp("_direct_link_index", end.GetIdx())

    result = Chem.molzip(combined)
    if trace:
        mapped = {atom.GetIntProp("_direct_link_index"): atom.GetIdx()
                  for atom in result.GetAtoms() if atom.HasProp("_direct_link_index")}
        for (first, second), terms in linked_atoms.items():
            bond = result.GetBondBetweenAtoms(mapped[first], mapped[second])
            bond.SetProp(DIRECT_ASSIGNMENT_TERMS, json.dumps(terms))
    return result


class ChainDomainError(ChemicalExclusion):
    """A structurally connectable value violates a declared carbon chain."""


def validate_chain_terms(core, fragments):
    chains = chain_length_sites(core)
    if not chains:
        return
    for part in fragments:
        if is_atom_variable(part):
            continue
        linked = LINKED_R_VALUE.fullmatch(part)
        value = molecule(linked[2] if linked else part)
        if value is None:
            continue  # The port/structure validator reports malformed terms.
        ports = [a.GetAtomMapNum() for a in value.GetAtoms() if not a.GetAtomicNum()]
        sites = {int(linked[1][1:])} if linked else set(ports)
        for site in sites.intersection(chains):
            low, high, degree = chains[site]
            n = value.GetNumHeavyAtoms()
            single = all(b.GetBondType() == Chem.BondType.SINGLE for b in value.GetBonds())
            linear = all(a.GetDegree() <= 2 and not a.GetFormalCharge() and not a.GetNumRadicalElectrons()
                         for a in value.GetAtoms())
            if n:
                valid = all(a.GetAtomicNum() in (0, 6) for a in value.GetAtoms()) and not value.GetRingInfo().NumRings()
            else:
                valid = (value.GetNumAtoms() == 2 and value.GetNumBonds() == 1 and
                         (degree == 2 or any(a.GetAtomicNum() == 1 and not a.GetIsotope() for a in value.GetAtoms())))
            if not (valid and single and linear and len(ports) == degree and low <= n <= high):
                raise ChainDomainError(f"R{site} 的取值不符合 C{low}-C{high} 直链碳链及连接端要求。")


def rebuild_molecule(core_text, fragments, *, x1=False, x_sites=0, atom_choices=None, trace=False):
    core = molecule(core_text)
    if not core:
        raise ValueError("无法解析骨架。")
    if trace:
        # Atom indices can change when vacant ports disappear or a linked
        # fragment is zipped back. Keep provenance only on the in-memory trace.
        for atom in core.GetAtoms():
            if atom.GetAtomicNum():
                atom.SetIntProp("_lock_source_index", atom.GetIdx())
    validate_core_components(core)
    validate_chain_terms(core, fragments)
    values, fragments = split_linked_r_values(fragments)
    layout = linked_r_layout(core) if values else {}
    count = x_sites or int(x1)
    ch_sites = set()
    if count:
        positions = atom_variable_positions(core, count, atom_choices=atom_choices)
        chosen = {}
        substituents = []
        for part in fragments:
            if match := ATOM_VARIABLE.fullmatch(part):
                site, value = match.groups()
                number = int(site)
                allowed = atom_choices.get(f"X{number}", []) if atom_choices is not None else ATOM_VALUES
                if site != str(number) or number not in positions or number in chosen or value not in allowed:
                    raise ValueError(f"X{site} 重复、未定义或取值超出该位的元素选项。")
                chosen[number] = value
            else:
                substituents.append(part)
        for number, atom in positions.items():
            if number not in chosen:
                raise ValueError(f"整组组合缺少 X{number} 的取值。")
            atom.SetAtomMapNum(0)
            set_x1_element(atom, ELEMENT_VALUES[chosen[number]])
            if chosen[number] == "CH":
                atom.SetIntProp(CH_SITE, number)
                ch_sites.add(number)
            if trace:
                atom.SetProp(ASSIGNMENT_TERM, f"X{number}={chosen[number]}")
        fragments = substituents
    elif atom_choices:
        raise ValueError("原子选项缺少对应的 X 位。")
    vacant, connected = [], []
    for text in fragments:
        if number := absent_site(text):
            vacant.append(number)
        else:
            connected.append(text)
    linked_fragments = {}
    internal_ports = Counter()
    if values:
        outer = linked_r_outer_bonds(core, layout)
        linked_fragments = validate_linked_r_values(layout, values, outer)
        if set(vacant) - outer.keys():
            raise ValueError("缺省连接只能指定原通式中的普通末端 R 位。")
        internal_ports.update(entry["port"] for ports in layout.values() for entry in ports if entry["atom_index"] is None)
        core = cut_linked_r_sites(core, layout, vacant=vacant, atom_choices=atom_choices)
    else:
        core = remove_vacant(core, vacant, atom_choices)
    fragments = connected
    required = labels(core, core=True)
    if any(count != 1 for count in required.values()):
        raise ValueError("骨架 R 位编号必须唯一。")
    required.update(internal_ports)
    observed = Counter()
    bond_types = attachment_bond_types(core)
    combined = core
    pieces = [(text, molecule(text)) for text in fragments]
    pieces.extend((f"{site}={values[site]}", fragment) for site, fragment in linked_fragments.items())
    direct_links = []
    for term, mol in pieces:
        if not mol or len(Chem.GetMolFrags(mol)) != 1:
            raise ValueError("每个取代基需为一个有效的连接结构。")
        frag_labels = labels(mol)
        if not frag_labels:
            raise ValueError("取代基缺少连接编号。")
        direct = direct_bond_type(mol)
        if direct in (Chem.BondType.DOUBLE, Chem.BondType.TRIPLE) and LINKED_R_VALUE.fullmatch(term):
            # validate_linked_r_values has checked both anchor atoms and port IDs.
            observed.update(frag_labels)
            direct_links.append((*(a.GetAtomMapNum() for a in mol.GetAtoms()), term, direct))
            continue
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() in bond_types:
                number = atom.GetAtomMapNum()
                if atom.GetBonds()[0].GetBondType() != bond_types[number]:
                    raise ChemicalExclusion(f"R{number} 的连接键型不一致。")
        observed.update(frag_labels)
        if direct == Chem.BondType.SINGLE:
            ports = tuple(a.GetAtomMapNum() for a in mol.GetAtoms())
            direct_links.append((*ports, term, direct))
        else:
            if trace:
                for atom in mol.GetAtoms():
                    if atom.GetAtomicNum():
                        atom.SetProp(ASSIGNMENT_TERM, term)
            combined = Chem.CombineMols(combined, mol)
    if observed != required:
        mismatches = {site for site in required.keys() | observed.keys() if required[site] != observed[site]}
        names = "、".join(f"R{site}" for site in sorted(mismatches))
        if mismatches == required.keys() - observed.keys():
            raise ValueError(f"当前组合缺少 {names} 的取代基定义，请在整组组合中补充后重新核算。")
        if mismatches == observed.keys() - required.keys():
            raise ValueError(f"片段包含 {names}，请补充这些变量与通式的连接定义。")
        raise ValueError(f"连接标签不匹配：{names}")
    try:
        with rdBase.BlockLogs():
            if direct_links:
                result = _zip_direct_fragments(combined, direct_links, trace=trace)
            else:
                has_dummies = any(a.GetAtomicNum() == 0 for a in combined.GetAtoms())
                result = Chem.molzip(combined) if has_dummies else combined
            try:
                Chem.SanitizeMol(result)
            except (Chem.AtomValenceException, Chem.KekulizeException, Chem.AtomKekulizeException) as exc:
                raise ChemicalExclusion("该取值组合的化合价或芳香环键型不成立。") from exc
        if len(Chem.GetMolFrags(result)) != 1 or any(a.GetAtomicNum() == 0 for a in result.GetAtoms()):
            raise ValueError("回拼残留未连接的片段。")
        validate_ch_sites(result, ch_sites)
        return result
    except RuntimeError as exc:
        raise ReconstructionUncertain("回拼未能核完，请复核连接原子、键型或化合价。") from exc


def coverage(records, groups, scope="finite", limit=MAX_COMBINATIONS):
    expected = {row["id"]: row["key"] for row in records if not row["problems"]}
    pending = [{"id": row["id"], "line": row["line"], "reason": ", ".join(row["problems"])}
               for row in records if row["problems"]]
    assignments = {}
    generated = {}
    issues = []
    checked = 0
    truncated = False
    deadline = time.monotonic() + 90
    for group in groups:
        name = group["name"]
        for number, fragments in group["assignments"].items():
            if number in assignments:
                issues.append({"id": number, "group": name, "reason": "同一编号在多个系列中分配。"})
                continue
            assignments[number] = None
            if number not in expected:
                issues.append({"id": number, "group": name, "reason": "编号缺失或输入仍待确认。"})
                continue
            try:
                key = rebuild(group["core"], fragments, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
                assignments[number] = key
                if key != expected[number]:
                    issues.append({"id": number, "group": name, "reason": "按编号回拼不一致。", "rebuild": key})
            except ValueError as exc:
                issues.append({"id": number, "group": name, "reason": str(exc)})
        combos = group.get("combinations")
        if combos is None:
            combos = group["assignments"].values()
        seen = set()
        for fragments in combos:
            canonical_tuple = tuple(sorted(fragments))
            if canonical_tuple in seen:
                continue
            seen.add(canonical_tuple)
            if checked >= limit or time.monotonic() >= deadline:
                truncated = True
                break
            checked += 1
            try:
                key = rebuild(group["core"], fragments, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
                generated.setdefault(key, {"smiles": key, "group": name, "fragments": fragments})
            except ValueError as exc:
                issues.append({"group": name, "fragments": fragments, "reason": str(exc)})
    known = set(expected.values())
    missing = [number for number, key in expected.items() if key not in generated]
    unassigned = [number for number in expected if number not in assignments]
    complete = scope == "finite" and bool(groups) and not (pending or issues or truncated or unassigned)
    extras = [row for key, row in generated.items() if key not in known]
    return {
        "complete": complete, "exact": complete and not (missing or extras),
        "truncated": truncated, "scope": scope, "checked": checked, "generated_count": len(generated),
        "generated_smiles": list(generated), "missing_ids": missing, "extras": extras,
        "pending": pending, "issues": issues, "unassigned_ids": unassigned,
        "unspecified_stereo_ids": [row["id"] for row in records if "unspecified_stereo" in row.get("warnings", ())],
        "covered_ids": [number for number, key in expected.items() if key in generated],
        "verified_ids": [number for number, key in assignments.items() if key == expected.get(number) and key],
    }


def fold_constant_substituents(group):
    """Move invariant one-ended fragments into the drawn core of an automatic group."""
    assignments = group["assignments"]
    if not assignments or group.get("combinations") is not None or atom_variable_count(group):
        return group
    parts = list(assignments.values())
    common = set(parts[0]).intersection(*parts[1:])
    fixed = {}
    for part in sorted(common):
        fragment = molecule(part)
        if fragment and fragment.GetNumAtoms() > 1 and len(labels(fragment)) == 1:
            fixed[part] = fragment
    if not fixed or all(set(row) <= fixed.keys() for row in parts):
        return group
    try:
        core = molecule(group["core"])
        for fragment in fixed.values():
            core = Chem.CombineMols(core, fragment)
        with rdBase.BlockLogs():
            core = Chem.RemoveHs(Chem.molzip(core))
            Chem.SanitizeMol(core)
        renumber = {site: index for index, site in enumerate(sorted(labels(core, core=True)), 1)}

        def remap(mol):
            for atom in mol.GetAtoms():
                if not atom.GetAtomicNum():
                    atom.SetAtomMapNum(renumber[atom.GetAtomMapNum()])
            return Chem.MolToSmiles(mol)

        replacements = {part: remap(molecule(part)) for part in set().union(*parts) - fixed.keys()}
        return {**group, "core": remap(core), "assignments": {
            number: [replacements[part] for part in combo if part not in fixed] for number, combo in assignments.items()
        }}
    except (ValueError, RuntimeError, KeyError):
        return group


def scaffold(mols, seed=None):
    if len(mols) == 1:
        return Chem.MolToSmiles(mols[0]), False
    params = rdFMCS.MCSParameters()
    params.Timeout = 2 if seed else 4
    params.AtomCompareParameters.RingMatchesRingOnly = True
    params.BondCompareParameters.RingMatchesRingOnly = True
    params.BondCompareParameters.CompleteRingsOnly = True
    params.BondTyper = rdFMCS.BondCompare.CompareOrderExact
    if seed:
        params.InitialSeed = seed
        params.AtomCompareParameters.CompleteRingsOnly = True
    result = rdFMCS.FindMCS(mols, params)
    if not result.smartsString:
        return None, result.canceled
    query = Chem.MolFromSmarts(result.smartsString)
    match = mols[0].GetSubstructMatch(query) if query else ()
    core = Chem.MolFragmentToSmiles(mols[0], atomsToUse=list(match), isomericSmiles=True) if match else None
    return core, result.canceled


def _instantiate_chain_sites(core, chain_choices, layout):
    """Replace selected chain-length dummy sites with concrete straight carbon chains (n=0..20)."""
    divalent_layout = {f"R{site}": layout[f"R{site}"] for site, (_, degree) in chain_choices.items() if degree == 2}
    working = cut_linked_r_sites(core, divalent_layout) if divalent_layout else Chem.Mol(core)
    assigned_parts = []
    direct_links = []
    pieces = []
    for site, (n, degree) in sorted(chain_choices.items()):
        if degree == 2:
            p1, p2 = divalent_layout[f"R{site}"][0]["port"], divalent_layout[f"R{site}"][1]["port"]
            if n == 0:
                assigned_parts.append(f"R{site}=[*:{p1}]-[*:{p2}]")
                direct_links.append((p1, p2))
            else:
                frag_text = f"[*:{p1}]{'C' * n}[*:{p2}]"
                assigned_parts.append(f"R{site}={frag_text}")
                pieces.append(molecule(frag_text))
        else:
            if n == 0:
                assigned_parts.append(f"[H][*:{site}]")
                pieces.append(molecule(f"[H][*:{site}]"))
            else:
                frag_text = f"{'C' * n}[*:{site}]"
                assigned_parts.append(frag_text)
                pieces.append(molecule(frag_text))

    edited = Chem.RWMol(working)
    for p1, p2 in direct_links:
        a1 = next((a for a in edited.GetAtoms() if a.GetAtomicNum() == 0 and a.GetAtomMapNum() == p1), None)
        a2 = next((a for a in edited.GetAtoms() if a.GetAtomicNum() == 0 and a.GetAtomMapNum() == p2), None)
        if a1 is None or a2 is None or a1.GetDegree() != 1 or a2.GetDegree() != 1:
            return None, assigned_parts
        n1, n2 = a1.GetNeighbors()[0].GetIdx(), a2.GetNeighbors()[0].GetIdx()
        if n1 == n2:
            return None, assigned_parts
        if edited.GetBondBetweenAtoms(n1, n2) is None:
            edited.AddBond(n1, n2, Chem.BondType.SINGLE)
        for idx in sorted((a1.GetIdx(), a2.GetIdx()), reverse=True):
            edited.RemoveAtom(idx)
    combined = edited.GetMol()

    zip_ports = {a.GetAtomMapNum() for piece in pieces for a in piece.GetAtoms() if a.GetAtomicNum() == 0}
    for piece in pieces:
        combined = Chem.CombineMols(combined, piece)
    with rdBase.BlockLogs():
        if pieces:
            for atom in combined.GetAtoms():
                if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() not in zip_ports:
                    atom.SetIntProp("_stash_map", atom.GetAtomMapNum())
                    atom.SetAtomMapNum(0)
            combined = Chem.molzip(combined)
            for atom in combined.GetAtoms():
                if atom.HasProp("_stash_map"):
                    atom.SetAtomMapNum(atom.GetIntProp("_stash_map"))
                    atom.ClearProp("_stash_map")
        combined = Chem.RemoveHs(combined)
        if Chem.SanitizeMol(combined, catchErrors=True):
            return None, assigned_parts
    return combined, assigned_parts


def decompose_chain_length_core(records, core_text, *, name="系列", selected_ids=None,
                                x_sites=0, atom_choices=None, max_trials=64, collect_choices=False):
    """Keep every verified allocation until the length search proves uniqueness."""
    from .stage1_mutations import combo_key

    core = draft_smiles_molecule(core_text, auto_number=True)
    if not core:
        raise ValueError("无法解析候选骨架 SMILES。")
    chain_sites = chain_length_sites(core)
    if not chain_sites:
        return decompose(records, core_text, name=name, selected_ids=selected_ids, collect_choices=collect_choices)
    layout = linked_r_layout(core)
    if any(site not in {f"R{num}" for num in chain_sites} for site in layout):
        raise ValueError("可变碳链暂不支持与其他相连 R 位同时自动拆分，请先分别核对。")
    canonical_core = serialize_draft_mol(core)
    rows = [row for row in records if not row["problems"] and (selected_ids is None or row["id"] in selected_ids)]
    site_items = sorted(chain_sites.items())
    ranges = [range(low, high + 1) for _, (low, high, _) in site_items]
    keys = {row["id"]: row["key"] for row in rows}
    by_product = defaultdict(list)
    for identifier, key in keys.items():
        by_product[key].append(identifier)
    found = defaultdict(dict)
    uncertain, incomplete, failed = set(), set(), set()

    def accept(identifier, parts):
        try:
            if rebuild(canonical_core, parts, x_sites=x_sites, atom_choices=atom_choices) != keys[identifier]:
                return
        except ChemicalExclusion:
            return
        except (ValueError, RuntimeError):
            failed.add(identifier)
            return
        found[identifier][combo_key(parts)] = parts

    trials = 0
    for lengths in product(*ranges):
        if not rows or trials >= max_trials:
            break
        trials += 1
        choices = {site: (length, degree) for (site, (_, _, degree)), length in zip(site_items, lengths)}
        concrete, chain_parts = _instantiate_chain_sites(core, choices, layout)
        if concrete is None:
            continue
        if not any(a.GetAtomicNum() == 0 for a in concrete.GetAtoms()):
            for identifier in by_product.get(identity(concrete), ()):
                accept(identifier, list(chain_parts))
            continue
        # A regular substituent may absorb part of a variable carbon chain.
        # Even for a single length site, a first match is not sufficient.
        try:
            split = decompose(rows, serialize_draft_mol(concrete), name=name, collect_choices=True)
        except CandidateSearchLimit:
            incomplete.update(keys)
            break
        except (ValueError, RuntimeError):
            failed.update(keys)
            break
        for part_group in split["groups"]:
            for identifier, other_parts in part_group["assignments"].items():
                accept(identifier, [*chain_parts, *other_parts])
        for item in split["pending"]:
            identifier = item["id"]
            if item.get("code") == "calculation_failed":
                failed.add(identifier)
            if item.get("candidates_truncated") or item.get("code") == "search_limited":
                incomplete.add(identifier)
            if item.get("candidate_groups") or item.get("atoms"):
                uncertain.add(identifier)
                for other_parts in item.get("candidate_groups", ()):
                    accept(identifier, [*chain_parts, *other_parts])
    limited = trials < prod(len(lengths) for lengths in ranges)
    assignments, pending = {}, []
    for identifier in keys:
        options = found[identifier]
        if identifier in failed:
            pending.append({"id":identifier, "code":"calculation_failed",
                            "reason":"碳链候选核算发生异常，尚未核完各处长度及取值。"})
        elif limited or identifier in incomplete:
            pending.append({"id":identifier, "code":"search_limited", "candidates_truncated":True,
                            "reason":"碳链组合搜索未完成或达到上限，尚不能判断唯一归属。"})
        elif len(options) == 1 and identifier not in uncertain:
            assignments[identifier] = next(iter(options.values()))
        elif options or identifier in uncertain:
            pending.append({"id":identifier, "code":"ambiguous_chain_length",
                            "reason":"碳链与取代位存在多种归属，请核对各位的长度及取值。",
                            "candidate_groups":[options[k] for k in sorted(options)]})
        else:
            pending.append({"id":identifier, "code":"template_mismatch",
                            "reason":"结构不符合指定骨架或碳链长度范围。"})
    groups = [{"name": name, "core": canonical_core, "assignments": assignments, "combinations": None}] if assignments else []
    return {"groups": groups, "pending": pending}


def decompose(records, core_text, name="系列", selected_ids=None, *, collect_choices=False):
    core = draft_smiles_molecule(core_text, auto_number=True)
    if not core:
        raise ValueError("无法解析候选骨架 SMILES。请检查括号配对与键型，R 位可写作 [*:1]、[R1]、R1 或 *。")
    if chain_length_sites(core):
        return decompose_chain_length_core(records, serialize_draft_mol(core), name=name, selected_ids=selected_ids,
                                           collect_choices=collect_choices)
    if linked_r_layout(core):
        from .linked_r_batch import UnsupportedLinkedTopology, linked_r_graph
        from .linked_r_graph import decompose_linked_graph
        # Serialization can reorder bonds, which defines the internal port numbers.
        normalized = serialize_draft_mol(core)
        core = molecule(normalized)
        if all(p["atom_index"] is not None for ports in linked_r_layout(core).values() for p in ports):
            from .standalone_sites import decompose_standalone
            return decompose_standalone(records, normalized, name, selected_ids)
        try:
            graph = linked_r_graph(core, strict=True)
        except UnsupportedLinkedTopology as error:
            return {"groups": [], "pending": [
                {"id": row["id"], "reason": str(error), "core": serialize_draft_mol(core)}
                for row in records if not row["problems"] and (selected_ids is None or row["id"] in selected_ids)
            ]}
        return decompose_linked_graph(records, core, graph, name, selected_ids, collect_choices=collect_choices)
    explicit = labels(core, core=True)
    if any(count != 1 for count in explicit.values()):
        raise ValueError("同一 R 位不可重复。")
    rows = [row for row in records if not row["problems"] and
            (selected_ids is None or row["id"] in selected_ids)]
    options = rgd.RGroupDecompositionParameters()
    options.timeout = 8
    options.removeAllHydrogenRGroups = False
    options.removeAllHydrogenRGroupsAndLabels = False
    options.allowMultipleRGroupsOnUnlabelled = True
    options.onlyMatchAtRGroups = bool(explicit)
    options.substructMatchParams.useChirality = True
    engine = rgd.RGroupDecomposition(core, options)
    accepted = []
    pending = []
    bare = Chem.DeleteSubstructs(core, Chem.MolFromSmarts("[#0]"))
    anchor_indexes = {atom.GetIdx(): index for index, atom in enumerate(a for a in core.GetAtoms() if a.GetAtomicNum())}
    site_indexes = [(anchor_indexes[a.GetNeighbors()[0].GetIdx()], a.GetBonds()[0].GetBondType())
                    for a in core.GetAtoms() if a.GetAtomicNum() == 0]
    canonical = serialize_draft_mol(core)
    resolved = {}

    def mismatch(identifier, target, reason):
        if collect_choices:
            from .stage1_candidates import stereo_conflict
            if stereo_conflict(core, target, bare, site_indexes):
                return {"id": identifier, "code": "stereo_conflict",
                        "reason": "当前母核的立体标记与输入构型不一致，请核对手性及双键 E/Z，或另设通式。"}
        return {"id": identifier, "code": "template_mismatch", "reason": reason}

    for row in rows:
        mol = molecule(row["key"])
        if not site_indexes:
            matches = mol.GetSubstructMatches(bare, uniquify=True, useChirality=True, maxMatches=2)
            if len(matches) > 1:
                pending.append({"id": row["id"], "reason": "候选骨架有多处对齐，请选择骨架或手动映射。",
                                "atoms": [list(match) for match in matches]})
                continue
        else:
            orders = mol.GetSubstructMatches(bare, uniquify=False, useChirality=True, maxMatches=128)
            ranks = Chem.CanonicalRankAtoms(mol, breakTies=False)
            matches = []
            for order in orders:
                matched = set(order)
                available = Counter((order[index], kind) for index, kind in site_indexes)
                actual = Counter((index, bond.GetBondType()) for index in order
                                 for bond in mol.GetAtomWithIdx(index).GetBonds()
                                 if bond.GetOtherAtomIdx(index) not in matched)
                if not actual - available:
                    matches.append(order)
            distinct = {(frozenset(order), tuple(ranks[order[index]] for index, _ in site_indexes))
                        for order in matches}
            if not matches and len(orders) < 128:
                pending.append(mismatch(row["id"], mol, "结构外接键与已定义 R 位不一致。"))
                continue
            choices = []
            repeated = len(set(site_indexes)) != len(site_indexes)
            # Matching ranks of individual anchors cannot prove that complete
            # numbered bridge pairings coincide. Compare the full set of cuts.
            compare_cuts = len(distinct) > 1 or repeated or (len(matches) > 1 and len(site_indexes) > 1)
            if collect_choices and len(orders) < 128 and compare_cuts:
                from .stage1_candidates import aligned_terms
                choices = aligned_terms(core, mol, matches, site_indexes)
            limited = len(orders) >= 128 or choices is None
            if not limited and repeated and len(matches) == 1 and len(choices) > 1:
                # At a single fixed placement, specified stereochemistry can
                # distinguish two branches even when both bonds are single.
                exact = []
                for values in choices:
                    try:
                        if rebuild(canonical, values) == row["key"]:
                            exact.append(values)
                    except ChemicalExclusion:
                        continue
                if len(exact) == 1:
                    resolved[row["id"]] = exact[0]
                    continue
            if limited or len(distinct) > 1 or len(choices) > 1 or (collect_choices and repeated and not choices):
                reason = ("骨架对齐达到搜索上限，尚未完成归属核对。" if limited else
                          "同一骨架可产生不同 R 位归属，请手动确认。")
                examples = list(dict.fromkeys(tuple(sorted(m)) for m in matches))
                pending.append({"id": row["id"], "reason": reason, "atoms": [list(order) for order in matches[:2]],
                                **({"code":"search_limited", "candidates_truncated": True} if limited else {}),
                                **({"alignments":examples[:4]} if collect_choices and len(examples)>1 else {}),
                                **({"candidate_groups":choices} if choices else {})})
                continue
        if engine.Add(mol) < 0:
            pending.append(mismatch(row["id"], mol, "无法匹配候选骨架或已标注 R 位。"))
            continue
        accepted.append(row)
    if not accepted and not resolved:
        return {"groups": [], "pending": pending}
    if accepted and not engine.Process():
        raise ValueError("R 位分解失败或超时，可缩小分组后重试。")
    result = {}
    if resolved:
        result[canonical] = {"name": f"{name} 1", "core":canonical, "assignments":resolved, "combinations":None}
    custom_labels = core_site_labels(core)
    for row, parts in zip(accepted, engine.GetRGroupsAsRows() if accepted else (), strict=True):
        part_core = parts["Core"]
        if custom_labels:
            for atom in part_core.GetAtoms():
                if atom.GetAtomicNum() == 0 and (label := custom_labels.get(atom.GetAtomMapNum())):
                    if label != f"R{atom.GetAtomMapNum()}":
                        atom.SetProp("atomLabel", label)
        core_text = serialize_draft_mol(part_core)
        fragments = sorted({Chem.MolToSmiles(part, isomericSmiles=True)
                            for key, part in parts.items() if key.startswith("R")})
        try:
            actual = rebuild(core_text, fragments)
        except ChemicalExclusion as exc:
            pending.append({"id": row["id"], "code":"chemical_exclusion", "reason":str(exc),
                            "core":core_text, "fragments":fragments})
            continue
        except (ValueError, RuntimeError):
            pending.append({"id":row["id"], "code":"calculation_failed", "core":core_text,
                            "reason":"拆分后的回拼核算发生异常，请复核连接和立体信息。"})
            continue
        if actual != row["key"]:
            pending.append({"id": row["id"], "code":"template_mismatch", "core":core_text,
                            "reason":"拆分后回拼不一致，请检查连接和立体信息。", "fragments":fragments})
            continue
        group = result.setdefault(core_text, {"name": f"{name} {len(result)+1}", "core": core_text,
                                              "assignments": {}, "combinations": None})
        group["assignments"][row["id"]] = fragments
    return {"groups": list(result.values()), "pending": pending}


def ring_atom_systems(mol):
    rings = [set(ring) for ring in mol.GetRingInfo().AtomRings()]
    systems = []
    for ring in rings:
        joined = set(ring)
        separate = []
        for system in systems:
            if system & ring:
                joined.update(system)
            else:
                separate.append(system)
        systems = [*separate, joined]
    return systems


def ring_systems(mol):
    rings = [set(ring) for ring in mol.GetRingInfo().AtomRings()]
    for system in ring_atom_systems(mol):
        # A single carbocycle commonly occurs in unrelated series.
        if any(mol.GetAtomWithIdx(index).GetAtomicNum() != 6 for index in system) or sum(
                ring <= system for ring in rings) > 1:
            yield Chem.MolFragmentToSmiles(mol, sorted(system), isomericSmiles=False)


def mark_cut_sites(core, dummies=None):
    if dummies is None:
        dummies = [core.GetAtomWithIdx(index) for (index,) in core.GetSubstructMatches(DUMMY_ATOM)]
    for atom in dummies:
        atom.SetAtomMapNum(atom.GetIsotope())
        atom.SetIsotope(0)
    smiles = Chem.MolToSmiles(core, isomericSmiles=True)
    if len(dummies) == 2:
        for atom in dummies:
            atom.SetAtomMapNum(3 - atom.GetAtomMapNum())
        smiles = min(smiles, Chem.MolToSmiles(core, isomericSmiles=True))
    return smiles


def branch_cores(mol, cuts):
    """Keep an intact ring framework or a sufficiently distinctive acyclic fragment."""
    sites = list(range(1, len(cuts) + 1))
    marks = [(number, number) for number in sites]
    fragments = sorted(Chem.GetMolFrags(Chem.FragmentOnBonds(mol, cuts, dummyLabels=marks), asMols=True),
                       key=lambda part: -part.GetNumHeavyAtoms())
    for index, core in enumerate(fragments):
        size = core.GetNumHeavyAtoms()
        if size < 8:
            break
        dummies = [core.GetAtomWithIdx(atom) for (atom,) in core.GetSubstructMatches(DUMMY_ATOM, maxMatches=len(sites) + 1)]
        if sorted(atom.GetIsotope() for atom in dummies) != sites:
            continue  # The core needs a connection for each removed branch.
        rings = set().union(*map(set, core.GetRingInfo().AtomRings()))
        polar = len(core.GetSubstructMatches(POLAR_ATOM, maxMatches=4))
        if rings:
            context = size - len(rings)
            if index != 0 or context < 2:
                continue
            substantial_context = context >= 5 or (context >= 3 and polar >= 4)
            input_share, median_share = (0.50, 0.55) if substantial_context else (0.60, 0.65)
            distinct_frameworks, distinct_structures = 2, 3
        else:
            if polar < 3 or not any(atom.GetNeighbors()[0].GetAtomicNum() in (7, 8, 15, 16)
                                    for atom in dummies):
                continue
            input_share, median_share = 0.33, 0.36
            distinct_frameworks, distinct_structures = 3, 4
        if size >= input_share * mol.GetNumHeavyAtoms():
            yield mark_cut_sites(core, dummies), (size, median_share, distinct_frameworks, distinct_structures)


def branch_signatures(mol):
    if mol.GetNumHeavyAtoms() < 9 or not mol.GetRingInfo().NumRings():
        return {}
    bonds = [bond.GetIdx() for bond in mol.GetBonds()
             if not bond.IsInRing() and bond.GetBondType() == Chem.BondType.SINGLE
             and bond.GetBeginAtom().GetAtomicNum() > 1 and bond.GetEndAtom().GetAtomicNum() > 1]
    variants = {}
    for count in (1, 2) if len(bonds) <= MAX_BONDS_FOR_TWO_CUTS else (1,):
        for cuts in combinations(bonds, count):
            try:
                variants.update(branch_cores(mol, cuts))
            except (ValueError, RuntimeError):
                continue
    return variants


def branch_candidates(records, frameworks):
    if len(set(frameworks.values())) < 2:
        return [], set()
    by_key = defaultdict(list)
    for row in records:
        by_key[row["key"]].append(row)
    cohorts, measures, molecules = defaultdict(list), {}, {}
    for key in by_key:
        mol = molecule(key)
        molecules[key] = mol.GetNumHeavyAtoms()
        for core, profile in branch_signatures(mol).items():
            cohorts[core].append(key)
            measures[core] = profile

    chosen, used = [], set()
    attempts = 0
    for core in sorted((core for core in cohorts if len(cohorts[core]) >= 3),
                       key=lambda core: (-len(cohorts[core]), -measures[core][0], core)):
        keys = [key for key in cohorts[core] if key not in used]
        size, minimum_share, distinct_frameworks, distinct_structures = measures[core]
        if len(keys) < distinct_structures or len({frameworks[key] for key in keys}) < distinct_frameworks:
            continue
        if size < minimum_share * sorted(molecules[k] for k in keys)[len(keys) // 2]:
            continue
        if attempts >= MAX_BRANCH_TRIALS:
            break
        attempts += 1
        selected = [row for key in keys for row in by_key[key]]
        index = len(chosen) + 1
        try:
            result = decompose(selected, core, f"系列 {index}")
            if result["pending"] or len(result["groups"]) != 1 or not coverage(selected, result["groups"])["exact"]:
                continue
        except (ValueError, RuntimeError):
            continue
        used.update(keys)
        chosen.append({"id": f"C{index}", "core": core, "input_ids": [row["id"] for row in selected],
                       "method": "shared_branch_core", "search_limited": False, "alternatives": [], **result})
    return chosen, used


def cross_series_candidates(series, start_index=1):
    anchors = defaultdict(list)
    for core in series:
        if mol := molecule(core):
            for anchor in dict.fromkeys(ring_systems(mol)):
                anchors[anchor].append(core)
    ranked = sorted(
        (anchor for anchor, members in anchors.items() if len(members) > 1),
        key=lambda anchor: (-sum(len(series[core]) for core in anchors[anchor]), anchor),
    )
    candidates = []
    consumed = set()
    trials = 0
    for anchor in ranked:
        members = [core for core in anchors[anchor] if core not in consumed]
        if len(members) < 2:
            continue
        rows = [row for core in members for row in series[core]]
        keys = dict.fromkeys(row["key"] for row in rows)
        seed = molecule(anchor)
        if len(keys) < 3 or not seed:
            continue
        if trials >= MAX_CROSS_SERIES_TRIALS:
            break
        trials += 1
        mols = [molecule(key) for key in keys]
        index = start_index + len(candidates)
        try:
            core, limited = scaffold(mols, seed=anchor)
            shared = molecule(core)
            sizes = sorted(mol.GetNumHeavyAtoms() for mol in mols)
            # Require shared context beyond the anchoring ring and retain a substantial part of the series.
            if (not shared or not shared.HasSubstructMatch(seed) or
                    shared.GetNumHeavyAtoms() < max(seed.GetNumHeavyAtoms() + 2, (sizes[len(sizes) // 2] + 1) // 2)):
                continue
            result = decompose(rows, core, f"系列 {index}")
            if len(result["groups"]) != 1 or not coverage(rows, result["groups"])["exact"]:
                continue
        except (ValueError, RuntimeError):
            continue
        consumed.update(members)
        candidates.append({"id": f"C{index}", "core": core, "input_ids": [row["id"] for row in rows],
                           "method": "shared_ring_system", "search_limited": limited,
                           "alternatives": [], **result})
    return candidates, consumed


def probe_carbons(mol, indexes):
    carbon = Chem.Mol(mol)
    for isotope, index in zip(PROBE_ISOTOPES, indexes):
        atom = carbon.GetAtomWithIdx(index)
        set_x1_element(atom, 6)
        atom.SetIsotope(isotope)
    Chem.SanitizeMol(carbon)
    return carbon


def attachment_anchor_fragments(mol, system, fragments):
    # Mark where the ring continues outside the fragment without assuming
    # that the substituent on that bond is the same across the series.
    boundary = [(index, bond.GetOtherAtomIdx(index), bond.GetBondType())
                for index in sorted(system) for bond in mol.GetAtomWithIdx(index).GetBonds()
                if bond.GetOtherAtomIdx(index) not in system]
    marked = []
    for fragment in fragments:
        stubs = [mol.GetNumAtoms() + offset for offset, (_, neighbor, _) in enumerate(boundary)
                 if neighbor not in fragment]
        if stubs:
            marked.append((fragment + stubs, len(fragment)))
    return boundary, marked


def variable_anchors(mol, site_count):
    if any(atom.GetIsotope() in PROBE_ISOTOPES for atom in mol.GetAtoms()):
        return {}
    result = defaultdict(list)
    systems = ring_atom_systems(mol)
    attached_rings = {index: system for system in systems for index in system}
    for system in systems:
        eligible = [index for index in sorted(system) if x1_atom(mol.GetAtomWithIdx(index))]
        if len(eligible) < site_count:
            continue
        neighbors = sorted({neighbor.GetIdx() for index in system
                            for neighbor in mol.GetAtomWithIdx(index).GetNeighbors()
                            if neighbor.GetIdx() not in system})
        # A ring attached through a saturated carbon can also identify the
        # correct position when a variable side chain starts with carbon.
        context = {frozenset(attached_rings.get(index, {index})) for index in neighbors}
        contexts = {frozenset(system)}
        for size in (1, 2):
            for items in combinations(context, size):
                contexts.add(frozenset(system.union(*items)))
        fragments = sorted(sorted(indexes) for indexes in contexts)
        boundary, marked = attachment_anchor_fragments(mol, system, fragments)
        all_fragments = [(indexes, len(indexes)) for indexes in fragments] + marked
        for positions in combinations(eligible, site_count):
            carbon = probe_carbons(mol, positions)
            if marked:
                carbon = Chem.RWMol(carbon)
                # MolFragmentToSmiles writes each selected fragment, which contains
                # either the real neighbor or its stub, never both.
                for ring_index, _, bond_type in boundary:
                    stub = carbon.AddAtom(Chem.Atom(0))
                    carbon.AddBond(ring_index, stub, bond_type)
            anchors = [Chem.MolFragmentToSmiles(carbon, indexes, isomericSmiles=True)
                       for indexes, _ in all_fragments]
            reverse_keys = [None] * len(anchors)
            if site_count == 2:
                first, second = (carbon.GetAtomWithIdx(index) for index in positions)
                first.SetIsotope(PROBE_ISOTOPES[1])
                second.SetIsotope(PROBE_ISOTOPES[0])
                reverse_keys = [Chem.MolFragmentToSmiles(carbon, indexes, isomericSmiles=True)
                                for indexes, _ in all_fragments]
            values = tuple("CH" if mol.GetAtomWithIdx(index).GetAtomicNum() == 6 else "N"
                           for index in positions)
            for (_, size), anchor, reverse in zip(all_fragments, anchors, reverse_keys, strict=True):
                if reverse == anchor:
                    continue
                if reverse is not None and reverse < anchor:
                    result[reverse].append((values[::-1], positions[::-1], len(system), size))
                else:
                    result[anchor].append((values, positions, len(system), size))
    # A signature must refer to one set of positions in each input molecule.
    distinct = {anchor: set(variants) for anchor, variants in result.items()}
    return {anchor: next(iter(variants)) for anchor, variants in distinct.items() if len(variants) == 1}


def atom_variable_candidates(rows, candidates, site_count):
    by_id = {row["id"]: row for row in rows}
    anchor_cache, molecule_cache = {}, {}

    def anchors(number):
        key = by_id[number]["key"]
        if key not in anchor_cache:
            mol = molecule_cache.setdefault(key, molecule(key))
            anchor_cache[key] = variable_anchors(mol, site_count)
        return anchor_cache[key]

    indexed = defaultdict(list)
    anchor_sizes = {}
    for index, candidate in enumerate(candidates):
        if candidate["pending"] or len(candidate["groups"]) != 1:
            continue
        numbers = list(candidate["groups"][0]["assignments"])
        if not numbers or set(numbers) != set(candidate["input_ids"]):
            continue
        try:
            shared = set(anchors(numbers[0]))
            for number in numbers[1:]:
                shared.intersection_update(anchors(number))
                if not shared:
                    break
        except (ValueError, RuntimeError):
            continue
        for anchor in shared:
            indexed[anchor].append(index)
            anchor_sizes[anchor] = anchors(numbers[0])[anchor][3]

    def rank(anchor):
        indices = indexed[anchor]
        return (-sum(len(candidates[index]["input_ids"]) for index in indices), -anchor_sizes[anchor], anchor)

    consumed, merged = set(), {}
    tried_alignments = set()
    trials = 0
    for anchor in sorted(indexed, key=rank):
        indexes = [index for index in indexed[anchor] if index not in consumed]
        if not indexes:
            continue
        numbers = [number for index in indexes for number in candidates[index]["input_ids"]]
        selected = [by_id[number] for number in numbers]
        variants = [anchors(number)[anchor] for number in numbers]
        if len({row["key"] for row in selected}) < 3:
            continue
        if any({variant[0][site] for variant in variants} != ATOM_VALUES.keys()
               for site in range(site_count)):
            continue
        alignment = tuple((number, variant[1]) for number, variant in zip(numbers, variants, strict=True))
        if alignment in tried_alignments:
            continue
        seed = molecule(anchor)
        if not seed:
            continue
        if trials >= MAX_ATOM_VARIABLE_TRIALS:
            break
        tried_alignments.add(alignment)
        trials += 1
        try:
            # Attachment stubs are evidence for alignment only. The MCS and
            # round-trip verification still use the original molecular graphs.
            if "*" in anchor:
                seed = Chem.DeleteSubstructs(seed, Chem.MolFromSmarts("[#0]"))
                Chem.SanitizeMol(seed)
                seed_text = Chem.MolToSmiles(seed)
            else:
                seed_text = anchor
            mols = [probe_carbons(molecule_cache[row["key"]], variant[1])
                    for row, variant in zip(selected, variants, strict=True)]
            core_text, limited = scaffold(list({identity(mol): mol for mol in mols}.values()), seed=seed_text)
            core = molecule(core_text)
            sizes = sorted(mol.GetNumHeavyAtoms() for mol in mols)
            ring_size = variants[0][2]
            # A single ring needs more shared context to distinguish related structures.
            context = 2 if seed.GetRingInfo().NumRings() == 1 else 1
            if (not core or not core.HasSubstructMatch(seed) or
                    core.GetNumHeavyAtoms() < max(ring_size + context, (sizes[len(sizes) // 2] + 1) // 2)):
                continue
            anchor_candidate = candidates[indexes[0]]
            if len(indexes) == 1:
                previous_core = molecule(anchor_candidate["groups"][0]["core"])
                if (core.GetNumHeavyAtoms() < previous_core.GetNumHeavyAtoms() or
                        atom_variable_count(anchor_candidate["groups"][0]) >= site_count):
                    continue
            normalized = [{**row, "key": identity(mol)} for row, mol in zip(selected, mols, strict=True)]
            split = decompose(normalized, core_text)
            if split["pending"] or len(split["groups"]) != 1:
                continue
            group = split["groups"][0]
            mapped = molecule(group["core"])
            isotopes = PROBE_ISOTOPES[:site_count]
            probes = [atom for atom in mapped.GetAtoms() if atom.GetIsotope() in isotopes]
            if sorted(atom.GetIsotope() for atom in probes) != list(isotopes):
                continue
            for atom in probes:
                atom.SetAtomMapNum(isotopes.index(atom.GetIsotope()) + 1)
                atom.SetIsotope(0)
            atom_variable_positions(mapped, site_count)
            group["core"] = Chem.MolToSmiles(mapped, isomericSmiles=True)
            if site_count == 1:
                group["x1"] = True
            else:
                group["x_sites"] = site_count
            group["name"] = anchor_candidate["groups"][0]["name"]
            for number, (values, _, _, _) in zip(numbers, variants, strict=True):
                terms = [f"X{site}={value}" for site, value in enumerate(values, 1)]
                group["assignments"][number][:0] = terms
            if not coverage(selected, [group])["exact"]:
                continue
        except (ValueError, RuntimeError):
            continue
        consumed.update(indexes)
        merged[indexes[0]] = {"id": anchor_candidate["id"], "core": group["core"], "input_ids": numbers,
                              "method": f"shared_x{site_count}", "search_limited": limited,
                              "alternatives": [], **split}
    return [merged.get(index, candidate) for index, candidate in enumerate(candidates)
            if index in merged or index not in consumed]


def bridge_cut_pairs(mol):
    ring_info = mol.GetRingInfo()
    for ring in ring_info.BondRings():
        yield from combinations((index for index in ring
                                 if mol.GetBondWithIdx(index).GetBondType() == Chem.BondType.SINGLE), 2)
    if len(ring_atom_systems(mol)) >= 2:
        connecting = [bond.GetIdx() for bond in mol.GetBonds()
                      if not bond.IsInRing() and bond.GetBondType() == Chem.BondType.SINGLE
                      and bond.GetBeginAtom().GetDegree() > 1 and bond.GetEndAtom().GetDegree() > 1]
        if len(connecting) <= MAX_BONDS_FOR_TWO_CUTS:
            yield from combinations(connecting, 2)


def bridge_signatures(mol):
    """Look for either a path within a ring or a link between two fixed ring components."""
    if mol.GetNumHeavyAtoms() < 9 or not mol.GetRingInfo().NumRings():
        return {}
    signatures = {}
    for cuts in set(bridge_cut_pairs(mol)):
        try:
            split = Chem.FragmentOnBonds(mol, cuts, dummyLabels=[(1, 1), (2, 2)])
            parts = Chem.GetMolFrags(split, asMols=True)
        except (ValueError, RuntimeError):
            continue
        attachments = [{part.GetAtomWithIdx(index).GetIsotope() for (index,) in part.GetSubstructMatches(DUMMY_ATOM)}
                       for part in parts]
        if len(parts) == 2 and attachments == [{1, 2}, {1, 2}]:
            fixed = [part for part in parts if part.GetRingInfo().NumRings()]
            if len(fixed) != 1:
                continue
            core, = fixed
        elif len(parts) == 3:
            fixed = [part for part, marks in zip(parts, attachments, strict=True) if len(marks) == 1]
            if len(fixed) != 2 or not all(part.GetRingInfo().NumRings() for part in fixed):
                continue
            core = Chem.CombineMols(*fixed)
        else:
            continue
        size = core.GetNumHeavyAtoms()
        if size < max(8, 0.55 * mol.GetNumHeavyAtoms()):
            continue
        signatures[mark_cut_sites(core)] = size
    return signatures


def bridge_candidates(rows, candidates):
    """Compare the initial partition with one that permits bridges across ring families.

    A time-limited MCS pass can lock a subset into a ring series that cuts across
    several stronger two-port families. Only reopen automatic, unrestricted
    candidates. Retain the existing partition unless every reopened molecule
    fits a verified bridge and the number of groups strictly decreases.
    """
    signatures = {}
    best = _merge_bridges(rows, candidates, signatures)
    if len(best) < 2:
        return best
    reopened = {item["id"] for item in best if item["method"] == "shared_ring_system"
                and len(item["groups"]) == 1 and not item["pending"] and not item.get("alternatives")
                and item["groups"][0].get("combinations") is None
                and not atom_variable_count(item["groups"][0])}
    if not reopened:
        return best
    by_id = {row["id"]: row for row in rows}
    trial, split_ids = [], set()
    for item in candidates:
        if item["id"] not in reopened:
            trial.append(item)
            continue
        members = [by_id[key] for key in item["input_ids"]]
        split_ids.update(item["input_ids"])
        for index, singleton in enumerate(fixed_candidates(members), 1):
            singleton["id"] = f"{item['id']}.B{index}"
            singleton["groups"][0]["name"] = f"{item['groups'][0]['name']}.{index}"
            trial.append(singleton)
    alternative = _merge_bridges(rows, trial, signatures)
    if len(alternative) >= len(best):
        return best
    bridges = {key for item in alternative if item["method"] == "shared_bridge_core" for key in item["input_ids"]}
    if not split_ids <= bridges or any(item.get("alternatives") and item not in alternative for item in best):
        return best
    try:
        validate_candidates(rows, alternative)
    except ValueError:
        return best
    return alternative


def _merge_bridges(rows, candidates, signatures):
    existing = {index: candidate["groups"][0]
                for index, candidate in enumerate(candidates)
                if len(candidate["groups"]) == 1 and not candidate["pending"]
                and not atom_variable_count(candidate["groups"][0])
                and set(candidate["groups"][0]["assignments"]) == set(candidate["input_ids"])}
    if sum(len(group["assignments"]) for group in existing.values()) < 3:
        return candidates
    by_id = {row["id"]: row for row in rows}
    cohorts = defaultdict(set)
    sizes = {}
    for group in existing.values():
        for number in group["assignments"]:
            key = by_id[number]["key"]
            if key not in signatures:
                signatures[key] = bridge_signatures(molecule(key))
            for core, size in signatures[key].items():
                cohorts[core].add(number)
                sizes[core] = size
    marked_sizes = {index: mol.GetNumHeavyAtoms() if labels(mol) else 0
                    for index, group in existing.items() if (mol := molecule(group["core"]))}
    indexed = {index: set(group["assignments"]) for index, group in existing.items()}
    consumed, merged = set(), {}
    trials = 0
    for core, ids in sorted(cohorts.items(), key=lambda item: (-len(item[1]), -sizes[item[0]], item[0])):
        if len(ids) < 3:
            break
        indexes = [index for index, numbers in indexed.items() if index not in consumed and numbers <= ids]
        if not indexes or (len(indexes) == 1 and marked_sizes[indexes[0]] >= sizes[core]):
            continue
        selected_ids = {number for index in indexes for number in indexed[index]}
        selected = [row for row in rows if row["id"] in selected_ids]
        if len({row["key"] for row in selected}) < 3:
            continue
        if trials >= MAX_BRIDGE_TRIALS:
            break
        trials += 1
        try:
            result = decompose(selected, core)
            if result["pending"] or len(result["groups"]) != 1:
                continue
            group, = result["groups"]
            if not all(len(combo) == 1 and labels(molecule(combo[0])) == {1: 1, 2: 1}
                       for combo in group["assignments"].values()):
                continue
            if not coverage(selected, [group])["exact"]:
                continue
        except (ValueError, RuntimeError):
            continue
        first = indexes[0]
        group["name"] = existing[first]["name"]
        consumed.update(indexes)
        merged[first] = {"id": candidates[first]["id"], "core": core,
                         "input_ids": [row["id"] for row in selected], "method": "shared_bridge_core",
                         "search_limited": False, "alternatives": [], **result}
    return [merged.get(index, candidate) for index, candidate in enumerate(candidates)
            if index in merged or index not in consumed]


def split_at_consistent_sites(rows, core_text):
    """Preserve fixed aromatic N-H positions when R-group alignment chose different orientations."""
    core = molecule(core_text)
    fixed_hydrogens = {atom.GetIdx(): atom.GetTotalNumHs() for atom in core.GetAtoms()
                       if atom.GetIsAromatic() and atom.GetAtomicNum() == 7}
    if not fixed_hydrogens:
        return None
    matches, sites = [], set()
    for row in rows:
        target = molecule(row["key"])
        orders = target.GetSubstructMatches(core, uniquify=False, useChirality=True, maxMatches=128)
        precise = [order for order in orders if all(
            target.GetAtomWithIdx(order[index]).GetTotalNumHs() == hydrogens
            for index, hydrogens in fixed_hydrogens.items())]
        if len(orders) >= 128 or len(precise) != 1:
            return None
        order, = precise
        matched = set(order)
        cuts = {}
        for index, source in enumerate(order):
            outside = [bond for bond in target.GetAtomWithIdx(source).GetBonds()
                       if bond.GetOtherAtomIdx(source) not in matched]
            if not outside:
                continue
            if (len(outside) != 1 or outside[0].GetBondType() != Chem.BondType.SINGLE or
                    core.GetAtomWithIdx(index).GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED):
                return None
            cuts[index] = outside[0].GetIdx()
        sites.update(cuts)
        matches.append((row, target, matched, cuts))
    if not sites or len(sites) > 12:
        return None

    labels_by_index = {index: label for label, index in enumerate(sorted(sites), 1)}
    marked = Chem.RWMol(core)
    for index, label in labels_by_index.items():
        dummy = Chem.Atom(0)
        dummy.SetAtomMapNum(label)
        marked.AddBond(index, marked.AddAtom(dummy), Chem.BondType.SINGLE)
    core_text = Chem.MolToSmiles(marked)
    assignments = {}
    for row, target, matched, cuts in matches:
        fragments = [f"[H][*:{labels_by_index[index]}]" for index in sorted(sites - cuts.keys())]
        if cuts:
            cut_labels = [(labels_by_index[index], labels_by_index[index]) for index in cuts]
            cut = Chem.FragmentOnBonds(target, list(cuts.values()), dummyLabels=cut_labels)
            atom_indexes = []
            parts = Chem.GetMolFrags(cut, asMols=True, fragsMolAtomMapping=atom_indexes)
            for part, indexes in zip(parts, atom_indexes, strict=True):
                if matched.intersection(indexes):
                    continue
                for atom in part.GetAtoms():
                    if atom.GetAtomicNum() == 0:
                        atom.SetAtomMapNum(atom.GetIsotope())
                        atom.SetIsotope(0)
                fragments.append(Chem.MolToSmiles(part))
        if rebuild(core_text, fragments) != row["key"]:
            return None
        assignments[row["id"]] = fragments
    return {"groups": [{"name": "系列", "core": core_text, "assignments": assignments, "combinations": None}],
            "pending": []}


def optional_site_candidates(rows, candidates):
    # Use an already verified framework as a seed. Removing the labels lets
    # members with H or an extra substituent at these positions share the core.
    eligible = {}
    bare_cores = {}
    fixed_sizes = {}
    for index, candidate in enumerate(candidates):
        if candidate["pending"] or len(candidate["groups"]) != 1:
            continue
        group, = candidate["groups"]
        if atom_variable_count(group) or set(group["assignments"]) != set(candidate["input_ids"]):
            continue
        mol = molecule(group["core"])
        if not mol or len(Chem.GetMolFrags(mol)) != 1:
            continue
        eligible[index] = set(group["assignments"])
        sites = labels(mol)
        fixed_sizes[index] = mol.GetNumHeavyAtoms() if sites else 0
        if not sites or len(eligible[index]) < 3 or mol.GetNumHeavyAtoms() < 8 or not mol.GetRingInfo().NumRings():
            continue
        try:
            bare = rebuild(group["core"], [f"[H][*:{site}]" for site in sorted(sites)])
            bare_cores[bare] = molecule(bare)
        except ValueError:
            continue
    if len(eligible) < 2 or not bare_cores:
        return candidates

    mols = {row["id"]: molecule(row["key"]) for row in rows}
    proposals = []
    for text, core in bare_cores.items():
        size = core.GetNumHeavyAtoms()
        minimum_share = 0.45 if size >= 12 else 0.50
        matching = {number for number, mol in mols.items() if size >= minimum_share * mol.GetNumHeavyAtoms()
                    and mol.HasSubstructMatch(core, useChirality=True)}
        indexes = [index for index, members in eligible.items() if members <= matching
                   and fixed_sizes[index] <= size + 2]
        if len(indexes) > 1:
            proposals.append((-sum(len(eligible[index]) for index in indexes), -size, text, indexes))
    consumed, merged = set(), {}
    tries = 0
    for _, _, core, indexes in sorted(proposals):
        indexes = [index for index in indexes if index not in consumed]
        if len(indexes) < 2:
            continue
        if tries >= MAX_OPTIONAL_SITE_TRIALS:
            break
        tries += 1
        members = set().union(*(eligible[index] for index in indexes))
        selected = [row for row in rows if row["id"] in members]
        base = molecule(core)
        trials = [core]
        try:
            extended, _ = scaffold([mols[row["id"]] for row in selected], seed=core)
            detail = molecule(extended)
            if (detail and detail.GetNumHeavyAtoms() > base.GetNumHeavyAtoms()
                    and detail.HasSubstructMatch(base, useChirality=True)):
                trials.insert(0, extended)
        except (ValueError, RuntimeError):
            pass
        split = None
        for trial in trials:
            try:
                result = decompose(selected, trial)
                if result["pending"] or len(result["groups"]) != 1:
                    result = split_at_consistent_sites(selected, trial)
                if result and coverage(selected, result["groups"])["exact"]:
                    split, core = result, trial
                    break
            except (ValueError, RuntimeError):
                continue
        if not split:
            continue
        first = indexes[0]
        split["groups"][0]["name"] = candidates[first]["groups"][0]["name"]
        consumed.update(indexes)
        merged[first] = {"id": candidates[first]["id"], "core": core,
                         "input_ids": [row["id"] for row in selected], "method": "shared_optional_sites",
                         "search_limited": False, "alternatives": [], **split}
    return [merged.get(index, candidate) for index, candidate in enumerate(candidates)
            if index in merged or index not in consumed]


def shortened_ring_cores(core):
    alternatives = set()
    for bond in core.GetBonds():
        if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
            continue
        try:
            cut = Chem.FragmentOnBonds(core, [bond.GetIdx()], addDummies=False)
            retained = [part for part in Chem.GetMolFrags(cut, asMols=True) if part.GetRingInfo().NumRings()]
        except (ValueError, RuntimeError):
            continue
        if len(retained) == 1 and retained[0].GetNumHeavyAtoms() >= 8:
            alternatives.add(Chem.MolToSmiles(retained[0]))
    return sorted(alternatives, key=lambda smiles: (-molecule(smiles).GetNumHeavyAtoms(), smiles))


def refine_weak_ring_groups(rows, candidates):
    # Revisit a bare-ring group only when a longer shared fragment also
    # explains a separate molecule. Keep the longer motif as the grouping
    # criterion if variable stereochemistry needs to move into a side chain.
    singles = {candidate["input_ids"][0]: index
               for index, candidate in enumerate(candidates)
               if candidate["method"] == "fixed_structure" and len(candidate["input_ids"]) == 1
               and not candidate["pending"]}
    if not singles:
        return candidates
    by_id = {row["id"]: row for row in rows}
    replacements = {}
    moved = set()
    for index, candidate in enumerate(candidates):
        if len(candidate["groups"]) != 1 or candidate["pending"]:
            continue
        original, = candidate["groups"]
        present = set(original["assignments"])
        mol = molecule(original["core"])
        if (len(present) < 4 or atom_variable_count(original) or mol.GetNumHeavyAtoms() > 7
                or mol.GetRingInfo().NumRings() != 1):
            continue
        pool = {number: molecule(by_id[number]["key"]) for number in (present | (singles.keys() - moved))}
        seeds = defaultdict(set)
        for number in present:
            for marked, profile in branch_signatures(pool[number]).items():
                if profile[0] < 10:
                    continue
                try:
                    bare = rebuild(marked, [f"[H][*:{site}]" for site in sorted(labels(molecule(marked)))])
                except ValueError:
                    continue
                seeds[bare].add(number)
        attempts = []
        for text, support in seeds.items():
            if len(support) < 2:
                continue
            core = molecule(text)
            size = core.GetNumHeavyAtoms()
            members = {number for number, source in pool.items() if size >= 0.48 * source.GetNumHeavyAtoms()
                       and source.HasSubstructMatch(core, useChirality=True)}
            if members - present and len(members & present) >= max(3, (len(present) + 1) // 2):
                attempts.append((-len(members), -size, text, members))
        for _, _, text, members in sorted(attempts)[:MAX_REFINEMENT_SEEDS]:
            selected = [row for row in rows if row["id"] in members]
            trials = [text, *shortened_ring_cores(molecule(text))]
            accepted = None
            for core in trials:
                try:
                    split = decompose(selected, core)
                    if not split["pending"] and len(split["groups"]) == 1 and coverage(selected, split["groups"])["exact"]:
                        accepted = split["groups"][0]
                        break
                except (ValueError, RuntimeError):
                    continue
            if not accepted:
                continue
            accepted["name"] = original["name"]
            replacements[index] = [{**candidate, "core": accepted["core"], "method": "shared_context",
                                    "input_ids": list(accepted["assignments"]), "groups": [accepted],
                                    "alternatives": [], "search_limited": False}]
            moved.update(members - present)
            remaining = {number: combo for number, combo in original["assignments"].items() if number not in members}
            if remaining:
                residual = {**original, "name": original["name"] + " 剩余", "assignments": remaining}
                method, core = candidate["method"], original["core"]
                if len(remaining) == 1:
                    number, = remaining
                    method, core = "fixed_structure", by_id[number]["key"]
                    residual.update(core=core, assignments={number: []})
                replacements[index].append({**candidate, "id": candidate["id"] + ".U", "core": core, "method": method,
                                            "input_ids": list(remaining), "groups": [residual], "alternatives": []})
            break
    consumed = {singles[number] for number in moved}
    return [result for index, candidate in enumerate(candidates) if index not in consumed
            for result in replacements.get(index, [candidate])]


def separate_verified_groups(candidates):
    result = []
    for candidate in candidates:
        groups = candidate["groups"]
        assigned = {number for group in groups for number in group["assignments"]}
        if len(groups) < 2 or candidate["pending"] or assigned != set(candidate["input_ids"]):
            result.append(candidate)
            continue
        for index, group in enumerate(groups):
            identifier = candidate["id"] if index == 0 else f"{candidate['id']}.{index + 1}"
            result.append({**candidate, "id": identifier, "core": group["core"],
                           "input_ids": list(group["assignments"]), "groups": [group], "alternatives": []})
    return result


def add_variable_branch(rows, candidates):
    """Revisit a single-R grouping when an additional member changes a previously fixed arm."""
    singles = {candidate["input_ids"][0]: index for index, candidate in enumerate(candidates)
               if candidate["method"] == "fixed_structure" and len(candidate["input_ids"]) == 1
               and not candidate["pending"]}
    if not singles:
        return candidates
    by_id = {row["id"]: row for row in rows}
    single_mols = {number: molecule(by_id[number]["key"]) for number in singles}
    consumed, replacement = set(), {}
    for index, candidate in enumerate(candidates):
        if candidate["pending"] or len(candidate["groups"]) != 1:
            continue
        group, = candidate["groups"]
        if atom_variable_count(group) or len(group["assignments"]) < 3:
            continue
        core = molecule(group["core"])
        sites = labels(core)
        if len(sites) != 1:
            continue
        existing, = sites
        new_label = existing + 1
        size = core.GetNumHeavyAtoms()
        trials = []
        for bond in core.GetBonds():
            if (bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE or
                    not (bond.GetBeginAtom().GetAtomicNum() and bond.GetEndAtom().GetAtomicNum())):
                continue
            try:
                cut = Chem.FragmentOnBonds(core, [bond.GetIdx()], dummyLabels=[(new_label, new_label)])
                kept = [part for part in Chem.GetMolFrags(cut, asMols=True)
                        if any(atom.GetAtomMapNum() == existing for atom in part.GetAtoms())]
                if len(kept) != 1:
                    continue
                fixed, = kept
                rings = set().union(*map(set, fixed.GetRingInfo().AtomRings()))
                heavy = fixed.GetNumHeavyAtoms()
                if len(rings) < 8 or heavy < max(len(rings) + 2, 0.65 * size):
                    continue
                for atom in fixed.GetAtoms():
                    if atom.GetAtomicNum() == 0 and atom.GetIsotope() == new_label:
                        atom.SetIsotope(0)
                        atom.SetAtomMapNum(new_label)
                text = Chem.MolToSmiles(fixed)
                bare = molecule(rebuild(text, [f"[H][*:{site}]" for site in (existing, new_label)]))
                extra = {number for number, mol in single_mols.items() if singles[number] not in consumed
                         and mol.HasSubstructMatch(bare, useChirality=True)}
                if extra:
                    trials.append((-len(extra), -heavy, text, extra))
            except (ValueError, RuntimeError):
                continue
        for _, _, core_text, extra in sorted(trials, key=lambda trial: trial[:3])[:MAX_REFINEMENT_SEEDS]:
            selected = [row for row in rows if row["id"] in extra or row["id"] in group["assignments"]]
            try:
                split = decompose(selected, core_text)
                if split["pending"] or len(split["groups"]) != 1:
                    continue
                updated, = split["groups"]
                if any(molecule(part).GetNumHeavyAtoms() == 0
                       for combo in updated["assignments"].values() for part in combo):
                    continue
                if not coverage(selected, [updated])["exact"]:
                    continue
            except (ValueError, RuntimeError):
                continue
            updated["name"] = group["name"]
            consumed.update(singles[number] for number in extra)
            replacement[index] = {**candidate, "core": core_text, "input_ids": list(updated["assignments"]),
                                  "groups": [updated], "method": "shared_variable_branch", "alternatives": []}
            break
    return [replacement.get(index, candidate) for index, candidate in enumerate(candidates) if index not in consumed]


def keep_distinct_aryl_structures(rows, candidates):
    """Keep large structures separate when the template retains just a small carbocycle."""
    keys = {row["id"]: row["key"] for row in rows}
    output = []
    for candidate in candidates:
        if candidate["pending"] or len(candidate["groups"]) != 1:
            output.append(candidate)
            continue
        group, = candidate["groups"]
        mol = molecule(group["core"])
        heavy = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum()]
        if (atom_variable_count(group) or len(group["assignments"]) < 2 or len(heavy) > 7
                or not all(atom.GetAtomicNum() == 6 and atom.GetIsAromatic() for atom in heavy)
                or len(labels(mol)) < 2
                or any(molecule(keys[number]).GetNumHeavyAtoms() <= 2 * len(heavy) for number in group["assignments"])):
            output.append(candidate)
            continue
        # A cyclic anchor can be where the R cut leaves a stereocentre in an
        # intact fragment. Require shared context in the original graphs
        # before discarding the exact grouping solely on the size of its core.
        mols = [molecule(key) for key in sorted({keys[number] for number in group["assignments"]})]
        if len(mols) >= 4:
            sizes = sorted(source.GetNumHeavyAtoms() for source in mols)
            for source in mols:
                Chem.RemoveStereochemistry(source)
            try:
                common, limited = scaffold(mols, seed=Chem.MolToSmiles(Chem.DeleteSubstructs(mol, DUMMY_ATOM)))
                context = molecule(common)
            except (RuntimeError, ValueError):
                context, limited = None, True
            if (context and not limited
                    and context.GetNumHeavyAtoms() >= max(len(heavy) + 3, 0.60 * sizes[len(sizes) // 2])
                    and all(source.HasSubstructMatch(context) for source in mols)):
                output.append(candidate)
                continue
        for index, number in enumerate(group["assignments"]):
            key = keys[number]
            identifier = candidate["id"] if index == 0 else f"{candidate['id']}.F{index + 1}"
            name = group["name"] if index == 0 else f"{group['name']} 分子 {index + 1}"
            output.append({"id": identifier, "core": key, "input_ids": [number], "method": "fixed_structure",
                           "search_limited": False, "alternatives": [], "pending": [],
                           "groups": [{"name": name, "core": key, "assignments": {number: []}, "combinations": None}]})
    return output


def validate_candidates(records, candidates):
    """Check the chosen partition and the finite combinations written in it."""
    rows = {row["id"]: row for row in records if not row["problems"]}
    groups = [group for candidate in candidates for group in candidate["groups"]]
    assigned = Counter(number for group in groups for number in group["assignments"])
    if assigned != Counter(rows.keys()):
        raise ValueError("有效编号必须且只能分配一次。")
    if len({group["name"] for group in groups}) != len(groups):
        raise ValueError("候选分组名称重复。")
    for group in groups:
        assignments = group["assignments"]
        if not assignments:
            raise ValueError("候选分组没有有效编号。")
        if group.get("combinations") is not None:
            if not coverage([rows[number] for number in assignments], [group])["exact"]:
                raise ValueError("候选分组的已列组合回拼或覆盖不一致。")
            continue
        # Each assigned combination is also a listed combination. Exact per-ID
        # reconstruction proves the group ships the same finite structure set.
        for number, fragments in assignments.items():
            if rebuild(group["core"], fragments, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices")) != rows[number]["key"]:
                raise ValueError("候选分组逐编号回拼不一致。")


def fixed_candidates(rows):
    return [{"id": f"C{index}", "core": row["key"], "input_ids": [row["id"]], "method": "fixed_structure",
             "search_limited": False, "alternatives": [], "pending": [],
             "groups": [{"name": f"固定结构 {index}", "core": row["key"],
                         "assignments": {row["id"]: []}, "combinations": None}]}
            for index, row in enumerate(rows, 1)]


def retain_verified_partition(rows, candidates):
    """Only separate explicitly pending IDs. A lost, duplicate or invalid ID still fails validation."""
    by_id = {row["id"]: row for row in rows}
    result = []
    for item in candidates:
        if not item["pending"] or not item["groups"]:
            result.append(item)
            continue
        assigned = [key for group in item["groups"] for key in group["assignments"]]
        pending = [entry["id"] for entry in item["pending"]]
        if (not assigned or len(set(assigned+pending)) != len(assigned)+len(pending)
                or Counter(assigned+pending) != Counter(item["input_ids"])
                or not set(assigned+pending) <= by_id.keys()):
            return candidates
        result.append({**item, "input_ids": assigned, "pending": [], "alternatives": []})
        for index, entry in enumerate(item["pending"], 1):
            row = by_id[entry["id"]]
            single, = fixed_candidates([row])
            single["id"] = f"{item['id']}.fixed{index}"
            single["groups"][0]["name"] = "单列结构 " + single["id"]
            single["separate_reason"] = entry.get("reason") or "未能按同一连接位置拆分，保留原结构。"
            result.append(single)
    return result


def propose(records, *, passes=None, trace=None, progress=None):
    from .shared_layout import absorb_fixed_structures, compact_verified_layouts

    def report(text, completed):
        if progress:
            progress(text, completed=completed, total=12)

    enabled = set(PROPOSAL_PASSES if passes is None else passes)
    if enabled - set(PROPOSAL_PASSES):
        raise ValueError("候选归纳阶段名称无效。")
    valid = [row for row in records if not row["problems"]]
    report("整理输入结构与环系", 0)
    frameworks = {
        key: Chem.MolToSmiles(MurckoScaffold.GetScaffoldForMol(molecule(key)), isomericSmiles=False)
        for key in dict.fromkeys(row["key"] for row in valid)
    }
    report("提取共享母核与侧链", 1)
    candidates, branched = branch_candidates(valid, frameworks)
    series = defaultdict(list)
    for row in valid:
        if row["key"] not in branched:
            series[frameworks[row["key"]]].append(row)
    report("比较不同骨架系列", 2)
    cross_series, consumed = cross_series_candidates(series, len(candidates) + 1)
    candidates.extend(cross_series)
    remaining = [(core, rows) for core, rows in series.items() if core not in consumed]
    report("逐系列提取取代基并回拼", 3)
    for index, (series_core, rows) in enumerate(
            sorted(remaining, key=lambda item: len(item[1]), reverse=True), len(candidates) + 1):
        mols = [molecule(row["key"]) for row in rows]
        search_limited = False
        try:
            candidate_core, search_limited = scaffold(mols)
        except (ValueError, RuntimeError):
            candidate_core = None
        trials = [(candidate_core, "fixed_structure" if len(rows) == 1 else "common_substructure")]
        if len(rows) > 1 and series_core != candidate_core:
            trials.append((series_core, "series_scaffold"))
        core, method, result = None, None, None
        best_score = None
        exact_choices = []
        for trial_core, trial_method in trials:
            if not trial_core:
                continue
            try:
                trial = decompose(rows, trial_core, f"系列 {index}")
            except (ValueError, RuntimeError):
                continue
            verified = sum(len(group["assignments"]) for group in trial["groups"])
            score = verified, -len(trial["groups"])
            if best_score is None or score > best_score:
                core, method, result, best_score = trial_core, trial_method, trial, score
            if (len(trials) > 1 and verified == len(rows) and len(trial["groups"]) == 1 and
                    coverage(rows, trial["groups"])["exact"]):
                mapped_core = trial["groups"][0]["core"]
                exact_choices.append((identity(molecule(mapped_core)), trial_method, trial))
        if result is None:
            reason = "公共骨架搜索达到时限，需指定骨架或拆分。" if search_limited else "需要人工指定骨架或拆分。"
            result = {"groups": [], "pending": [{"id": row["id"], "reason": reason} for row in rows]}
        alternatives = []
        if len(exact_choices) == 2 and exact_choices[0][0] != exact_choices[1][0]:
            _, alternative_method, alternative = exact_choices[1]
            alternatives.append({"id": f"C{index}-B", "core": alternative["groups"][0]["core"],
                                 "method": alternative_method, **alternative})
        candidates.append({"id": f"C{index}", "core": core, "input_ids": [row["id"] for row in rows],
                           "method": method, "search_limited": search_limited,
                           "alternatives": alternatives, **result})
    candidates = separate_verified_groups(candidates)
    for site_count in (1, 2):
        report(f"核对环上 {site_count} 个原子变量", 3 + site_count)
        candidates = atom_variable_candidates(valid, candidates, site_count)
    baseline = candidates
    if trace:
        trace("baseline", candidates)
    stages = (bridge_candidates, optional_site_candidates, refine_weak_ring_groups,
              add_variable_branch, keep_distinct_aryl_structures)
    titles = ("核对桥接片段", "核对可选取代位置", "细化共同骨架", "核对侧链变量", "核对芳环连接方式")
    for index, (stage, run_pass, title) in enumerate(zip(PROPOSAL_PASSES[:len(stages)], stages, titles, strict=True), 6):
        if stage in enabled:
            report(title, index)
            candidates = run_pass(valid, candidates)
            if trace:
                trace(stage, candidates)
    if "compact_verified_layouts" in enabled:
        report("核对共用连接位与桥接组合", 11)
        candidates = compact_verified_layouts(valid, candidates, frameworks)
        if trace:
            trace("compact_verified_layouts", candidates)
    report("校验全部编号与已列组合", 11)
    if any(item["pending"] and item["groups"] for item in candidates):
        candidates = retain_verified_partition(valid, candidates)
    try:
        validate_candidates(records, candidates)
    except ValueError as exc:
        log.warning("候选校验失败，回退到经过核验的分组。%s", exc)
        try:
            validate_candidates(records, baseline)
            candidates, fallback = baseline, "baseline"
        except ValueError:
            candidates, fallback = fixed_candidates(valid), "fixed_structures"
            validate_candidates(records, candidates)
        if candidates:
            candidates = [{**candidates[0], "validation_fallback": fallback}, *candidates[1:]]
        if trace:
            trace(f"fallback:{fallback}", candidates)
    if "absorb_fixed_structures" in enabled and all(len(candidate["groups"]) == 1 for candidate in candidates):
        groups = [candidate["groups"][0] for candidate in candidates]
        absorbed = absorb_fixed_structures(valid, groups)
        if absorbed is not groups:
            by_name = {group["name"]: group for group in absorbed}
            updated = []
            for candidate, group in zip(candidates, groups, strict=True):
                merged = by_name.get(group["name"])
                if merged is group:
                    updated.append(candidate)
                elif merged is not None:
                    updated.append({**candidate, "core": merged["core"], "input_ids": list(merged["assignments"]),
                                    "groups": [merged], "method": "absorbed_fixed_structures", "alternatives": []})
            try:
                validate_candidates(records, updated)
            except ValueError:
                log.warning("固定结构归并未通过整批核验，保留原分组。")
            else:
                candidates = updated
                if trace:
                    trace("absorb_fixed_structures", candidates)
    return candidates


def prepare_formula_layout(mol, x_sites):
    if x_sites > 2:
        rdDepictor.Compute2DCoords(mol, nFlipsPerSample=3, nSample=100, sampleSeed=42)
    if mol.GetRingInfo().NumRings() < 2:
        return
    if not mol.GetNumConformers():
        rdDepictor.Compute2DCoords(mol)
    original = mol.GetConformer()
    bonds = [(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()) for bond in mol.GetBonds()]
    separate = [(a, b, c, d) for (a, b), (c, d) in combinations(bonds, 2) if len({a, b, c, d}) == 4]

    def crossings(conformer):
        positions = [conformer.GetAtomPosition(i) for i in range(mol.GetNumAtoms())]

        def side(a, b, c):
            return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)

        return sum(
            side(positions[a], positions[b], positions[c]) * side(positions[a], positions[b], positions[d]) < -1e-6
            and side(positions[c], positions[d], positions[a]) * side(positions[c], positions[d], positions[b]) < -1e-6
            for a, b, c, d in separate
        )

    score = crossings(original)
    if not score:
        return
    alternative = Chem.Mol(mol)
    parameters = rdCoordGen.CoordGenParams()
    rdCoordGen.AddCoords(alternative, parameters)
    if crossings(alternative.GetConformer()) < score:
        mol.RemoveAllConformers()
        mol.AddConformer(alternative.GetConformer(), assignId=True)


def draft_figure_molfile_with_labels(mol, x_sites, *, substituent=False):
    mol = Chem.Mol(mol)
    if substituent:
        depiction, _ = prepare_substituent_depiction(mol)
        mol.RemoveAllConformers()
        mol.AddConformer(depiction.GetConformer(), assignId=True)
    else:
        prepare_formula_layout(mol, x_sites)
    custom_labels = {}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        number = atom.GetAtomMapNum()
        label = custom_variable_label(atom)
        if number > 0 and ((label and label != f"R{number}") or number > 32):
            encoded = CUSTOM_SITE_AAM_OFFSET + number
            atom.SetAtomMapNum(encoded)
            atom.SetIsotope(0)
            atom.ClearProp("atomLabel")
            custom_labels[str(encoded)] = label or f"R{number}"
        elif 1 <= number <= 32 and not atom.GetIsotope():
            Chem.SetAtomRLabel(atom, number)
            atom.SetAtomMapNum(0)
    if not mol.GetStereoGroups() and any(atom.GetChiralTag() in (
            Chem.ChiralType.CHI_TETRAHEDRAL_CW, Chem.ChiralType.CHI_TETRAHEDRAL_CCW) for atom in mol.GetAtoms()):
        # A SMILES-specified stereocenter is absolute unless enhanced stereo says otherwise.
        mol.SetIntProp("_MolFileChiralFlag", 1)
    block = Chem.MolToMolBlock(mol, forceV3000=True)
    if custom_labels:
        # RDKit serializes mapped dummy atoms as unquoted "R" in V3000; normalize to "*" for Ketcher.
        out = []
        in_atoms = False
        for line in block.splitlines():
            stripped = line.strip()
            if stripped == "M  V30 BEGIN ATOM":
                in_atoms = True
            elif stripped == "M  V30 END ATOM":
                in_atoms = False
            elif in_atoms and (match := V3000_ATOM_LINE.match(line)) and match[3] == "R":
                line = f"{match[1]}{match[2]} *{match[4]}"
            out.append(line)
        block = "\n".join(out) + ("\n" if block.endswith("\n") else "")
    return block, custom_labels


def draft_figure_molfile(mol, x_sites, *, substituent=False):
    molfile, _ = draft_figure_molfile_with_labels(mol, x_sites, substituent=substituent)
    return molfile


def format_svg_variable_label(label, *, compact=False):
    if re.fullmatch(RING_LABEL, label):
        # RDKit lays out bytes, not Chinese glyphs. Reserve a single two-letter
        # atom label so bond ends, highlights and the viewport still fit.
        return "Ww"
    if compact and (match := re.fullmatch(r"([A-Za-z]+)(\d+)([a-zA-Z]*)", label)):
        return f"{match[1]}<sub>{match[2]}{match[3]}</sub>"
    return label


def draw_variable_labels(mol, options, *, x1=False, x_sites=0):
    prepare_formula_layout(mol, x_sites)
    for index, number in linked_scaffold_notes(mol).items():
        mol.GetAtomWithIdx(index).SetProp("atomNote", number)
    if x_sites > 2:
        options.maxFontSize = min(options.maxFontSize, 18)
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum():
            label = site_display_name(atom)
            options.atomLabels[atom.GetIdx()] = format_svg_variable_label(label, compact=x_sites > 2)
    for number, atom in atom_variable_positions(mol, x_sites or int(x1), drawing=True).items():
        options.atomLabels[atom.GetIdx()] = f"X<sub>{number}</sub>" if x_sites > 2 else f"X{number}"


FRAGMENT_CUT_FRACTION = 0.76


def substituent_variable_label(atom):
    if atom.GetAtomicNum() == 0 and atom.HasProp("atomLabel"):
        label = custom_variable_label(atom)
        if label and not re.fullmatch(r"R[1-9]\d*", label):
            return label
    return ""


def prepare_substituent_depiction(mol):
    depiction = Chem.Mol(mol)
    attachments = sorted((atom.GetAtomMapNum(), atom.GetIdx(), atom.GetNeighbors()[0].GetIdx())
                         for atom in depiction.GetAtoms() if atom.GetAtomicNum() == 0
                         and atom.GetAtomMapNum() > 0 and atom.GetDegree() == 1
                         and not substituent_variable_label(atom)
                         and (atom.GetNeighbors()[0].GetAtomicNum() != 0 or atom.GetNeighbors()[0].GetDegree() == 1))
    for atom in depiction.GetAtoms():
        atom.SetAtomMapNum(0)
    for _, index, _ in attachments:
        depiction.GetAtomWithIdx(index).SetIsotope(0)
    rdDepictor.Compute2DCoords(depiction)
    if len(attachments) > 1:
        conformer = depiction.GetConformer()
        cuts = []
        for _, end, neighbor in attachments:
            start = conformer.GetAtomPosition(neighbor)
            delta = conformer.GetAtomPosition(end) - start
            cuts.append(start + delta * FRAGMENT_CUT_FRACTION)

        def projection(point, angle):
            return point.x * cos(angle) - point.y * sin(angle)

        if len(cuts) == 2:
            direction = cuts[1] - cuts[0]
            if abs(direction.x) >= 0.65 * hypot(direction.x, direction.y):
                angle = 0 if direction.x >= 0 else pi
            else:
                angle = -atan2(direction.y, direction.x)
        else:
            # Give the cut marks distinct horizontal positions while preserving stereochemistry.
            def separation(angle):
                positions = sorted(projection(cut, angle) for cut in cuts)
                return min(right - left for left, right in zip(positions, positions[1:]))

            angle = max((step * pi / 36 for step in range(36)), key=separation)
        for index in range(depiction.GetNumAtoms()):
            point = conformer.GetAtomPosition(index)
            conformer.SetAtomPosition(index, (projection(point, angle), point.x * sin(angle) + point.y * cos(angle), 0))
        attachments = [site for _, site in sorted(zip((projection(cut, angle) for cut in cuts), attachments))]
    return depiction, attachments


@lru_cache(maxsize=2048)
def fragment_endpoint_order(smiles):
    """Match the left-to-right order of the visible cut marks."""
    mol = molecule(smiles)
    if mol is None:
        return ()
    _, attachments = prepare_substituent_depiction(mol)
    return tuple(site for site, _, _ in attachments)


def draw_substituent(drawer, mol, *, highlight=None):
    """Use cut-bond marks for mapped attachment atoms in the fragment drawing."""
    depiction, attachments = prepare_substituent_depiction(mol)
    options = drawer.drawOptions()
    options.padding = 0.17
    cuts = {index for _, index, _ in attachments}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0 and (site := atom.GetAtomMapNum()):
            index = atom.GetIdx()
            label = substituent_variable_label(atom) or f"R{site}"
            options.atomLabels[index] = "" if index in cuts else format_svg_variable_label(label)
    drawer.DrawMolecule(depiction, highlightAtoms=highlight or [])
    black = (0., 0., 0.)
    drawer.SetColour(black)
    # The cross mark is separate from the original bond, preserving bond order
    # and any wedge used to describe the fragment's stereochemistry.
    for _, index, attached in attachments:
        end, start = drawer.GetDrawCoords(index), drawer.GetDrawCoords(attached)
        dx, dy = end.x - start.x, end.y - start.y
        length = (dx * dx + dy * dy) ** 0.5
        if not length:
            continue
        ux, uy = dx / length, dy / length
        cx, cy = start.x + FRAGMENT_CUT_FRACTION * dx, start.y + FRAGMENT_CUT_FRACTION * dy
        half_width = min(14.0, 0.40 * length)
        p1 = Point2D(cx + uy * half_width, cy - ux * half_width)
        p2 = Point2D(cx - uy * half_width, cy + ux * half_width)
        drawer.DrawWavyLine(p1, p2, black, black, 6, min(2.4, 0.09 * length), True)


def ring_labels(mol):
    return {atom.GetIdx(): name for atom in mol.GetAtoms()
            if (name := custom_variable_label(atom)) and re.fullmatch(RING_LABEL, name)}


def ring_label_boxes(drawing, names):
    """Follow RDKit's exact glyph positions, including west-facing and internal sites.

    The SVG and Cairo renderers use the same FreeType layout. Only paths owned
    by the target atom are labels. Bonds and highlighted circles stay in place.
    """
    for index, name in names.items():
        paths = re.findall(rf"<path class='atom-{index}' d='[^']+' fill='[^']+'\s*/>", drawing)
        if len(paths) != 2:
            raise ValueError(f"无法可靠定位 {name} 的图示，请核对通式。")
        positions = [(float(x),float(y)) for path in paths
                     for x,y in re.findall(r"[ML] (-?[\d.]+) (-?[\d.]+)", path)]
        xs, ys = zip(*positions)
        bounds = min(xs),min(ys),max(xs),max(ys)
        yield index, name, paths, bounds


def _svg_ring_labels(drawing, names):
    for index, name, paths, (left,top,right,bottom) in ring_label_boxes(drawing,names):
        size = min((right-left)/1.85, (bottom-top)*1.15)
        text = (f"<text class='atom-{index}' x='{(left+right)/2:.2f}' y='{(top+bottom)/2:.2f}' "
                f"text-anchor='middle' dominant-baseline='central' font-size='{size:.2f}' "
                f"font-family='Microsoft YaHei, SimHei, sans-serif'>{name}</text>")
        drawing = drawing.replace(paths[0], text, 1).replace(paths[1], "", 1)
    return drawing


@lru_cache(maxsize=4096)
def _svg_cached(smiles, highlight_key, width, height, monochrome, x1, x_sites, substituent):
    mol = molecule(smiles) or draft_smiles_molecule(smiles, auto_number=True)
    if not mol:
        raise ValueError("无法绘制结构。")
    drawer = rdMolDraw2D.MolDraw2DSVG(width, height)
    options = drawer.drawOptions()
    if monochrome:
        options.useBWAtomPalette()
    options.clearBackground = False
    options.padding = 0.09
    options.bondLineWidth = 1.75
    visible = [idx for idx in highlight_key if 0 <= idx < mol.GetNumAtoms()]
    if substituent:
        draw_substituent(drawer, mol, highlight=visible)
    else:
        draw_variable_labels(mol, options, x1=x1, x_sites=x_sites)
        drawer.DrawMolecule(mol, highlightAtoms=visible)
    drawer.FinishDrawing()
    drawing = _svg_ring_labels(drawer.GetDrawingText(), ring_labels(mol))
    if monochrome and not visible:
        # RDKit can color individual annotations outside the atom palette.
        for color in set(re.findall(r"#[0-9a-fA-F]{6}\b", drawing)):
            if not color[1:3] == color[3:5] == color[5:7]:
                drawing = drawing.replace(color, "#000000")
    return drawing


def svg(smiles, highlight=None, width=340, height=205, *, monochrome=False, x1=False, x_sites=0,
        substituent=False):
    key = tuple(highlight) if highlight else ()
    return _svg_cached(str(smiles), key, int(width), int(height), bool(monochrome), bool(x1), int(x_sites),
                       bool(substituent))


def svg_cache_info():
    info = _svg_cached.cache_info()
    return {"hits": info.hits, "misses": info.misses, "size": info.currsize, "maxsize": info.maxsize}


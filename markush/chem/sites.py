"""Draft atom labels, variable sites, serialization and validation."""
from markush.errors import InvalidInput
import re
from collections import Counter
from itertools import count
from rdkit import Chem, rdBase
from .inputs import molecule


ATOM_VALUES = {"CH": 6, "N": 7}
ELEMENT_VALUES = {**ATOM_VALUES, "C": 6, "O": 8, "S": 16}
ATOM_VARIABLE = re.compile(r"^X(\d+)=(.*)$")
LINKED_R_VALUE = re.compile(r"^(R[1-9][0-9]*)=(.+)$")
POSITION_IMPORT_HELP = ("检测到外部可变连接键，不能按固定位置导入。请先把每个连接端画在一个具体原子上，"
                        "再用“设置可变连接位点”标明允许位置。")


def x1_atom(atom):
    """A neutral aromatic CH or pyridine-like N without an external bond."""
    number = atom.GetAtomicNum()
    return (number in (6, 7) and atom.GetIsAromatic() and atom.GetDegree() == 2
            and not (atom.GetFormalCharge() or atom.GetNumRadicalElectrons() or atom.GetIsotope())
            and atom.GetTotalNumHs() == (1 if number == 6 else 0)
            and all(bond.GetIsAromatic() for bond in atom.GetBonds()))


def atom_variable_count(group):
    return group.get("x_sites") or int(group.get("x1", False))


def checked_atom_sites(mol, choices):
    """Bind only explicitly declared X positions. R ports have a separate numbering space."""
    count = len(choices or {})
    if count > 12 or set(choices or {}) != {f"X{i}" for i in range(1, count + 1)}:
        raise InvalidInput("请从 X1 开始连续设置原子变量，最多 12 个。")
    mapped = {a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomicNum() and a.GetAtomMapNum()}
    if mapped != set(range(1, count + 1)):
        missing = sorted(set(range(1, count + 1)) - mapped)
        extra = sorted(mapped - set(range(1, count + 1)))
        detail = ((" 缺少位置 " + "、".join(f"X{i}" for i in missing)) if missing else "")
        if extra:
            detail += " 未定义的原子映射号 " + "、".join(map(str, extra[:12]))
        raise InvalidInput("请为每个标记的骨架原子设置对应的 X 取值。" + detail)
    return atom_variable_positions(mol, count, atom_choices=choices)


def atom_variable_positions(core, count, *, atom_choices=None, drawing=False):
    if atom_choices is not None and (set(atom_choices) != {f"X{i}" for i in range(1, count+1)}
            or any(not values or len(set(values)) != len(values)
                   or any(value not in ELEMENT_VALUES for value in values) for values in atom_choices.values())):
        raise InvalidInput("原子选项须逐一对应全部 X 位，且仅含已定义的元素取值。")
    positions = {}
    for atom in core.GetAtoms():
        number = atom.GetAtomMapNum()
        if not atom.GetAtomicNum() or not 1 <= number <= count:
            continue
        if number in positions:
            raise InvalidInput(f"X{number} 重复定义。")
        if atom_choices is not None:
            allowed = {ELEMENT_VALUES[value] for value in atom_choices[f"X{number}"]}
            if atom.GetAtomicNum() not in allowed or atom.GetFormalCharge() or atom.GetIsotope():
                raise InvalidInput(f"X{number} 的基准原子不符合已定义的元素选项。")
        elif not drawing and (not x1_atom(atom) or atom.GetAtomicNum() != 6):
            raise InvalidInput(f"X{number} 必须对应一个独立的芳环 CH 位置。")
        positions[number] = atom
    for number in range(1, count + 1):
        if number not in positions:
            raise InvalidInput(f"骨架缺少 X{number} 的 [cH:{number}] 芳环位置。")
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
        raise InvalidInput("骨架须连续，或由两个各有 R 位的部分组成。两个部分须通过同组片段连接。")


def labels(mol, core=False):
    counts = Counter()
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        site = atom.GetAtomMapNum()
        if site < 1:
            raise InvalidInput("连接原子缺少 R 位编号，例如 R3 对应 [*:3]。")
        if atom.GetDegree() != 1:
            raise InvalidInput(f"R{site} 的连接尚未定义为可回拼的片段。请明确变量的联合结构和接回位置。")
        if core and atom.GetNeighbors()[0].GetAtomicNum() == 0:
            raise InvalidInput(f"R{site} 直接连接另一个变量。请明确它们的联合结构及与骨架的连接位置。")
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
            raise InvalidInput("中文位点名只支持环A至环Z，请检查变量名。")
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


def _verify_drawn_connections(source, text, *, params=None):
    """Follow the writer's atom permutation, including labels on symmetric anchors."""
    import json

    parsed = molecule(text)
    if params is not None or not source.HasProp("_smilesAtomOutputOrder"):
        # The CX writer operates on an internal copy. Do not reuse an earlier traversal.
        Chem.MolToSmiles(source, params or Chem.SmilesWriteParams())
    order = json.loads(source.GetProp("_smilesAtomOutputOrder"))
    failure = "通式转换后无法还原原图，已暂停预览。请核对变量编号、连接端点和环内键型。"
    if (not parsed or parsed.GetNumAtoms() != source.GetNumAtoms()
            or parsed.GetNumBonds() != source.GetNumBonds() or len(order) != source.GetNumAtoms()):
        raise InvalidInput(failure)

    def signature(a):
        return (a.GetAtomicNum(), a.GetIsotope(), a.GetAtomMapNum(), a.GetFormalCharge(),
                site_display_name(a) if not a.GetAtomicNum() else None)

    for after, before in enumerate(order):
        atom = source.GetAtomWithIdx(before)
        if signature(atom) != signature(parsed.GetAtomWithIdx(after)):
            raise InvalidInput(failure)
    for b in parsed.GetBonds():
        original = source.GetBondBetweenAtoms(order[b.GetBeginAtomIdx()], order[b.GetEndAtomIdx()])
        if not original or (original.GetBondType(), original.IsInRing()) != (b.GetBondType(), b.IsInRing()):
            raise InvalidInput(failure)


def serialize_draft_mol(mol, *, verify_connections=False):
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
    # Implicit aromatic bonds next to two or more wildcard atoms may be read
    # back as a different, non-aromatic ring. Protect every normalization pass,
    # including concrete X variants, not just the initial canvas conversion.
    aromatic_site = any(not a.GetAtomicNum() and a.GetIsAromatic() for a in cleaned.GetAtoms())
    params = Chem.SmilesWriteParams()
    for explicit in (False, True):
        params.allBondsExplicit = explicit
        if has_custom:
            text = Chem.MolToCXSmiles(cleaned, params, Chem.CXSmilesFields.CX_ATOM_LABELS)
        else:
            text = Chem.MolToSmiles(cleaned, params)
        if verify_connections or aromatic_site:
            try:
                _verify_drawn_connections(cleaned, text, params=params if has_custom else None)
            except ValueError:
                if not explicit and aromatic_site:
                    continue
                raise
        return text


def read_molfile_with_custom_labels(molfile, *, original_isotopes=None, auto_number=True):
    """Parse V3000/V2000 molfiles preserving R-groups, custom variable labels, and encoded site ports."""
    if "V3000" in molfile:
        logical = re.sub(r"-\r?\nM  V30 ", "", molfile)
        if re.search(r"^M  V30 .*\b(?:ENDPTS\s*=|ATTACH\s*=\s*ANY\b)", logical, re.M | re.I):
            raise InvalidInput(POSITION_IMPORT_HELP)
    if re.search(r"\bRGROUPS=\(\s*(?:[2-9]|[1-9]\d+)\s", molfile):
        raise InvalidInput("同一个连接位置只能指定一个 R 编号。请把相连的变量画成不同的 R 位。")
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
                raise InvalidInput("中文位点名只支持环A至环Z，请检查变量名。")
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
                raise InvalidInput("请保留原有的 R 位编号。")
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
    if separator and re.search(r"(?:^|,)\s*m:\d+:", annotations):
        raise InvalidInput(POSITION_IMPORT_HELP)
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
                    raise InvalidInput("同一变量位置有两个不同的名称，请核对 SMILES 和附加标签。")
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
                raise InvalidInput("环变量名只能标在通式中的变量位置，不能替换真实元素。")
            continue
        if match := re.fullmatch(r"_?R([1-9]\d*)", raw_label):
            number = int(match[1])
            if number > 2_147_483_647:
                raise InvalidInput("R 位编号过大。")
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
        raise InvalidInput("无法解析通式 SMILES。请检查括号配对、环编号与键型；R 位可写作 [*:1]、[R1]、R1、* 或直接粘贴 ChemDraw SMILES。")
    return serialize_draft_mol(mol)


def draft_attachment_atoms(mol):
    sites = {}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        site = atom.GetAtomMapNum()
        if site < 1:
            raise InvalidInput("请给每个连接原子指定 R 位编号，例如 R3 对应 [*:3]。")
        if site in sites:
            raise InvalidInput(f"R{site} 重复出现。当前通式中每个 R 编号只能对应一个位置。")
        if not atom.GetDegree():
            raise InvalidInput(f"R{site} 尚未连接到结构上。")
        sites[site] = atom
    return sites


def validate_draft_site_names(sites, x_sites=0):
    names = set()
    reserved_x = {f"X{i}" for i in range(1, x_sites + 1)}
    for atom in sites.values():
        name = site_display_name(atom)
        if name in reserved_x:
            raise InvalidInput(f"变量 {name} 与通式中的原子变量 {name} 重复，请改用其他变量名（例如 X{x_sites + 1}、Y1、Ra）。")
        if name in names:
            raise InvalidInput(f"变量 {name} 重复出现。当前通式中每个变量名只能对应一个位置。")
        names.add(name)


def draft_formula_molfile_to_smiles(molfile):
    mol = read_molfile_with_custom_labels(molfile)
    if mol is None:
        raise InvalidInput("请绘制有效的通式，检查原子、连接键和变量位置。")
    return validated_formula_smiles(mol)


def validated_formula_smiles(mol, x_sites=0):
    validate_core_components(mol)
    validate_draft_site_names(draft_attachment_atoms(mol), x_sites)
    smiles = serialize_draft_mol(mol, verify_connections=True)
    if len(smiles) > 4000:
        raise InvalidInput("通式超出 SMILES 长度限制。")
    return smiles

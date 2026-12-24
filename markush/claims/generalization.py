"""Deterministic RDKit upper-generalization (L4 -> L3/L2) rule engine.

Implements the four-layer patent substituent generalization rules loaded from
``markush/assets/generalization_rules.json`` (with optional user overrides):
- L1: Top-level summary definition ("其中，...") for IP review
- L2: Chemical categories (halogen, alkyl, cycloalkyl, heterocycle, heteroaryl, ...)
- L3: Ranged/tiered categories strictly supported by observed L4 fragments
- L4: Verified concrete fragments extracted in Stage 1

Key invariants:
- ``l3_without_support`` (categories with zero observed support) are NEVER emitted in draft text.
- ``suggest`` (common members for reference) are NEVER emitted in draft text.
- Ring categories pick a SINGLE tier per variable based on the maximum ring-system atom count.
- Fused heteroaryls prioritize ``heteroaryl`` over ``carboaryl``.
- Direction-sensitive groups (sulfonyl via S, amido via N, acyl via carbonyl C, sulfoximine)
  are strictly distinguished; non-default-table groups are flagged for human confirmation.
- Divalent/bridging groups use "亚" nomenclature (C1-C6亚烷基, 4-7元亚杂环基, C6-C10亚芳基, ...).
- Deuterated alkyls are expressed via optional-deuteration sentence phrasing rather than a
  standalone L3 category.
- Nested substitution permissions ("所述 ... 任选地被 Rxa 取代") are preserved.
"""

from collections import Counter, defaultdict
import copy
import json
from pathlib import Path
import re

from rdkit import Chem

from markush.chemistry import (
    LINKED_R_VALUE,
    core_site_labels,
    is_atom_variable,
    molecule,
)
from .upper_layering import HYDROGEN, UPPER_PORT, join_branch, normalized_fragment, option_values


DEFAULT_RULES_PATH = Path(__file__).resolve().parents[1] / "assets" / "generalization_rules.json"
HALOGENS = {9, 17, 35, 53}
HALOGEN_NAMES = {9: "氟", 17: "氯", 35: "溴", 53: "碘"}
HETERO_ELEMENT_NAMES = {7: "N", 8: "O", 16: "S"}
HETERO_ELEMENT_ZH = {7: "氮", 8: "氧", 16: "硫"}

CONNECTION_MODE_LABELS = {
    "ring_C": "环碳直接连接",
    "ring_N": "环氮直接连接",
    "ring_hetero": "环杂原子直接连接",
    "linker_ring": "经非环链连接环系",
    "acyclic_C": "非环碳连接",
    "O": "氧原子连接",
    "N": "氮原子连接",
    "S": "硫原子连接",
    "halogen": "卤素直接连接",
    "cyano": "氰基连接",
    "acyl": "羰基碳连接",
    "other": "其他连接方式",
}

DRAFT_REVIEW_MARKER = (
    "〔待审核草案——以下“其中”段上位定义为基于上位概括规则库自动起草，未经 IP 定稿确认；定稿后删除本标注〕。"
)

_PARSE_KEEP_H = Chem.SmilesParserParams()
_PARSE_KEEP_H.removeHs = False
_PARSE_KEEP_H.parseName = False


def default_rule_config():
    return json.loads(DEFAULT_RULES_PATH.read_text(encoding="utf-8"))


def _compile_rule_set(config=None):
    """Compile a JSON rule configuration into fast lookup tables and compiled SMARTS queries."""
    raw = copy.deepcopy(config) if config is not None else default_rule_config()
    l2_list = raw.get("l2_rules") or []
    l3_list = raw.get("l3_rules") or []
    custom_list = raw.get("custom_rules") or []

    l3_by_id = {}
    tiers = defaultdict(list)
    for item in l3_list:
        entry = {
            "id": str(item["id"]),
            "l2": str(item.get("requires") or item.get("l2") or ""),
            "name": str(item["name"]),
            "divalent_name": str(item.get("divalent_name") or ""),
            "order": int(item.get("order", 99)),
            "substitutable": bool(item.get("substitutable", True)),
            "family": item.get("family"),
            "constraint": dict(item.get("constraint") or {}),
            "suggest": list(item.get("suggest") or ()),
        }
        l3_by_id[entry["id"]] = entry
        if entry["family"]:
            c = entry["constraint"]
            low = int(c.get("min_ring", 1))
            high = int(c.get("max_ring", 20))
            tiers[entry["family"]].append((low, high, entry["id"]))
    for family in tiers:
        tiers[family].sort(key=lambda row: (row[1], row[0]))

    compiled_custom = []
    for item in custom_list:
        smarts = str(item.get("smarts") or "").strip()
        if not smarts:
            continue
        query = Chem.MolFromSmarts(smarts)
        if query is None:
            continue
        cid = str(item["id"])
        entry = {
            "id": cid,
            "l2": str(item.get("requires") or cid),
            "name": str(item["name"]),
            "divalent_name": str(item.get("divalent_name") or ""),
            "order": int(item.get("order", 70)),
            "substitutable": bool(item.get("substitutable", True)),
            "family": None,
            "constraint": dict(item.get("constraint") or {}),
            "suggest": list(item.get("suggest") or ()),
            "smarts": smarts,
            "query": query,
        }
        compiled_custom.append(entry)
        l3_by_id[cid] = entry

    return {
        "raw": raw,
        "l2_count": len(l2_list),
        "l3_count": len(l3_list) + len(compiled_custom),
        "l3_by_id": l3_by_id,
        "tiers": dict(tiers),
        "custom": compiled_custom,
    }


DEFAULT_COMPILED = _compile_rule_set()
L2_CATALOG = tuple(DEFAULT_COMPILED["raw"]["l2_rules"])
L3_RULES = DEFAULT_COMPILED["l3_by_id"]


def validate_rule_config(config):
    """Validate user-edited rule library JSON before saving or re-running."""
    if not isinstance(config, dict):
        raise ValueError("规则库必须是 JSON 对象。")
    l3_rules = config.get("l3_rules")
    if not isinstance(l3_rules, list) or not l3_rules:
        raise ValueError("规则库必须包含非空的 l3_rules 列表。")
    seen_ids = set()
    for index, rule in enumerate(l3_rules, 1):
        if not isinstance(rule, dict):
            raise ValueError(f"l3_rules 第 {index} 项格式无效。")
        rid = str(rule.get("id") or "").strip()
        name = str(rule.get("name") or "").strip()
        if not rid or not name:
            raise ValueError(f"l3_rules 第 {index} 项缺少 id 或 name。")
        if rid in seen_ids:
            raise ValueError(f"l3_rules 存在重复的规则 id：{rid}。")
        seen_ids.add(rid)
        constraint = rule.get("constraint") or {}
        if not isinstance(constraint, dict):
            raise ValueError(f"规则 {rid} 的 constraint 必须是对象。")
        for key in ("min_carbons", "max_carbons", "min_ring", "max_ring"):
            if key in constraint and constraint[key] is not None:
                val = constraint[key]
                if not isinstance(val, int) or val < 0:
                    raise ValueError(f"规则 {rid} 的 {key} 必须是非负整数。")
        if "min_carbons" in constraint and "max_carbons" in constraint:
            if constraint["min_carbons"] > constraint["max_carbons"]:
                raise ValueError(f"规则 {rid} 的 min_carbons 不能大于 max_carbons。")
        if "min_ring" in constraint and "max_ring" in constraint:
            if constraint["min_ring"] > constraint["max_ring"]:
                raise ValueError(f"规则 {rid} 的 min_ring 不能大于 max_ring。")

    custom_rules = config.get("custom_rules", [])
    if not isinstance(custom_rules, list):
        raise ValueError("custom_rules 必须是列表。")
    for index, rule in enumerate(custom_rules, 1):
        if not isinstance(rule, dict):
            raise ValueError(f"custom_rules 第 {index} 项格式无效。")
        rid = str(rule.get("id") or "").strip()
        name = str(rule.get("name") or "").strip()
        smarts = str(rule.get("smarts") or "").strip()
        if not rid or not name or not smarts:
            raise ValueError(f"custom_rules 第 {index} 项必须填写 id、name 和 smarts。")
        if rid in seen_ids:
            raise ValueError(f"custom_rules 存在重复的规则 id：{rid}。")
        seen_ids.add(rid)
        if Chem.MolFromSmarts(smarts) is None:
            raise ValueError(f"自定义规则 {rid} 的 SMARTS 语法无效：{smarts}")
    return _compile_rule_set(config)["raw"]


def load_rule_config(data_root=None):
    if data_root is not None:
        override = Path(data_root) / "generalization-rules.json"
        if override.exists():
            try:
                return validate_rule_config(json.loads(override.read_text(encoding="utf-8")))
            except (ValueError, OSError, json.JSONDecodeError):
                pass
    return default_rule_config()


def save_rule_config(data_root, config):
    validated = validate_rule_config(config)
    target = Path(data_root) / "generalization-rules.json"
    from tempfile import NamedTemporaryFile
    with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        pending.write_text(json.dumps(validated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
    return validated


def _parse_fragment(smiles):
    if not smiles:
        return None
    with Chem.rdBase.BlockLogs():
        return Chem.MolFromSmiles(smiles, _PARSE_KEEP_H)


def _strip_regular_hydrogens(mol):
    """Remove explicit 1H while keeping deuterium ([2H]) and dummy atoms."""
    editable = Chem.RWMol(mol)
    remove = [
        atom.GetIdx()
        for atom in editable.GetAtoms()
        if atom.GetAtomicNum() == 1 and atom.GetIsotope() == 0
    ]
    for idx in sorted(remove, reverse=True):
        editable.RemoveAtom(idx)
    cleaned = editable.GetMol()
    try:
        Chem.SanitizeMol(cleaned)
    except (ValueError, RuntimeError):
        return None
    return cleaned


def _fragment_sites(smiles):
    return tuple(sorted({int(site) for site in re.findall(r"\[(?:\d+)?\*:(\d+)\]", smiles or "")}))


def _is_terminal_double_oxygen(atom, parent_idx):
    if atom.GetAtomicNum() != 8 or atom.GetDegree() != 1:
        return False
    bond = atom.GetBonds()[0]
    return bond.GetOtherAtomIdx(atom.GetIdx()) == parent_idx and bond.GetBondType() == Chem.BondType.DOUBLE


def _is_carbonyl_carbon(atom, exclude_idx):
    if atom.GetAtomicNum() != 6:
        return False
    for neighbor in atom.GetNeighbors():
        if neighbor.GetIdx() == exclude_idx:
            continue
        if _is_terminal_double_oxygen(neighbor, atom.GetIdx()):
            return True
    return False


def _connected_ring_systems(atom_rings):
    """Group rings into connected ring systems (fused / spiro / bridged)."""
    remaining = [set(ring) for ring in atom_rings]
    systems = []
    while remaining:
        current = remaining.pop(0)
        changed = True
        while changed:
            changed = False
            rest = []
            for ring in remaining:
                if current & ring:
                    current |= ring
                    changed = True
                else:
                    rest.append(ring)
            remaining = rest
        systems.append(current)
    return systems


def _benzo_fused_heterocycle_size(mol, atom_rings):
    """Detect benzene ring(s) fused to non-aromatic heterocycle(s).

    Returns the non-benzene heterocycle atom count (including shared fusion atoms,
    e.g., tetrahydroquinoline = 6, indoline = 5), or None if not benzo-fused heterocycle.
    """
    benzene_rings = []
    non_aromatic_hetero_rings = []
    for ring in atom_rings:
        atoms = [mol.GetAtomWithIdx(i) for i in ring]
        all_aromatic = all(atom.GetIsAromatic() for atom in atoms)
        has_hetero = any(atom.GetAtomicNum() != 6 for atom in atoms)
        if all_aromatic and not has_hetero and len(ring) == 6:
            benzene_rings.append(set(ring))
        elif not all_aromatic and has_hetero:
            non_aromatic_hetero_rings.append(set(ring))
        elif all_aromatic and has_hetero:
            return None
        else:
            non_aromatic_hetero_rings.append(set(ring))

    if not benzene_rings or not non_aromatic_hetero_rings:
        return None
    benzene_union = set().union(*benzene_rings)
    hetero_union = set().union(*non_aromatic_hetero_rings)
    if len(benzene_union & hetero_union) < 2:
        return None
    if not any(mol.GetAtomWithIdx(i).GetAtomicNum() != 6 for i in hetero_union):
        return None
    return len(hetero_union)


def _ring_heteroatom_stats(mol, ring_system):
    counts = Counter(
        mol.GetAtomWithIdx(i).GetAtomicNum()
        for i in ring_system
        if mol.GetAtomWithIdx(i).GetAtomicNum() != 6
    )
    if not counts:
        return None
    return {
        "count": sum(counts.values()),
        "elements": sorted(HETERO_ELEMENT_NAMES.get(num, str(num)) for num in counts),
    }


def _format_heteroatom_note(rows):
    stats = [row.get("heteroatoms") for row in rows if row.get("heteroatoms")]
    if not stats:
        return ""
    counts = sorted({item["count"] for item in stats})
    elements = sorted({elem for item in stats for elem in item["elements"]})
    if not elements:
        return ""
    if len(counts) == 1:
        count_text = str(counts[0])
    elif len(counts) == 2 and counts[1] == counts[0] + 1:
        count_text = f"{counts[0]}或{counts[1]}"
    else:
        count_text = f"{counts[0]}至{counts[-1]}"
    if len(elements) == 1 and elements[0] in {"N", "O", "S"}:
        zh = {"N": "氮", "O": "氧", "S": "硫"}[elements[0]]
        return f"含{count_text}个环{zh}原子"
    return f"含{count_text}个选自{'、'.join(elements)}的环杂原子"


def _connection_mode(mol, root, has_rings):
    atomic = root.GetAtomicNum()
    if root.IsInRing():
        if atomic == 6:
            return "ring_C"
        if atomic == 7:
            return "ring_N"
        return "ring_hetero"
    if has_rings:
        return "linker_ring"
    if atomic in HALOGENS:
        return "halogen"
    if atomic == 8:
        return "O"
    if atomic == 7:
        return "N"
    if atomic == 16:
        return "S"
    if atomic == 6:
        if _is_carbonyl_carbon(root, -1):
            return "acyl"
        if any(
            nbr.GetAtomicNum() == 7 and mol.GetBondBetweenAtoms(root.GetIdx(), nbr.GetIdx()).GetBondType() == Chem.BondType.TRIPLE
            for nbr in root.GetNeighbors()
        ):
            return "cyano"
        return "acyclic_C"
    return "other"


def _extract_sub_fragment(mol, cut_bond, keep_atom_idx):
    try:
        pieces = Chem.FragmentOnBonds(mol, [cut_bond.GetIdx()], dummyLabels=[(0, 0)])
        frags = Chem.GetMolFrags(pieces, asMols=True, fragsMolAtomMapping=(mapping := []))
    except (ValueError, RuntimeError):
        return None
    for frag, atom_map in zip(frags, mapping):
        if keep_atom_idx in atom_map:
            for atom in frag.GetAtoms():
                if atom.GetAtomicNum() == 0:
                    atom.SetAtomMapNum(1)
            return Chem.MolToSmiles(frag, isomericSmiles=True, canonical=True)
    return None


def _carbon_rule_ok(rule_set, rule_id, carbons):
    rule = rule_set["l3_by_id"].get(rule_id)
    if not rule:
        return False
    c = rule.get("constraint") or {}
    low = int(c.get("min_carbons", 1))
    high = int(c.get("max_carbons", 6))
    return low <= carbons <= high


def _ring_rule_ok(rule_set, rule_id, ring_atoms):
    rule = rule_set["l3_by_id"].get(rule_id)
    if not rule:
        return False
    c = rule.get("constraint") or {}
    low = int(c.get("min_ring", 1))
    high = int(c.get("max_ring", 20))
    return low <= ring_atoms <= high


def _tier_for(family, value, rule_set=None):
    rs = rule_set or DEFAULT_COMPILED
    for low, high, rule_id in rs["tiers"].get(family, ()):
        if low <= value <= high:
            return rule_id
    return None


def _match_custom_rule(mol, rule_set, carbons, ring_atoms):
    for entry in rule_set["custom"]:
        if not mol.HasSubstructMatch(entry["query"]):
            continue
        c = entry.get("constraint") or {}
        if "min_carbons" in c and carbons < int(c["min_carbons"]):
            continue
        if "max_carbons" in c and carbons > int(c["max_carbons"]):
            continue
        if "min_ring" in c and ring_atoms < int(c["min_ring"]):
            continue
        if "max_ring" in c and ring_atoms > int(c["max_ring"]):
            continue
        return entry
    return None


def _classify_divalent(raw, smiles, rule_set):
    """Classify a two-port (divalent/bridging) fragment using '亚' nomenclature."""
    mol = _strip_regular_hydrogens(raw)
    if mol is None:
        return {
            "smiles": smiles, "kind": "divalent", "covered": False, "is_h": False,
            "reason": "二价片段化学价态无法校验，需人工确认。", "connection_mode": "other",
        }
    ports = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(ports) != 2 or any(p.GetDegree() != 1 or p.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE for p in ports):
        return {
            "smiles": smiles, "kind": "divalent", "covered": False, "is_h": False,
            "reason": "多价/非单键桥接基团（应使用“亚”系命名，需人工确认范围与连接方向）。",
            "connection_mode": "other",
        }

    # Cap the second port with H and normalize first port to [*:1] to inspect the core.
    copy_mol = Chem.RWMol(mol)
    p1_idx, p2_idx = ports[0].GetIdx(), ports[1].GetIdx()
    copy_mol.GetAtomWithIdx(p1_idx).SetAtomMapNum(1)
    copy_mol.GetAtomWithIdx(p2_idx).SetAtomMapNum(UPPER_PORT)
    capped = join_branch(copy_mol.GetMol(), HYDROGEN[UPPER_PORT])
    if not capped:
        return {
            "smiles": smiles, "kind": "divalent", "covered": False, "is_h": False,
            "reason": "二价基团无法规范化，需人工确认“亚”系命名。", "connection_mode": "other",
        }
    base_info = classify_fragment(capped, rule_set=rule_set)
    l3_id = base_info.get("l3")
    l3_rule = rule_set["l3_by_id"].get(l3_id) if l3_id else None
    if base_info.get("covered") and l3_rule and l3_rule.get("divalent_name"):
        return {
            **base_info,
            "smiles": smiles,
            "kind": "divalent",
            "divalent": True,
        }
    return {
        "smiles": smiles, "kind": "divalent", "covered": False, "is_h": False,
        "reason": "复杂二价/桥接基团（应使用“亚”系命名，不在默认范围表，需人工确认）。",
        "connection_mode": "other",
    }


def classify_fragment(smiles, *, rule_set=None):
    """Classify a single (or divalent) substituent fragment SMILES into L2 / L3 / special / uncovered."""
    rs = rule_set or DEFAULT_COMPILED
    if not smiles:
        return {"smiles": smiles, "kind": "absent", "covered": True, "is_h": False}

    raw = _parse_fragment(smiles)
    if raw is None:
        return {
            "smiles": smiles, "kind": "invalid", "covered": False, "is_h": False,
            "reason": "片段结构无法解析，请人工核对。", "connection_mode": "other",
        }

    ports = [atom for atom in raw.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(ports) > 1:
        if raw.GetNumHeavyAtoms() == 0 and len(ports) == 2:
            return {"smiles": smiles, "kind": "bond", "covered": True, "is_h": False}
        if len(ports) == 2:
            return _classify_divalent(raw, smiles, rs)
        return {
            "smiles": smiles, "kind": "divalent", "covered": False, "is_h": False,
            "reason": "多连接点桥接基团，需人工确认“亚”系命名与连接方向。",
            "connection_mode": "other",
        }
    if len(ports) != 1 or ports[0].GetDegree() != 1:
        return {
            "smiles": smiles, "kind": "invalid", "covered": False, "is_h": False,
            "reason": "片段连接点不唯一，需人工核对。", "connection_mode": "other",
        }

    raw_heavy = [atom for atom in raw.GetAtoms() if atom.GetAtomicNum() > 1]
    if not raw_heavy:
        nbr = ports[0].GetNeighbors()[0]
        if nbr.GetAtomicNum() == 1 and nbr.GetIsotope() == 2:
            return {
                "smiles": smiles, "kind": "deuterium", "covered": False, "is_h": False,
                "reason": "单原子氘（D），请在上位句中用“氘”或“任选被D取代”表述。",
                "connection_mode": "other",
            }
        return {"smiles": smiles, "kind": "hydrogen", "covered": True, "is_h": True}

    mol = _strip_regular_hydrogens(raw)
    if mol is None:
        return {
            "smiles": smiles, "kind": "invalid", "covered": False, "is_h": False,
            "reason": "片段化学价态无法校验，请人工核对。", "connection_mode": "other",
        }

    port = next(atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0)
    attach_bond = port.GetBonds()[0]
    root = port.GetNeighbors()[0]
    heavy = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() > 1]
    deuteriums = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 1 and atom.GetIsotope() == 2]
    has_deuterium = bool(deuteriums)
    elements = {atom.GetAtomicNum() for atom in heavy}
    heavy_bonds = [
        bond for bond in mol.GetBonds()
        if bond.GetBeginAtom().GetAtomicNum() > 1 and bond.GetEndAtom().GetAtomicNum() > 1
    ]
    all_single = attach_bond.GetBondType() == Chem.BondType.SINGLE and all(
        bond.GetBondType() == Chem.BondType.SINGLE for bond in heavy_bonds
    )
    atom_rings = mol.GetRingInfo().AtomRings()
    mode = _connection_mode(mol, root, bool(atom_rings))
    total_carbons = sum(1 for atom in heavy if atom.GetAtomicNum() == 6)
    total_ring_atoms = len({idx for ring in atom_rings for idx in ring})

    def result(l2, l3=None, *, measure=None, measure_unit=None, family=None, deuterated=False,
               special_group=None, reason="", element_name="", heteroatoms=None):
        if l3 is None and rs["custom"]:
            custom = _match_custom_rule(mol, rs, total_carbons, total_ring_atoms)
            if custom:
                return {
                    "smiles": smiles, "kind": "substituent", "covered": True, "is_h": False,
                    "l2": custom["l2"], "l3": custom["id"], "family": None,
                    "measure": total_carbons or total_ring_atoms or None,
                    "measure_unit": "carbons" if total_carbons else None,
                    "deuterated": has_deuterium, "special_group": None, "reason": "",
                    "element_name": "", "heteroatoms": heteroatoms, "connection_mode": mode,
                }
        return {
            "smiles": smiles, "kind": "substituent", "covered": l3 is not None, "is_h": False,
            "l2": l2, "l3": l3, "family": family, "measure": measure, "measure_unit": measure_unit,
            "deuterated": deuterated, "special_group": special_group, "reason": reason,
            "element_name": element_name, "heteroatoms": heteroatoms, "connection_mode": mode,
        }

    if attach_bond.GetBondType() != Chem.BondType.SINGLE:
        return result(None, reason="非单键连接片段（如双键/亚基），需人工确认上位表述。")

    # 1. Fixed heteroatom / 0-carbon categories (no mechanical range numbers).
    if len(heavy) == 1 and not has_deuterium:
        atomic = root.GetAtomicNum()
        if atomic in HALOGENS and root.GetFormalCharge() == 0:
            return result("halogen", "halogen", element_name=HALOGEN_NAMES[atomic])
        if atomic == 8 and root.GetFormalCharge() == 0 and root.GetTotalNumHs() == 1:
            return result("hydroxy", "hydroxy")
        if atomic == 7 and root.GetFormalCharge() == 0 and root.GetTotalNumHs() == 2:
            return result("amino", "amino")
        if atomic == 16 and root.GetFormalCharge() == 0 and root.GetTotalNumHs() == 1:
            return result("mercapto", "mercapto")

    if (
        len(heavy) == 2
        and not has_deuterium
        and root.GetAtomicNum() == 6
        and len(heavy_bonds) == 1
        and heavy_bonds[0].GetBondType() == Chem.BondType.TRIPLE
        and elements == {6, 7}
    ):
        return result("cyano", "cyano")

    if any(atom.GetFormalCharge() != 0 for atom in heavy):
        return result(None, reason="含形式电荷的基团（如硝基/季铵等），不在默认范围表，需人工确认。")

    # 2. Direction-sensitive compound groups (MUST precede generic N/S/C checks).
    if root.GetAtomicNum() == 7 and not root.IsInRing():
        for nbr in root.GetNeighbors():
            if nbr.GetIdx() == port.GetIdx():
                continue
            bond = mol.GetBondBetweenAtoms(root.GetIdx(), nbr.GetIdx())
            if nbr.GetAtomicNum() == 16 and bond.GetBondType() == Chem.BondType.DOUBLE:
                if any(_is_terminal_double_oxygen(s_nbr, nbr.GetIdx()) for s_nbr in nbr.GetNeighbors()):
                    return result(
                        None, special_group="sulfoximine",
                        reason="亚砜亚胺基（经N连接，不得与磺酰基混写），不在默认范围表，需人工确认。",
                    )
    if root.GetAtomicNum() == 16 and not root.IsInRing():
        double_os = [nbr for nbr in root.GetNeighbors() if _is_terminal_double_oxygen(nbr, root.GetIdx())]
        double_ns = [
            nbr for nbr in root.GetNeighbors()
            if nbr.GetAtomicNum() == 7
            and mol.GetBondBetweenAtoms(root.GetIdx(), nbr.GetIdx()).GetBondType() == Chem.BondType.DOUBLE
        ]
        if double_os and double_ns:
            return result(
                None, special_group="sulfoximine",
                reason="亚砜亚胺基（经S连接，不得与磺酰基混写），不在默认范围表，需人工确认。",
            )
        if len(double_os) == 2 and root.GetDegree() == 4:
            double_o_idxs = {atom.GetIdx() for atom in double_os}
            other_nbrs = [
                nbr for nbr in root.GetNeighbors()
                if nbr.GetIdx() != port.GetIdx() and nbr.GetIdx() not in double_o_idxs
            ]
            if len(other_nbrs) == 1:
                sub_root = other_nbrs[0]
                cut_bond = mol.GetBondBetweenAtoms(root.GetIdx(), sub_root.GetIdx())
                if cut_bond.GetBondType() == Chem.BondType.SINGLE:
                    sub_smiles = _extract_sub_fragment(mol, cut_bond, sub_root.GetIdx())
                    sub_info = classify_fragment(sub_smiles, rule_set=rs) if sub_smiles else None
                    if sub_info and sub_info.get("l2") in {"alkyl", "deuterated_alkyl"}:
                        carbons = sub_info["measure"]
                        l3 = "c1_6_alkylsulfonyl" if _carbon_rule_ok(rs, "c1_6_alkylsulfonyl", carbons) else None
                        reason = "" if l3 else f"烷基磺酰基的烷基部分含 {carbons} 个碳，超出规则库范围，需人工确认。"
                        return result(
                            "alkylsulfonyl", l3, measure=carbons, measure_unit="carbons",
                            deuterated=sub_info.get("deuterated", False), reason=reason,
                        )
                    if sub_info and sub_info.get("l2") == "cycloalkyl":
                        ring_n = sub_info["measure"]
                        l3 = _tier_for("cycloalkylsulfonyl", ring_n, rs)
                        reason = "" if l3 else f"环烷基磺酰基的环烷基含 {ring_n} 个碳，超出分档范围，需人工确认。"
                        return result(
                            "cycloalkylsulfonyl", l3, measure=ring_n, measure_unit="ring_atoms",
                            family="cycloalkylsulfonyl", reason=reason,
                        )
                    return result(
                        None, special_group="sulfonyl_other",
                        reason="含非烷基/非环烷基的磺酰基（如芳基或杂环磺酰基），需人工确认上位类别。",
                    )

    if root.GetAtomicNum() == 7 and not root.IsInRing():
        if any(
            nbr.GetIdx() != port.GetIdx()
            and mol.GetBondBetweenAtoms(root.GetIdx(), nbr.GetIdx()).GetBondType() == Chem.BondType.SINGLE
            and _is_carbonyl_carbon(nbr, root.GetIdx())
            for nbr in root.GetNeighbors()
        ):
            return result(
                None, special_group="amido",
                reason="酰氨基经N连接（不得写成酰基），不在默认范围表，需人工确认范围与连接方式。",
            )

    if root.GetAtomicNum() == 6 and not root.IsInRing() and _is_carbonyl_carbon(root, port.GetIdx()):
        return result(
            None, special_group="acyl", measure=total_carbons, measure_unit="carbons",
            reason=f"酰基经羰基碳连接（碳数含羰基碳，共 {total_carbons} 碳），不在默认范围表，需人工确认。",
        )

    # 3. Acyclic fragments.
    if not atom_rings:
        carbons = total_carbons
        if root.GetAtomicNum() == 6:
            if elements == {6}:
                if all_single:
                    l2 = "deuterated_alkyl" if has_deuterium else "alkyl"
                    l3 = "c1_6_alkyl" if _carbon_rule_ok(rs, "c1_6_alkyl", carbons) else None
                    reason = "" if l3 else f"烷基含 {carbons} 个碳，超出规则库范围，可在规则库放宽约束或人工确认。"
                    return result(l2, l3, measure=carbons, measure_unit="carbons", deuterated=has_deuterium, reason=reason)
                bond_types = {bond.GetBondType() for bond in heavy_bonds}
                if Chem.BondType.TRIPLE in bond_types and Chem.BondType.DOUBLE not in bond_types:
                    l3 = "c2_6_alkynyl" if _carbon_rule_ok(rs, "c2_6_alkynyl", carbons) else None
                    reason = "" if l3 else f"炔基含 {carbons} 个碳，超出规则库范围，需人工确认。"
                    return result("alkynyl", l3, measure=carbons, measure_unit="carbons", reason=reason)
                if Chem.BondType.DOUBLE in bond_types and Chem.BondType.TRIPLE not in bond_types:
                    l3 = "c2_6_alkenyl" if _carbon_rule_ok(rs, "c2_6_alkenyl", carbons) else None
                    reason = "" if l3 else f"烯基含 {carbons} 个碳，超出规则库范围，需人工确认。"
                    return result("alkenyl", l3, measure=carbons, measure_unit="carbons", reason=reason)
            elif all_single and elements <= ({6} | HALOGENS) and carbons >= 1 and (elements & HALOGENS):
                l3 = "c1_6_haloalkyl" if _carbon_rule_ok(rs, "c1_6_haloalkyl", carbons) else None
                reason = "" if l3 else f"卤代烷基含 {carbons} 个碳，超出规则库范围，需人工确认。"
                return result("haloalkyl", l3, measure=carbons, measure_unit="carbons", deuterated=has_deuterium, reason=reason)

        if root.GetAtomicNum() == 8 and all_single and carbons >= 1:
            oxygen_count = sum(1 for atom in heavy if atom.GetAtomicNum() == 8)
            if oxygen_count == 1 and elements == {6, 8}:
                l3 = "c1_6_alkoxy" if _carbon_rule_ok(rs, "c1_6_alkoxy", carbons) else None
                reason = "" if l3 else f"烷氧基的烷基部分含 {carbons} 个碳，超出规则库范围，需人工确认。"
                return result("alkoxy", l3, measure=carbons, measure_unit="carbons", deuterated=has_deuterium, reason=reason)
            if oxygen_count == 1 and elements <= ({6, 8} | HALOGENS) and (elements & HALOGENS):
                l3 = "c1_6_haloalkoxy" if _carbon_rule_ok(rs, "c1_6_haloalkoxy", carbons) else None
                reason = "" if l3 else f"卤代烷氧基含 {carbons} 个碳，超出规则库范围，需人工确认。"
                return result("alkoxy", l3, measure=carbons, measure_unit="carbons", deuterated=has_deuterium, reason=reason)

        if root.GetAtomicNum() == 7 and all_single and carbons >= 1:
            nitrogen_count = sum(1 for atom in heavy if atom.GetAtomicNum() == 7)
            if nitrogen_count == 1 and elements == {6, 7}:
                l3 = "c1_6_alkylamino" if _carbon_rule_ok(rs, "c1_6_alkylamino", carbons) else None
                reason = "" if l3 else f"烷氨基的烷基部分含 {carbons} 个碳，超出规则库范围，需人工确认。"
                return result("alkylamino", l3, measure=carbons, measure_unit="carbons", deuterated=has_deuterium, reason=reason)

        return result(None, reason="含其他官能团或取代基的无环片段，建议拆分子变量或在规则库新增自定义规则。")

    # 4. Cyclic fragments (including [*]-NH-(ring) ring-amino compound groups).
    if not root.IsInRing():
        # 4.0 Ring-amino compound group: [*]-NH-(ring)
        if root.GetAtomicNum() == 7:
            other_nbrs = [nbr for nbr in root.GetNeighbors() if nbr.GetIdx() != port.GetIdx()]
            if len(other_nbrs) == 1 and other_nbrs[0].IsInRing():
                ring_nbr = other_nbrs[0]
                cut_bond = mol.GetBondBetweenAtoms(root.GetIdx(), ring_nbr.GetIdx())
                if cut_bond.GetBondType() == Chem.BondType.SINGLE:
                    sub_smiles = _extract_sub_fragment(mol, cut_bond, ring_nbr.GetIdx())
                    sub_info = classify_fragment(sub_smiles, rule_set=rs) if sub_smiles else None
                    if sub_info and sub_info.get("covered"):
                        sub_l2 = sub_info.get("l2")
                        ring_n = sub_info.get("measure")
                        if sub_l2 == "cycloalkyl":
                            l3 = _tier_for("cycloalkylamino", ring_n, rs)
                            return result("cycloalkylamino", l3, measure=ring_n, measure_unit="ring_atoms", family="cycloalkylamino")
                        if sub_l2 == "heterocycle":
                            l3 = _tier_for("heterocyclylamino", ring_n, rs)
                            return result("heterocyclylamino", l3, measure=ring_n, measure_unit="ring_atoms", family="heterocyclylamino", heteroatoms=sub_info.get("heteroatoms"))
                        if sub_l2 == "heteroaryl":
                            l3 = _tier_for("heteroarylamino", ring_n, rs)
                            return result("heteroarylamino", l3, measure=ring_n, measure_unit="ring_atoms", family="heteroarylamino", heteroatoms=sub_info.get("heteroatoms"))
                        if sub_l2 == "carboaryl":
                            l3 = "c6_10_arylamino" if _ring_rule_ok(rs, "c6_10_arylamino", ring_n) else None
                            return result("arylamino", l3, measure=ring_n, measure_unit="ring_atoms")
        return result(None, reason="经非环连接基连环系（如 -CH2-环 / -O-环），建议拆分子变量或按连接方式分句。")

    ring_systems = _connected_ring_systems(atom_rings)
    heavy_indices = {atom.GetIdx() for atom in heavy}
    if len(ring_systems) != 1 or ring_systems[0] != heavy_indices:
        return result(None, reason="环系带有未拆分的环外取代基或含多个独立环系，建议拆分子变量（如 Rxa）后再概括。")

    ring_system = ring_systems[0]
    ring_atoms = len(ring_system)
    all_aromatic = all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in ring_system)
    has_hetero = any(mol.GetAtomWithIdx(i).GetAtomicNum() != 6 for i in ring_system)
    hetero_stats = _ring_heteroatom_stats(mol, ring_system) if has_hetero else None

    benzo_size = _benzo_fused_heterocycle_size(mol, atom_rings)
    if benzo_size is not None:
        l3 = _tier_for("benzo_heterocycle", benzo_size, rs)
        reason = "" if l3 else f"苯并稠合杂环基的非苯环部分为 {benzo_size} 元，超出分档范围，需人工确认。"
        return result(
            "benzo_heterocycle", l3, measure=benzo_size, measure_unit="ring_atoms",
            family="benzo_heterocycle", reason=reason, heteroatoms=hetero_stats,
        )

    if all_aromatic and has_hetero:
        l3 = _tier_for("heteroaryl", ring_atoms, rs)
        reason = "" if l3 else f"杂芳基为 {ring_atoms} 元，超出分档范围，需人工确认。"
        return result(
            "heteroaryl", l3, measure=ring_atoms, measure_unit="ring_atoms",
            family="heteroaryl", reason=reason, heteroatoms=hetero_stats,
        )

    if all_aromatic and not has_hetero:
        l3 = "aryl_def" if _ring_rule_ok(rs, "aryl_def", ring_atoms) else None
        reason = "" if l3 else f"碳芳基含 {ring_atoms} 个环碳，超出规则库范围，需人工确认。"
        return result("carboaryl", l3, measure=ring_atoms, measure_unit="ring_atoms", reason=reason)

    if has_hetero:
        l3 = _tier_for("heterocycle", ring_atoms, rs)
        reason = "" if l3 else f"杂环基为 {ring_atoms} 元，超出分档范围，需人工确认。"
        return result(
            "heterocycle", l3, measure=ring_atoms, measure_unit="ring_atoms",
            family="heterocycle", reason=reason, heteroatoms=hetero_stats,
        )

    if all_single:
        l3 = _tier_for("cycloalkyl", ring_atoms, rs)
        reason = "" if l3 else f"环烷基含 {ring_atoms} 个环碳，超出分档范围，需人工确认。"
        return result("cycloalkyl", l3, measure=ring_atoms, measure_unit="ring_atoms", family="cycloalkyl", reason=reason)

    return result(None, reason="不饱和碳环（环烯基/部分不饱和碳环）不在默认范围表，需人工确认。")


def _alternatives(items):
    items = list(items)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return "、".join(items[:-1]) + "或" + items[-1]


def _format_l3_sentence(variable_label, categories, *, has_h=False, has_bond=False, has_absent=False,
                        independent=False, verb_prefix="在一些实施方案中，"):
    names = [cat["name"] for cat in categories]
    if has_bond:
        names.insert(0, "单键")
    if has_h:
        names.append("H")
    if has_absent and not names:
        return f"{verb_prefix}{variable_label}不存在。"
    if not names:
        return ""

    adv = "独立地" if independent and len(names) > 1 else ""
    verb = f"{adv}选自" if len(names) > 1 else "为"
    body = f"{variable_label}{verb}{_alternatives(names)}"

    perm_groups = defaultdict(list)
    deuterated_names = []
    for cat in categories:
        if cat.get("deuterated"):
            deuterated_names.append(cat["name"])
        subs = tuple(cat.get("substituted_by") or ())
        if subs:
            perm_groups[subs].append(cat["name"])

    clauses = []
    if deuterated_names:
        target = "和".join(deuterated_names) if len(deuterated_names) <= 2 else (
            "、".join(deuterated_names[:-1]) + "和" + deuterated_names[-1]
        )
        clauses.append(f"所述{target}任选地被1个或多个D取代")
    for subs, cat_names in perm_groups.items():
        if len(cat_names) == 1:
            target = f"所述{cat_names[0]}"
            each = ""
        elif len(cat_names) == 2:
            target = f"所述{cat_names[0]}和{cat_names[1]}"
            each = "各自独立地"
        else:
            target = "所述" + "、".join(cat_names[:-1]) + "和" + cat_names[-1]
            each = "各自独立地"
        sub_text = _alternatives(subs)
        clauses.append(f"{target}{each}任选地被{sub_text}取代")

    if clauses:
        body += "，" + "；".join(clauses)
    return f"{verb_prefix}{body}。" if verb_prefix else body


def generalize_variable(variable_label, items, *, independent=False, rule_set=None, split_by_mode=False):
    """Generalize a list of fragment entries for one variable (R site, bridged site, or sub-variable)."""
    rs = rule_set or DEFAULT_COMPILED
    l3_by_id = rs["l3_by_id"]

    classified = []
    has_h = False
    has_bond = False
    has_absent = False
    seen_original = set()

    for entry in items:
        original = entry["smiles"]
        if original in seen_original:
            continue
        seen_original.add(original)
        target_smiles = entry.get("classify_smiles") or original
        info = classify_fragment(target_smiles, rule_set=rs)
        if info["kind"] == "hydrogen":
            has_h = True
            continue
        if info["kind"] == "bond":
            has_bond = True
            continue
        if info["kind"] == "absent":
            has_absent = True
            continue
        classified.append({
            **info,
            "original_smiles": original,
            "classify_smiles": target_smiles,
            "substituted_by": list(entry.get("substituted_by") or ()),
            "input_ids": list(entry.get("input_ids") or ()),
            "_entry": entry,
        })

    # Apply single-tier rule per ring family (separating monovalent vs divalent if ever mixed).
    family_max = {}
    for row in classified:
        family = row.get("family")
        if family and row.get("covered") and row.get("measure") is not None:
            key = (family, bool(row.get("divalent")))
            family_max[key] = max(family_max.get(key, 0), row["measure"])

    family_tier = {key: _tier_for(key[0], maximum, rs) for key, maximum in family_max.items()}

    buckets = defaultdict(list)
    uncovered = []
    for row in classified:
        if not row["covered"]:
            uncovered.append({
                "smiles": row["original_smiles"],
                "classify_smiles": row["classify_smiles"],
                "reason": row["reason"],
                "special_group": row.get("special_group"),
                "input_ids": row["input_ids"],
            })
            continue
        is_div = bool(row.get("divalent"))
        effective_l3 = family_tier.get((row.get("family"), is_div)) if row.get("family") else row["l3"]
        if not effective_l3 or effective_l3 not in l3_by_id:
            uncovered.append({
                "smiles": row["original_smiles"],
                "classify_smiles": row["classify_smiles"],
                "reason": row["reason"] or "超出默认分档范围，需人工确认。",
                "special_group": row.get("special_group"),
                "input_ids": row["input_ids"],
            })
            continue
        buckets[(effective_l3, is_div)].append(row)

    l3_categories = []
    for (rule_id, is_div), rows in sorted(buckets.items(), key=lambda item: (l3_by_id[item[0][0]]["order"], item[0])):
        rule = l3_by_id[rule_id]
        display_name = rule["divalent_name"] if (is_div and rule.get("divalent_name")) else rule["name"]
        subs = []
        for row in rows:
            for name in row["substituted_by"]:
                if name not in subs:
                    subs.append(name)
        measures = [row["measure"] for row in rows if row.get("measure") is not None]
        l3_categories.append({
            "id": f"{rule_id}_divalent" if is_div else rule_id,
            "base_rule_id": rule_id,
            "l2": rule["l2"],
            "name": display_name,
            "divalent": is_div,
            "matched_count": len(rows),
            "matched_smiles": [row["original_smiles"] for row in rows],
            "max_measure": max(measures) if measures else None,
            "measure_unit": rows[0].get("measure_unit") if rows else None,
            "heteroatom_note": _format_heteroatom_note(rows),
            "substituted_by": subs if rule.get("substitutable") else [],
            "deuterated": any(row.get("deuterated") for row in rows),
            "suggest": list(rule["suggest"]),
        })

    non_h_total = len(classified)
    covered_count = non_h_total - len(uncovered)
    coverage_pct = round(100.0 * covered_count / non_h_total, 1) if non_h_total else 100.0

    # Split-variable signal: top1 attachment mode share < 50% with >= 2 distinct attachment modes.
    split_signal = None
    split_clauses = []
    if non_h_total >= 3:
        modes = Counter(row.get("connection_mode", "other") for row in classified)
        if len(modes) >= 2:
            top_mode, top_count = modes.most_common(1)[0]
            top_share = top_count / non_h_total
            if top_share < 0.5:
                breakdown = "、".join(
                    f"{CONNECTION_MODE_LABELS.get(mode, mode)}({count})"
                    for mode, count in modes.most_common()
                )
                mode_groups = []
                for idx, (mode, count) in enumerate(modes.most_common()):
                    mode_rows = [row for row in classified if row.get("connection_mode", "other") == mode]
                    mode_items = [row["_entry"] for row in mode_rows]
                    sub_gen = generalize_variable(variable_label, mode_items, rule_set=rs, split_by_mode=False)
                    mode_cats = [cat["name"] for cat in sub_gen["l3_categories"]]
                    mode_label = CONNECTION_MODE_LABELS.get(mode, mode)
                    mode_groups.append({
                        "mode": mode,
                        "label": mode_label,
                        "count": count,
                        "l3_names": mode_cats,
                    })
                    if split_by_mode and sub_gen["l3_categories"]:
                        lead = "在一些实施方案中，" if idx == 0 else "在另一些实施方案中，"
                        clause_body = _format_l3_sentence(
                            variable_label, sub_gen["l3_categories"],
                            has_h=(has_h and idx == 0), verb_prefix="",
                        )
                        split_clauses.append({
                            "mode": mode,
                            "label": mode_label,
                            "sentence": f"{lead}当{variable_label}经{mode_label}时，{clause_body}。",
                        })
                split_signal = {
                    "top1_mode": top_mode,
                    "top1_share": round(top_share * 100, 1),
                    "modes": dict(modes),
                    "groups": mode_groups,
                    "active": bool(split_by_mode and split_clauses),
                    "message": (
                        f"{variable_label} 连接方式分散（最大组占比 {round(top_share * 100, 1)}% < 50%）："
                        f"{breakdown}。建议按连接方式拆变量或分句定义。"
                    ),
                }

    supported_base_ids = {cat["base_rule_id"] for cat in l3_categories}
    supported_families = {key[0] for key in family_tier}
    l3_without_support = []
    seen_families = set()
    for rule_id, rule in l3_by_id.items():
        if rule_id in supported_base_ids:
            continue
        family = rule.get("family")
        if family:
            if family in supported_families or family in seen_families:
                continue
            seen_families.add(family)
        l3_without_support.append({"id": rule_id, "name": rule["name"]})

    l3_sentence = _format_l3_sentence(
        variable_label, l3_categories, has_h=has_h, has_bond=has_bond,
        has_absent=has_absent, independent=independent, verb_prefix="在一些实施方案中，",
    )
    l1_clause = _format_l3_sentence(
        variable_label, l3_categories, has_h=has_h, has_bond=has_bond,
        has_absent=has_absent, independent=independent, verb_prefix="",
    )

    return {
        "variable": variable_label,
        "total_count": non_h_total,
        "covered_count": covered_count,
        "coverage_pct": coverage_pct,
        "has_h": has_h,
        "has_bond": has_bond,
        "has_absent": has_absent,
        "l3_categories": l3_categories,
        "uncovered": uncovered,
        "l3_without_support": [item["name"] for item in l3_without_support],
        "l3_without_support_count": len(l3_without_support),
        "split_signal": split_signal,
        "split_clauses": split_clauses,
        "l3_sentence": l3_sentence,
        "l1_clause": l1_clause,
    }


def _base_scaffold_smiles(definition):
    scaffold = definition.get("scaffold")
    if not scaffold:
        return None
    mol = molecule(scaffold)
    if mol is None:
        return None
    sub_ports = sorted({
        atom.GetAtomMapNum()
        for atom in mol.GetAtoms()
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() >= UPPER_PORT
    })
    current = scaffold
    for port in sub_ports:
        h_cap = HYDROGEN.get(port)
        if h_cap is None:
            params = Chem.SmilesParserParams()
            params.removeHs = False
            h_cap = Chem.MolFromSmiles(f"[H][*:{port}]", params)
        current = join_branch(molecule(current), h_cap)
        if not current:
            return None
    return current


def generalize_rules(rules, definitions=(), *, rule_config=None, split_variables=()):
    """Run L4 -> L3 generalization across every formula group, X site, R site, bridged site, and nested sub-variable."""
    rs = _compile_rule_set(rule_config) if rule_config is not None else DEFAULT_COMPILED
    split_set = set(split_variables or ())

    group_reports = []
    total_non_h = 0
    total_covered = 0
    total_uncovered = 0
    split_warnings = []

    from markush.substituents.fragments.nested_peeling import peel_variable_hierarchy

    for group in rules.get("groups", []):
        name = group["name"]
        core = molecule(group["core"])
        site_names = core_site_labels(core) if core is not None else {}
        allowed = group.get("combinations")
        allowed_set = {tuple(sorted(parts)) for parts in allowed} if allowed is not None else None

        x_values = defaultdict(list)
        r_entries = defaultdict(lambda: defaultdict(list))
        bridged_entries = defaultdict(lambda: defaultdict(list))

        for identifier, combo in group.get("assignments", {}).items():
            if allowed_set is not None and tuple(sorted(combo)) not in allowed_set:
                continue
            for part in combo:
                if is_atom_variable(part):
                    pos, val = part.split("=", 1)
                    if val not in x_values[pos]:
                        x_values[pos].append(val)
                    continue
                if match := LINKED_R_VALUE.fullmatch(part):
                    site_num = int(match[1][1:])
                    smiles = match[2]
                    r_entries[site_num][smiles].append(identifier)
                    continue
                sites = _fragment_sites(part)
                if len(sites) == 1:
                    r_entries[sites[0]][part].append(identifier)
                elif len(sites) > 1:
                    bridged_entries[sites][part].append(identifier)

        upper_sites = {defn["site"] for defn in definitions if defn["group"] == name}
        manual_defs = [
            defn for defn in group.get("sub_definitions", [])
            if defn["site"] not in upper_sites and not defn.get("parent_id")
        ]
        group_defs = defaultdict(list)
        for defn in [*(d for d in definitions if d["group"] == name), *manual_defs]:
            group_defs[defn["site"]].append(defn)

        variables = []
        l1_clauses = []

        for pos in sorted(x_values, key=lambda key: int(re.sub(r"\D", "", key) or 0)):
            vals = x_values[pos]
            l1_clauses.append(f"{pos}为{_alternatives(vals)}")

        for site_num in sorted(r_entries):
            label = site_names.get(site_num, f"R{site_num}")
            frag_map = r_entries[site_num]
            site_defs = group_defs.get(site_num, [])

            nested_lookup = {}
            sub_var_reports = []
            # Pre-register all sub-variable names across every definition on this site to prevent collisions.
            used_sub_names = {
                sub_var
                for defn in site_defs
                for sub_var in (defn.get("variables") or [f"{label}a"])
            }
            for defn in site_defs:
                base_smiles = _base_scaffold_smiles(defn)
                sub_vars = defn.get("variables") or [f"{label}a"]
                active_sub_vars = []
                for idx, sub_var in enumerate(sub_vars):
                    sub_items = []
                    for option in defn.get("options", []):
                        vals = option_values(option)
                        val = vals[idx] if idx < len(vals) else None
                        ids = [
                            ident
                            for frag in option.get("fragments", [])
                            for ident in frag.get("input_ids", [])
                        ]
                        if not val:
                            sub_items.append({"smiles": "[H][*:1]", "input_ids": ids})
                        else:
                            sub_items.append({"smiles": val, "input_ids": ids})
                    peeled_sub_items, sub_peeled_layer, deeper_sub_reports = peel_variable_hierarchy(
                        label, sub_items, used_names=used_sub_names, max_depth=2, rule_set=rs,
                    )
                    for deeper in deeper_sub_reports:
                        used_sub_names.add(deeper["variable"])
                        deeper.update({"group": name, "parent_site": site_num})
                    sub_report = generalize_variable(sub_var, peeled_sub_items, rule_set=rs)
                    if sub_report["total_count"] > 0:
                        active_sub_vars.append(sub_var)
                        sub_var_reports.append({
                            **sub_report,
                            "group": name,
                            "parent_site": site_num,
                            "parent_variable": label,
                            "is_sub_variable": True,
                            "source": "scaffold",
                            "depth": 1,
                            "peeled_layer": sub_peeled_layer,
                        })
                        sub_var_reports.extend(deeper_sub_reports)
                for option in defn.get("options", []):
                    for frag in option.get("fragments", []):
                        nested_lookup[frag["smiles"]] = (base_smiles, active_sub_vars)

            items = []
            for smiles, ids in frag_map.items():
                if smiles in nested_lookup:
                    base_smiles, active_subs = nested_lookup[smiles]
                    norm = normalized_fragment(base_smiles) if base_smiles else None
                    classify_target = Chem.MolToSmiles(norm, isomericSmiles=True, canonical=True) if norm else smiles
                    items.append({
                        "smiles": smiles,
                        "classify_smiles": classify_target,
                        "substituted_by": active_subs,
                        "input_ids": ids,
                    })
                else:
                    items.append({"smiles": smiles, "input_ids": ids})

            items, peeled_layer, peeled_sub_reports = peel_variable_hierarchy(
                label, items, used_names=used_sub_names, site_num=site_num, rule_set=rs,
            )
            for peeled_sub in peeled_sub_reports:
                peeled_sub.update({"group": name, "parent_site": site_num})
            sub_var_reports.extend(peeled_sub_reports)

            split_key = f"{name}:{label}"
            want_split = split_key in split_set or label in split_set
            report = generalize_variable(label, items, rule_set=rs, split_by_mode=want_split)
            report.update({
                "group": name,
                "site": site_num,
                "split_key": split_key,
                "is_sub_variable": False,
                "peeled_layer": peeled_layer,
                "sub_variables": sub_var_reports,
            })
            variables.append(report)
            if report["l1_clause"]:
                l1_clauses.append(report["l1_clause"])
            for sub_rep in sub_var_reports:
                if sub_rep["l1_clause"]:
                    l1_clauses.append(sub_rep["l1_clause"])
                total_non_h += sub_rep["total_count"]
                total_covered += sub_rep["covered_count"]
                total_uncovered += len(sub_rep["uncovered"])
                if sub_rep["split_signal"]:
                    split_warnings.append(sub_rep["split_signal"]["message"])

            total_non_h += report["total_count"]
            total_covered += report["covered_count"]
            total_uncovered += len(report["uncovered"])
            if report["split_signal"]:
                split_warnings.append(report["split_signal"]["message"])

        # Bridged / divalent sites (using '亚'系 naming when covered).
        for sites_tuple in sorted(bridged_entries):
            label = "、".join(site_names.get(s, f"R{s}") for s in sites_tuple)
            bridge_label = f"连接{label}的基团"
            items = [{"smiles": smi, "input_ids": ids} for smi, ids in bridged_entries[sites_tuple].items()]
            report = generalize_variable(bridge_label, items, rule_set=rs)
            report.update({
                "group": name, "site": None, "sites": list(sites_tuple),
                "split_key": f"{name}:{bridge_label}",
                "is_sub_variable": False, "sub_variables": [],
            })
            variables.append(report)
            if report["l1_clause"]:
                l1_clauses.append(report["l1_clause"])
            total_non_h += report["total_count"]
            total_covered += report["covered_count"]
            total_uncovered += len(report["uncovered"])

        summary_paragraph = ("其中，" + "；".join(l1_clauses) + "。") if l1_clauses else ""
        group_reports.append({
            "group": name,
            "summary_marker": DRAFT_REVIEW_MARKER if summary_paragraph else "",
            "summary_paragraph": summary_paragraph,
            "variables": variables,
        })

    overall_pct = round(100.0 * total_covered / total_non_h, 1) if total_non_h else 100.0
    return {
        "rule_count": rs["l2_count"] + rs["l3_count"],
        "l2_count": rs["l2_count"],
        "l3_count": rs["l3_count"],
        "split_variables": sorted(split_set),
        "summary": {
            "total_fragments": total_non_h,
            "covered_fragments": total_covered,
            "uncovered_fragments": total_uncovered,
            "coverage_pct": overall_pct,
            "split_warnings": split_warnings,
        },
        "groups": group_reports,
    }

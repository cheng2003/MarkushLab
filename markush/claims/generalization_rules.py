"""Read, validate and compile versioned upper-generalization rule tables."""

from collections import defaultdict
import copy
import json
from pathlib import Path

from rdkit import Chem


DEFAULT_RULES_PATH = Path(__file__).resolve().parents[1] / "assets" / "generalization_rules.json"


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

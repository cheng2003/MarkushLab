"""Read, validate and compile versioned upper-generalization rule tables."""

from collections import defaultdict
from contextlib import closing
import copy
import json
from pathlib import Path
import sqlite3

from rdkit import Chem

from markush.infrastructure.serialization import decode, encode, fingerprint


DEFAULT_RULES_PATH = Path(__file__).resolve().parents[1] / "assets" / "generalization_rules.json"
LEGACY_OVERRIDE = "generalization-rules.json"
RULE_PUBLICATION = "generalization.rules.update"
RULE_MIGRATION = "generalization.rules.migrate"
RULE_STORE_VERSION = 1
RULE_STORE_SCHEMA = """CREATE TABLE generalization_rule_state(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    config TEXT NOT NULL, token TEXT NOT NULL,
    publication_id INTEGER REFERENCES audit(id)
)"""
RULE_AUDIT_ACTIONS = f"action IN ('{RULE_PUBLICATION}','{RULE_MIGRATION}')"
RULE_AUDIT_INDEX = f"CREATE INDEX generalization_rule_audit ON audit(id DESC) WHERE {RULE_AUDIT_ACTIONS}"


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


def _legacy_rule_config(data_root, db=None):
    if data_root is not None:
        override = Path(data_root) / LEGACY_OVERRIDE
        try:
            raw = override.read_text(encoding="utf-8")
        except FileNotFoundError:
            pass
        else:
            try:
                return validate_rule_config(decode(raw)), True
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                raise ValueError("旧版概括规则文件损坏，请核对配套文件。") from exc
    if db is not None and db.execute("SELECT 1 FROM audit WHERE action=? LIMIT 1", (RULE_PUBLICATION,)).fetchone():
        raise ValueError("旧版数据有规则发布记录，但缺少配套概括规则文件。")
    return default_rule_config(), False


def _rule_store_version(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, RULE_STORE_VERSION):
        raise ValueError("无法读取此数据版本的概括规则。")
    if not version and db.execute("SELECT 1 FROM sqlite_master WHERE name='generalization_rule_state'").fetchone():
        raise ValueError("数据库中的概括规则缺少版本标记。")
    return version


def read_rule_state(db):
    try:
        row = db.execute(f"""SELECT s.config,s.token,s.publication_id,a.id,a.action,a.target
            FROM generalization_rule_state s LEFT JOIN audit a ON a.id=(
                SELECT id FROM audit WHERE {RULE_AUDIT_ACTIONS} ORDER BY id DESC LIMIT 1)
            WHERE s.singleton=1""").fetchone()
    except sqlite3.OperationalError as exc:
        raise ValueError("无法读取数据库中的生效概括规则。") from exc
    if row is None:
        raise ValueError("数据库缺少生效概括规则。")
    raw, token, publication, latest, action, target = row
    if publication != latest or (action == RULE_MIGRATION and target != token):
        raise ValueError("生效概括规则缺少对应发布审计，或审计关联与生效版本不一致。")
    if not isinstance(raw, str) or fingerprint(raw) != token:
        raise ValueError("生效概括规则摘要不匹配。")
    try:
        return validate_rule_config(decode(raw)), token
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        raise ValueError("数据库中的生效概括规则损坏。") from exc


def upper_opinion_basis(db, suggestion):
    """Bind a legacy render to the exact rules read with its opinion.

    A materialized result or local rule set is already part of the body.
    Only old opinions without either depend on the active publication.
    """
    draft = suggestion["upper_draft"]
    if draft.get("generalization") is None and draft.get("rule_config") is None:
        config, token = read_rule_state(db)
        return fingerprint(encode([suggestion, token])), config
    return fingerprint(encode(suggestion)), draft.get("rule_config")


def write_rule_state(db, config, publication):
    raw = encode(config)
    token = fingerprint(raw)
    db.execute("""INSERT INTO generalization_rule_state(singleton,config,token,publication_id)
        VALUES(1,?,?,?) ON CONFLICT(singleton) DO UPDATE
        SET config=excluded.config,token=excluded.token,publication_id=excluded.publication_id""",
        (raw, token, publication))
    return token


def initialize_rule_state(db, legacy_root=None):
    """Validate the managed state or migrate the legacy data in the caller's transaction."""
    if _rule_store_version(db):
        read_rule_state(db)
        return
    config, imported = _legacy_rule_config(legacy_root, db)
    db.execute(RULE_STORE_SCHEMA)
    db.execute(RULE_AUDIT_INDEX)
    publication = None
    if imported:
        publication = db.execute("INSERT INTO audit(action,target,created) VALUES(?,?,unixepoch())",
                                 (RULE_MIGRATION, fingerprint(encode(config)))).lastrowid
    write_rule_state(db, config, publication)
    db.execute(f"PRAGMA user_version={RULE_STORE_VERSION}")


def prepare_rule_snapshot(db, root):
    if not _rule_store_version(db) and (root / LEGACY_OVERRIDE).exists():
        raise ValueError("旧版数据含有独立规则文件，请先停写并在新版数据副本中迁入规则，再备份。")
    initialize_rule_state(db)


def load_rule_config(data_root=None):
    if data_root is not None:
        database = Path(data_root) / "lab.sqlite3"
        if database.is_file():
            with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if _rule_store_version(db):
                    return read_rule_state(db)[0]
                return _legacy_rule_config(data_root, db)[0]
    return _legacy_rule_config(data_root)[0]


def save_rule_config(data_root, config):
    """Write the standalone legacy file. Managed rule publication requires a database transaction."""
    validated = validate_rule_config(config)
    database = Path(data_root) / "lab.sqlite3"
    if database.is_file():
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if _rule_store_version(db):
                raise ValueError("生效概括规则由数据库管理，请通过工作台发布。")
    target = Path(data_root) / LEGACY_OVERRIDE
    from tempfile import NamedTemporaryFile

    with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        pending.write_text(json.dumps(validated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
    return validated

"""Find the last relevant scaffold edit without skipping a user's intervening decisions."""
from dataclasses import dataclass, field
from hashlib import sha256
import json

from markush.substituents.review.partial_evidence import read_partial_evidence
from .stage1_decisions import decisions_for
from .storage import decode


@dataclass(frozen=True)
class Lineage:
    sources: dict
    rejected: frozenset
    exceptions: dict = field(default_factory=dict)


def _context(rules):
    return (rules.get("batch_id"), rules.get("scope"), rules.get("write_combination_limits"), rules["claims"])


def trace_sources(db, revision, rules, names):
    """Read the matching branch only, walking past unmodified groups (e.g. title edits)."""
    rejected = {d["id"] for d in decisions_for(db, revision["id"]) if d["kind"] == "reject_history"}
    current = {group["name"]:group for group in rules["groups"] if group["name"] in names}
    sources, seen = {}, {revision["id"]}
    parent = revision["parent_id"]
    while parent and parent not in seen and current:
        seen.add(parent)
        row = db.execute("""SELECT parent_id,data FROM revisions
                            WHERE id=? AND project_id=? AND batch_id=? AND stage=1""",
                         (parent, revision["project_id"], revision["batch_id"])).fetchone()
        if not row:
            break
        older = decode(row["data"])
        if _context(older) != _context(rules):
            break
        groups = {g["name"]: g for g in older["groups"]}
        for name in list(current):
            old, latest = groups.get(name), current[name]
            if old is None:
                del current[name]
                continue
            if old["core"] != latest["core"]:
                # Stop at the first different scaffold. Do not revive identifiers
                # removed from this group, or reach past missing or moved rows.
                active = latest["assignments"].keys()
                rejected.update(active - old["assignments"].keys())
                original = {**old, "assignments":{k:old["assignments"].get(k, []) for k in active}}
                sources[name] = ({"groups":[original]}, len(seen) - 1)
                del current[name]
                continue
            if any(old.get(k) != latest.get(k) for k in (
                    "x1", "x_sites", "atom_choices", "combinations", "sub_definitions")):
                del current[name]
                continue
            # An intervening assignment edit invalidates that row's old cut, not
            # all the other molecules in the same formula, even if later undone.
            for key, parts in latest["assignments"].items():
                if (old["assignments"].get(key) != parts
                        or old.get("partial_evidence", {}).get(key) != latest.get("partial_evidence", {}).get(key)):
                    rejected.add(key)
        parent = row["parent_id"]
    from markush.substituents.drawing.catalog import excluded_drawings, history_for
    exceptions = {k:signatures for k,item in history_for(db, revision["id"]).items()
                  if (signatures := excluded_drawings(item))}
    return Lineage(sources, frozenset(rejected), exceptions)


def _snapshot(rules, group, core):
    fields = {k:v for k,v in group.items() if k != "partial_evidence"}
    raw = json.dumps([_context(rules),fields,core], ensure_ascii=False, sort_keys=True, separators=(",",":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def remember_cut(rules, group, source, verified):
    """Record the origin of the cut alongside existing server-issued row evidence."""
    if source["core"] == group["core"] or not group.get("partial_evidence"):
        return
    stamp = _snapshot(rules, group, source["core"])
    for key, item in group["partial_evidence"].items():
        if key in verified and item["original_terms"] == source["assignments"].get(key):
            item.update(origin_core=source["core"], origin_guard=stamp)


def source_for(history, rules, group):
    """Pure planning also supports one supplied parent plus intact server evidence.

    HTTP callers always use Lineage. Never cross a DB boundary using a caller's
    embedded data. Normal form submissions discard all supplied row evidence.
    """
    if isinstance(history, Lineage):
        return history.sources.get(group["name"], (None, 0))
    if not history or _context(history) != _context(rules):
        return None, 0
    last = next((g for g in history["groups"] if g["name"] == group["name"]), None)
    if last != group:
        return history, 1
    evidence = read_partial_evidence(group)
    if not evidence or evidence.keys() != group["assignments"].keys():
        return None, 0
    core = next(iter(evidence.values())).get("origin_core")
    if not core:
        return None, 0
    stamp = _snapshot(rules, group, core)
    if any(e.get("origin_core") != core or e.get("origin_guard") != stamp for e in evidence.values()):
        return None, 0
    source = {**group, "core":core, "partial_evidence":{},
              "assignments":{key:e["original_terms"] for key,e in evidence.items()}}
    return {"groups":[source]}, 2

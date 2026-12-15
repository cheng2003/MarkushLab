"""Server-generated review evidence. These values never define a formula."""

import hashlib
import json


MAX_CANDIDATE_GROUPS = 8
MAX_TERMS = 100
MAX_TERM_LENGTH = 4000
MAX_TEXT_PER_ENTRY = 16000


def _assignment_snapshot(group, input_id):
    value = group.get("assignments", {}).get(input_id)
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def read_partial_evidence(group, input_id=None):
    """Read saved evidence only while the core and the row assignment still match."""
    if not group:
        return {} if input_id is None else None
    valid = {}
    saved = group.get("partial_evidence") or {}
    entries = saved.items() if input_id is None else ((input_id, saved.get(input_id)),)
    for row_id, entry in entries:
        if (isinstance(entry, dict) and entry.get("core_snapshot") == group.get("core")
                and entry.get("assignment_snapshot") == _assignment_snapshot(group, row_id)):
            valid[row_id] = entry
    return valid if input_id is None else valid.get(input_id)


def clear_stale_partial_evidence(group):
    """Return a shallow copy with obsolete evidence removed."""
    return {**group, "partial_evidence": read_partial_evidence(group)}


def _bounded_terms(value, remaining):
    if not isinstance(value, (list, tuple)) or len(value) > MAX_TERMS:
        return [], remaining, False
    if any(not isinstance(term, str) or not term or len(term) > MAX_TERM_LENGTH for term in value):
        return [], remaining, False
    size = sum(map(len, value))
    if size > remaining:
        return [], remaining, False
    return list(value), remaining - size, True


def _make_evidence(group, source_group, pending, row):
    remaining = MAX_TEXT_PER_ENTRY
    original = (source_group or {}).get("assignments", {}).get(row["id"], [])
    original, remaining, original_complete = _bounded_terms(original, remaining)
    raw = row.get("raw") or row.get("key")
    if not isinstance(raw, str) or len(raw) > min(MAX_TERM_LENGTH, remaining):
        raw = None
    if raw:
        remaining -= len(raw)
    fragments, remaining, fragments_complete = _bounded_terms(pending.get("fragments", []), remaining)
    candidates = []
    truncated = bool(pending.get("candidates_truncated")) or not original_complete or not fragments_complete
    supplied = pending.get("candidate_groups") or []
    if not isinstance(supplied, (list, tuple)):
        supplied = []
    for candidate in supplied[:MAX_CANDIDATE_GROUPS]:
        terms, left, fits = _bounded_terms(candidate, remaining)
        if fits and terms:
            candidates.append(terms)
            remaining = left
        else:
            truncated = True
    truncated = truncated or len(supplied) > MAX_CANDIDATE_GROUPS
    reason = pending.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        reason = "拆分结果需要人工核对。"
    return {
        "core_snapshot": group["core"],
        "assignment_snapshot": _assignment_snapshot(group, row["id"]),
        "original_terms": original,
        "raw_structure": raw,
        "fragments": fragments,
        "candidate_groups": candidates,
        "reason": reason.strip()[:600],
        "candidates_truncated": truncated,
    }


def attach_partial_evidence(original_groups, new_groups, pending, records):
    """Attach internal decomposition results to new groups without trusting incoming evidence.

    Original groups must come from server storage and pending from the local
    decomposition. A pending core must identify exactly one new group, or carry
    an explicit group name. Ambiguous matches are left unattached.
    """
    originals = {group["name"]: group for group in original_groups}
    rows = {row["id"]: row for row in records if not row.get("problems")}
    result = []
    for group in new_groups:
        source = originals.get(group["name"])
        retained = {}
        if source and source.get("core") == group.get("core"):
            retained = read_partial_evidence({**group, "partial_evidence": source.get("partial_evidence", {})})
        result.append({**group, "partial_evidence": dict(retained)})
    for item in pending:
        row_id = item.get("id")
        if row_id not in rows:
            continue
        targets = [group for group in result if group.get("core") == item.get("core")
                   and (not item.get("group") or group["name"] == item["group"])]
        if len(targets) != 1:
            continue
        group = targets[0]
        source = originals.get(group["name"])
        group["partial_evidence"][row_id] = _make_evidence(group, source, item, rows[row_id])
    return result

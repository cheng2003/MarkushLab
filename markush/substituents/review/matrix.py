"""Project the validated input rows and saved choices onto the review matrix."""
from collections import defaultdict

from ...chemistry import atom_variable_count, core_site_labels, linked_r_layout, molecule
from markush.substituents.drawing.identity import drawing_key
from markush.revisions.mutations import term_key
from markush.infrastructure.serialization import encode, fingerprint
from ..matching.uncertainty import UNRESOLVED_COMPETITOR
from .deferred import _pending
from .joint_values import review_ring
from .status import INCOMPLETE_CODES, finish_row, initial_status, summarize
from .terms import connection_directions, value_text


class StaleReview(Exception):
    """The assessment or a deferred decision belongs to a different set of inputs."""


def _original_ends(record, group, term):
    """Fill in the fragment-side neighbours missing in older, immutable traces."""
    from .assignment_trace import _trace_assignment

    actual = _trace_assignment(record, group)
    matching = [t for t in actual["terms"] if t["term"] == term["term"]]
    if (actual["status"] != "rebuilt" or len(matching) != 1 or matching[0].get("alignment") != "unique"
            or any(list(matching[0].get(k, ())) != list(term.get(k, ()))
                   for k in ("slots", "atom_indices", "attachment_atoms", "bond_indices"))):
        raise StaleReview("共同成环的来源定位发生变化，请重新核算。")
    # Keep the archived indices and representation. Only add the two new
    # mappings, never replace an archived source with the current computation.
    return {**term, **{k: matching[0][k] for k in ("attachment_by_slot", "fragment_by_slot")
                       if k in matching[0]}}


def review_data(records, rules, result, decisions):
    report = result["validation"]
    traces = {row["line"]: row for row in report["rows"]}
    if (len(records) != len(traces) or len(records) != len(report["rows"]) or
            len({r["line"] for r in records}) != len(records)):
        raise StaleReview("核验明细不完整，请重新核算。")
    reasons = defaultdict(list)
    for issue in report["issues"]:
        reasons[issue.get("line")].append(issue["reason"])
    retained, retained_issues = {}, {}
    verified = set(result["verified_ids"])
    for item in result.get("drawing_summary", {}).get("rows", []):
        trace = traces.get(item["line"], {})
        if (item["status"] == "unmatched" and item.get("retained") and trace.get("id") == item["id"]
                and item["id"] in verified and trace.get("status") == "rebuilt"
                and set(item["retained"]) == {a["group"] for a in trace["assignments"]}):
            # A plain miss on a different formula leaves the old assignment intact.
            # Incomplete trials and conflicting stereo still require review.
            retained[item["line"]] = item["retained"]
            code = item.get("code")
            if code in INCOMPLETE_CODES or code in UNRESOLVED_COMPETITOR or code == "stereo_conflict":
                retained_issues[item["line"]] = code
                reasons[item["line"]].append(item.get("reason") or "本次试算尚未完成，请重新核对。")
            continue
        if item.get("review") or item["status"] == "unmatched":
            reasons[item["line"]].append(item.get("reason") or "存在多个切分选择，请确认。")
    deferred = result.get("deferred", _pending(result.get("drawing_summary")))
    for key, entry in deferred.items():
        if not entry.get("retained"):
            continue
        line = entry["line"]
        trace = traces.get(line, {})
        if (trace.get("id") != key or set(entry["retained"]) != {a["group"] for a in trace["assignments"]}):
            raise StaleReview("保留的待核原因与当前编号归属不一致，请重新核算。")
        retained[line] = entry["retained"]
        retained_issues[line] = entry["code"]
        reasons[line].append(entry.get("reason") or "本次试算尚未完成，请重新核对。")
    locked = {d["line"] for d in decisions if d["kind"] == "lock"}
    groups, columns, values, rows = {}, {}, {}, []
    from markush.substituents.matching.site_equivalence import _rank, exchange_targets, free_permutations
    exchange_maps = {}
    directions, signatures, required, cores = {}, {}, {}, {}
    for i, group in enumerate(rules["groups"]):
        groups[group["name"]] = i
        core = molecule(group["core"])
        exchange_maps[i] = free_permutations(group)
        cores[i] = core
        directions[i] = core_site_labels(core), linked_r_layout(core)
        labels = {f"R{n}": label for n, label in directions[i][0].items()}
        labels.update({f"X{n+1}": f"X{n+1}" for n in range(atom_variable_count(group))})
        signatures[group["name"]] = drawing_key(group)
        required[i] = set(labels)
        for slot, label in labels.items():
            key = f"{i}/{slot}"
            columns[key] = dict(key=key, group=group["name"], slot=slot, label=label, values=[])
    preference = result.get("stereo_preference", dict(generation=0, skip=False))
    for record in records:
        line, identifier = record["line"], record["id"]
        trace = traces.get(line)
        if not trace or trace["id"] != identifier:
            raise StaleReview("核验结果与输入行不一致，请重新核算。")
        errors = reasons[line]
        for assignment in trace["assignments"]:
            if assignment.get("reason"):
                errors.append(assignment["reason"])
        info = deferred.get(identifier, {}) if not trace["assignments"] and not record["problems"] else {}
        if info and info["line"] != line:
            raise StaleReview("待确认记录与原始行不一致，请重新核算。")
        code = retained_issues.get(line, info.get("code"))
        status, details = initial_status(record, trace, info, code, errors, verified=identifier in verified)
        row = dict(line=line, id=identifier, status=status, reasons=details,
                   locked=line in locked, cells={}, missing=[], unplaced=[], rebuilt=identifier in verified and not record["problems"],
                   candidates=info.get("choices", 0), code=code, groups=[a["group"] for a in trace["assignments"]],
                   candidate_groups=[name for name, key in signatures.items()
                                     if info and (not info.get("formula") or info["formula"] == key)])
        if line in retained:
            row["retained"] = retained[line]
        if identifier in result.get("input_chirality", {}) and identifier in verified:
            from markush.chem.input_chirality import input_center_labels
            row["input_centers"] = input_center_labels(record) or "按原分子保留"
        if status == "excluded":
            row["disposition"] = info["disposition"]
            row["recoverable"] = bool(info.get("formula")) and len(row["candidate_groups"]) == 1
            if not row["recoverable"]:
                row["reasons"].append("无法唯一定位原通式。请返回通式设计，选择适用的通式重新预览并核对该编号。")
        if row["rebuilt"] and not row["locked"] and len(row["groups"]) == 1 and status in ("verified", "review"):
            number = groups[row["groups"][0]]
            group = rules["groups"][number]
            if pairs := exchange_targets(group, group["assignments"].get(identifier, []), exchange_maps[number], include_closures=True):
                row["swaps"] = list(pairs)
                maps = exchange_maps[number]
                original = _rank(group["assignments"][identifier], maps)
                row["restores"] = [pair for pair, parts in pairs.items() if _rank(parts, maps) < original]
        for assignment in trace["assignments"]:
            number = groups[assignment["group"]]
            seen = set()
            for term in assignment["terms"]:
                if not term["slots"] or set(term["slots"])-required[number] or term["kind"] == "unresolved":
                    row["unplaced"].append(dict(group=assignment["group"], term=term["term"]))
                    continue
                if term.get("equivalence_reason") == "adjacent_ring":
                    # Source atom numbers belong to this exact row, even when two products coincide.
                    from .assignment_trace import _trace_assignment
                    from ..matching.ring_positions import equivalent_ring

                    current = _trace_assignment(record, rules["groups"][number])
                    actual = [t for t in current["terms"] if t["term"] == term["term"]]
                    if (len(actual) != 1 or not equivalent_ring(term) or not equivalent_ring(actual[0])
                            or encode(actual[0]["mapping_examples"]) != encode(term["mapping_examples"])):
                        raise StaleReview("相邻环的等价位置与原分子不符，请重新核算。")
                ring = review_ring(cores[number], term, rules["groups"][number], result, identifier,
                                   assignment["terms"], exchange_maps[number],
                                   expected=record["key"] if row["rebuilt"] else None)
                if ring and "anchor" in ring and "attachment_by_slot" not in term:
                    term = _original_ends(record, rules["groups"][number], term)
                if ring:
                    term = dict(term, ring=ring)
                for slot in dict.fromkeys(term["slots"]):
                    seen.add(slot)
                    key = f"{number}/{slot}"
                    if key not in columns:
                        continue
                    value_key = key, term_key(term["term"]), encode(ring) if ring else None
                    if value_key not in values:
                        order, note = connection_directions(term, *directions[number])
                        entry = dict(id=len(values), kind=term["kind"], term=term["term"], value=term["value"],
                                     order=order, direction=note,
                                     text=value_text(term),
                                     sites=term["sites"], lines=[], pending=[], ids=[])
                        if ring:
                            entry["ring"] = ring
                        values[value_key] = entry
                        columns[key]["values"].append(entry)
                    value = values[value_key]
                    if value["direction"] and not value["order"]:
                        if value["direction"] not in row["reasons"]:
                            row["reasons"].append(value["direction"])
                    value["lines"].append(line)
                    value["ids"].append(identifier)
                    unique = term.get("alignment") == "unique"
                    row["cells"].setdefault(key, []).append(dict(
                        id=value["id"], atoms=term.get("atom_indices", []) if unique else [],
                        attachments=term.get("attachment_atoms", []) if unique else [],
                        alignment=term.get("alignment"),
                        **({"attachment_labels": {s: columns[f"{number}/{s}"]["label"] for s in term["slots"]}}
                           if term.get("equivalence_reason") == "adjacent_ring" else {}),
                        **{k: term[k] for k in ("mapping_count", "mapping_examples", "equivalence_reason",
                                              "bond_indices") if k in term},
                        **{k: term[k] for k in ("attachment_by_slot", "fragment_by_slot")
                           if unique and term.get(k)}))
            row["missing"].extend(f"{number}/{slot}" for slot in sorted(required[number]-seen))
        if row["unplaced"] or row["missing"]:
            row["reasons"].append("存在未定位的片段或缺失的变量取值，已保留可识别部分。")
        rows.append(finish_row(row, record, preference))

    # Hash the original matrix before adding source proofs and fragment exceptions.
    formulas = ((name, not required[n]) for name, n in groups.items())
    summary = summarize(rows, columns.values(), formulas)
    snapshot = dict(rows=rows, **summary, stereo_preference=preference)
    return {**snapshot, "digest": fingerprint(encode(snapshot))}

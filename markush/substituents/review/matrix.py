"""Project the validated input rows and saved choices onto the review matrix."""
from collections import defaultdict

from ...chemistry import atom_variable_count, core_site_labels, linked_r_layout, molecule
from markush.substituents.drawing.catalog import drawing_key
from markush.revisions.mutations import term_key
from ...storage import encode, fingerprint
from .deferred import _pending
from .joint_values import source_ring
from .terms import connection_directions, value_text


class StaleReview(Exception):
    """The assessment or a deferred decision belongs to a different set of inputs."""


_INCOMPLETE = frozenset({
    "search_limited", "calculation_failed", "prior_unresolved", "mapping_limit", "timeout",
    "ambiguous_assignment", "stereo_missing", "ambiguous_chain_length",
})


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
            if code in _INCOMPLETE or code in ("stereo_conflict", "drawing_blocked"):
                retained_issues[item["line"]] = code
                reasons[item["line"]].append(item.get("reason") or "本次试算尚未完成，请重新核对。")
            continue
        if item.get("review") or item["status"] == "unmatched":
            reasons[item["line"]].append(item.get("reason") or "存在多个切分选择，请确认。")
    deferred = result.get("deferred", _pending(result.get("drawing_summary")))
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
        disposition, code = info.get("disposition"), retained_issues.get(line, info.get("code"))
        if info.get("reason"):
            errors.append(info["reason"])
        if record["problems"]:
            status = "invalid"
        elif disposition == "undecided":
            status = "ambiguous" if info.get("choices", 0) > 1 else "unconfirmed"
            if not info.get("reason"):
                errors.append("有多种可还原的变量归属，请比较切口后确认。" if status == "ambiguous" else "仍需确认切分位置。")
        elif disposition in ("excluded", "undo"):
            status = "excluded"
            errors.append("已手动排除，未参与本次提取。" if disposition == "excluded" else "已撤回之前的拆分选择。")
        elif not trace["assignments"] and code in _INCOMPLETE:
            status = "incomplete"
        elif not trace["assignments"]:
            status = "unassigned" if disposition == "unmatched" else "incomplete"
            if not errors:
                errors.append("尚无匹配结论，请重新试算。" if status == "incomplete" else "当前通式无法匹配。")
        elif trace["status"] != "rebuilt" or identifier not in verified:
            status = "unverified"
        elif errors or record.get("warnings"):
            status = "review"
        else:
            status = "verified"
        row = dict(line=line, id=identifier, status=status, reasons=list(dict.fromkeys(errors)),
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
            row["disposition"] = disposition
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
        rows.append(row)
        for assignment in trace["assignments"]:
            number = groups[assignment["group"]]
            seen = set()
            for term in assignment["terms"]:
                if not term["slots"] or set(term["slots"])-required[number] or term["kind"] == "unresolved":
                    row["unplaced"].append(dict(group=assignment["group"], term=term["term"]))
                    continue
                ring = source_ring(cores[number], term["term"], rules["groups"][number],
                                   result, identifier, expected=record["key"] if row["rebuilt"] else None,
                                   alignment=term.get("alignment"))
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
                        if row["status"] == "verified":
                            row["status"] = "review"
                        if value["direction"] not in row["reasons"]:
                            row["reasons"].append(value["direction"])
                    value["lines"].append(line)
                    value["ids"].append(identifier)
                    unique = term.get("alignment") == "unique"
                    row["cells"].setdefault(key, []).append(dict(
                        id=value["id"], atoms=term.get("atom_indices", []) if unique else [],
                        attachments=term.get("attachment_atoms", []) if unique else [],
                        alignment=term.get("alignment"),
                        **{k: term[k] for k in ("mapping_count", "mapping_examples", "equivalence_reason",
                                              "bond_indices") if k in term},
                        **({"attachment_by_slot": term["attachment_by_slot"]} if unique and
                           term.get("attachment_by_slot") else {})))
            row["missing"].extend(f"{number}/{slot}" for slot in sorted(required[number]-seen))
        if row["unplaced"] or row["missing"]:
            if row["status"] == "verified":
                row["status"] = "review"
            row["reasons"].append("存在未定位的片段或缺失的变量取值，已保留可识别部分。")
    # This preference affects triage only. Never change the raw record,
    # validation, stereochemical evidence, or approval of the revision.
    preference = result.get("stereo_preference", dict(generation=0, skip=False))
    for row, record in zip(rows, records, strict=True):
        if (row["status"] == "review" and row["rebuilt"] and not row["reasons"]
                and record.get("warnings") == ["unspecified_stereo"]):
            row["stereo_only"] = True
            if preference.get("records", {}).get(str(row["line"]), preference["skip"]):
                row["status"] = "skipped"
    # Mark pending occurrences only after all terms of the row have been checked.
    by_line = {r["line"]: r for r in rows}
    for v in values.values():
        v["pending"] = [by_line[n]["id"] for n in v["lines"] if by_line[n]["status"] not in ("verified", "skipped")]
    counts = {status: sum(r["status"] == status for r in rows) for status in
              ("verified", "skipped", "ambiguous", "unconfirmed", "review", "unverified", "invalid", "unassigned", "incomplete", "excluded")}
    diagrams = [dict(name=name, assigned=sum(name in r["groups"] for r in rows),
                     confirmed=sum(name in r["groups"] and r["status"] in ("verified", "skipped") for r in rows),
                     fixed=not required[n]) for name, n in groups.items()]
    snapshot = dict(rows=rows, variables=list(columns.values()), counts=counts, diagrams=diagrams,
                    stereo_preference=preference)
    return {**snapshot, "digest": fingerprint(encode(snapshot))}

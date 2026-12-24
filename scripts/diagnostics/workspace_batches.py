"""Local batch audit. Run from the repository with python -m scripts.audit_workspace_batches.

Only aggregate diagnostics leave this process. Do not choose manual candidates,
write a revision or assume a reconstructed combination proves claim scope.
"""
import argparse
import json
import os
from collections import Counter
from pathlib import Path
from time import monotonic

from rdkit import rdBase

from markush.chemistry import atom_variable_count, coverage, import_csv, normalize_markush_smiles, rebuild
from markush.substituents.drawing.scratch import job_payload
from markush.jobs.structures import scaffold_candidates
from markush.projects.spreadsheet import import_xlsx
from markush.substituents.drawing.catalog import catalog, drawing_context
from markush.revisions.mutations import combo_key
from markush.work import calculate, propose
from markush.formulas.designs.comparison import geometry


def replay(rows, choice):
    """Re-enter the winning drawing, then bind only its automatic rows to a synthetic prior."""
    if not choice:
        return {"status": "no_candidate"}
    formula = dict(core=normalize_markush_smiles(choice["core"]),
                   x_sites=atom_variable_count(choice) or None, atom_choices=choice.get("atom_choices") or None)
    fresh = catalog(job_payload(formula, None, False, "first", rows, drawing_context(None, [], {})))
    group = dict(formula, name="trial", assignments=fresh["auto"])
    previous = dict(groups=[group], claims=[{}], scope="finite")
    saved = catalog(job_payload(formula, "prior", False, "replay", rows, drawing_context(previous, [], {}),
                                previous=previous))
    keys = {row["id"]: row["key"] for row in rows if not row["problems"]}

    def audit(trial):
        verified, retained = {}, set()
        for key, parts in trial["auto"].items():
            # Replay the same row-specific scaffold stereochemistry as the
            # workspace. Conflicting or ambiguous centers still fail equality.
            evidence = {}
            exact = rebuild(formula["core"], parts, x_sites=atom_variable_count(formula),
                            atom_choices=formula["atom_choices"], input_key=keys[key], evidence=evidence)
            if exact == keys[key]:
                verified[key] = combo_key(parts)
                if evidence.get("centers"):
                    retained.add(key)
        return verified, retained

    (first, first_centers), (second, second_centers) = audit(fresh), audit(saved)
    first_bad = fresh["auto"].keys() - first.keys()
    second_bad = saved["auto"].keys() - second.keys()
    changed = (first.keys() ^ second.keys()) | {k for k in first.keys() & second.keys() if first[k] != second[k]}
    return dict(first_auto=len(fresh["auto"]), replay_auto=len(saved["auto"]),
                changed=len(changed), incorrect=len(first_bad)+len(second_bad),
                incorrect_rows=len(first_bad | second_bad), input_stereo_rows=len(first_centers | second_centers),
                ambiguous=sum(len(f["ids"]) for f in fresh["families"]),
                families=len(fresh["families"]), pending=sum(p["id"] in keys for p in fresh["pending"]),
                invalid=sum(p["id"] not in keys for p in fresh["pending"]))


def audit_series(rows, groups):
    """Rematch each series within its assigned IDs. Do not regroup overlapping cores."""
    totals = Counter()
    for group in groups:
        old = group["assignments"]
        subset = [r for r in rows if r["id"] in old]
        if not geometry(group)["variables"]:
            totals["fixed"] += len(subset)
            continue
        if group.get("combinations") is not None or group.get("sub_definitions"):
            totals["restricted"] += len(subset)
            continue
        formula = dict(core=normalize_markush_smiles(group["core"]), x_sites=atom_variable_count(group) or None,
                       atom_choices=group.get("atom_choices") or None)
        prior = dict(groups=[group], claims=[{}], scope="finite")
        trial = catalog(job_payload(formula, "prior", False, "series", subset,
                                    drawing_context(prior, [], {}), previous=prior))
        for key, parts in trial["auto"].items():
            totals["stable" if combo_key(old[key]) == combo_key(parts) else "changed"] += 1
        totals["ambiguous"] += sum(len(f["ids"]) for f in trial["families"])
        totals["pending"] += len(trial["pending"])
        totals["protected"] += len(trial["protected_ids"])
    return dict(totals)


def audit_file(path):
    reader = import_csv if path.suffix == ".csv" else import_xlsx
    rows = reader(path.read_bytes(), retain_unspecified=True)
    valid = [r for r in rows if not r["problems"]]
    stats = dict(file=path.name, total=len(rows), valid=len(valid), unique=len({r["key"] for r in valid}))
    if not valid:
        return dict(stats, status="no_valid_inputs")
    start = monotonic()
    last = None
    for goal in ("balanced", "single"):
        result = scaffold_candidates(dict(records=rows, workspace_compare=True, design=dict(goal=goal)),
                                     lambda *a, **kw: None, propose, calculate, previous=last)
        groups = [g for c in result["candidates"] for g in c["groups"]]
        if last is None:
            check = coverage(valid, groups)
            stats.update(groups=len(groups), series_verified=len(check["verified_ids"]),
                         series_missing=len(check["missing_ids"]),
                         fixed_groups=sum(not geometry(g)["variables"] for g in groups))
        shelf = result["shelf"]
        options = list(shelf["options"])
        if "existing" in shelf:
            options.append(dict(shelf["existing"], group=groups[0]))
        top = min(options, key=lambda item: item["rank"], default={})
        search = shelf.get("search", {})
        stats[goal] = dict(status=shelf["status"], limited=shelf["limited"], seconds=round(monotonic()-start, 1),
                           search_ms=search.get("cumulative_ms"), budget=search.get("seconds"),
                           reused_options=search.get("reused_options", 0),
                           shortlist=[dict(id=item.get("id"), origin=item.get("origin"),
                                           verified=len(item["verified"]), matched=len(item["matched"]),
                                           ambiguous=len(item["ambiguous"])) for item in options],
                           forward=len(top.get("verified", [])), matched=len(top.get("matched", [])),
                           ambiguous=len(top.get("ambiguous", [])), pending=len(top.get("unresolved", [])),
                           equivalent=len(top.get("equivalent", [])),
                           variables=geometry(top["group"])["variables"] if top else None)
        if shelf["status"] in ("found", "equivalent", "unnecessary"):
            break
        last = result
    stats["replay"] = replay(rows, top.get("group"))
    stats["series_replay"] = audit_series(valid, groups)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="CSV or XLSX files, defaults to all sample batches")
    args = parser.parse_args()
    os.environ["MARKUSH_LOCAL_ONLY"] = "1"
    root = Path(__file__).resolve().parents[2] / "datasets"
    paths = args.files or sorted([*root.glob("*.csv"), *(root/"colleague_projects").glob("*.xlsx")],
                                 key=lambda p: p.stat().st_size)
    failed = False
    for path in paths:
        try:
            with rdBase.BlockLogs():
                result = audit_file(path)
            replayed = result.get("replay", {})
            failed |= bool(replayed.get("incorrect") or replayed.get("changed")
                           or result.get("series_replay", {}).get("changed") or not result["valid"])
        except Exception as exc:
            # Keep an invalid workbook from suppressing the rest of the audit.
            result = dict(file=path.name, error=type(exc).__name__)
            failed = True
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())

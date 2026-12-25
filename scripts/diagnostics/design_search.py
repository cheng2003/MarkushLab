"""Offline, aggregate-only trace of the workspace design shortlist or a fixed formula replay."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
from time import monotonic
from unittest.mock import patch

from rdkit import rdBase

from markush.chemistry import atom_variable_count, import_csv, normalize_markush_smiles
from markush.formulas.designs import comparison
from markush.formulas.designs.runs import ALGORITHM
from markush.infrastructure.serialization import encode, fingerprint
from markush.jobs.structures import scaffold_candidates
from markush.projects.spreadsheet import import_xlsx
from markush.revisions.mutations import combo_key
from markush.substituents.drawing.catalog import catalog, drawing_context
from markush.substituents.drawing.scratch import job_payload
from markush.substituents.fragments.index import fragment_index
from markush.work import calculate, propose
from scripts.diagnostics.workspace_batches import replay


def digest(value):
    return fingerprint(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def formula(group):
    return dict(
        core=normalize_markush_smiles(group["core"]),
        x_sites=atom_variable_count(group) or None,
        atom_choices=group.get("atom_choices") or None,
    )


def fixed_result(rows, group):
    """Hash ordered decisions and the full index. Counts alone cannot detect swapped IDs."""
    fixed = formula(group)
    payload = job_payload(fixed, None, False, "first", rows, drawing_context(None, [], {}))
    trial = catalog(payload)
    choices = [
        (row["id"], combo_key(trial["auto"][row["id"]]) if row["id"] in trial["auto"] else None)
        for row in rows
    ]
    return dict(
        formula=digest(fixed),
        assignments=digest(choices),
        index=digest(fragment_index(payload, trial)),
        replay=replay(rows, fixed),
    )


@contextmanager
def _trace_trials(events):
    # Only for this single-process CLI. Observe the budget, never replace the actual clock.
    run = comparison.experiment

    def observed(*args, **kwargs):
        result = run(*args, **kwargs)
        events.append(
            dict(budget=kwargs["budget"], proposals=len(result["proposals"]), limited=result["limited"])
        )
        return result

    with patch.object(comparison, "experiment", observed):
        yield


def shortlist(result):
    shelf = result["shelf"]
    options = list(shelf["options"])
    if "existing" in shelf:
        options.append(dict(shelf["existing"], group=result["candidates"][0]["groups"][0]))
    items = []
    for item in options:
        origin = item.get("origin", "existing")
        # Only report controlled origin names, never free-form suggestions or molecule text.
        if origin not in {
            "existing",
            "跨组共同骨架",
            "跨组骨架备选",
            "主要结构系列",
            "保留较大母核的系列",
            "备选切分位置",
        }:
            origin = "局部试算"
        items.append(
            dict(
                formula=digest(formula(item["group"])),
                origin=origin,
                rank=item["rank"],
                verified=len(item["verified"]),
                matched=len(item["matched"]),
            )
        )
    # Same first minimum as the batch audit, including the existing group as a possible last entry.
    winner = min(range(len(items)), key=lambda i: items[i]["rank"], default=None)
    return items, winner, options[winner]["group"] if winner is not None else None


def audit(rows, *, fixed=None, extend=False):
    summary = dict(
        ordered_input=fingerprint(encode(rows)),
        rows=len(rows),
        algorithm=ALGORITHM,
        python=platform.python_version(),
        rdkit=rdBase.rdkitVersion,
    )
    if fixed is not None:
        return dict(summary, mode="fixed", result=fixed_result(rows, fixed))
    rounds = []
    previous = chosen = None
    goals = [("balanced", "standard"), ("single", "standard")]
    if extend:
        goals.append(("single", "extended"))
    for goal, intensity in goals:
        trials = []
        start = monotonic()
        with _trace_trials(trials):
            current = scaffold_candidates(
                dict(records=rows, workspace_compare=True, design=dict(goal=goal, intensity=intensity)),
                lambda *a, **kw: None,
                propose,
                calculate,
                previous=previous,
            )
        elapsed = round((monotonic() - start) * 1000)
        shelf = current["shelf"]
        items, winner, chosen = shortlist(current)
        allowed = (
            "seconds",
            "target_seconds",
            "attempted",
            "exact_candidates",
            "cumulative_ms",
            "reused_options",
            "reused_rows",
            "alignment_ms",
            "elapsed_ms",
            "limited",
        )
        search = {key: shelf["search"][key] for key in allowed if key in shelf.get("search", {})}
        rounds.append(
            dict(
                goal=goal,
                intensity=intensity,
                resumed=previous is not None,
                elapsed_ms=elapsed,
                status=shelf["status"],
                limited=shelf["limited"],
                search=search,
                trials=trials,
                examined=shelf.get("examined"),
                shortlist=items,
                first_minimum=winner,
            )
        )
        if shelf["status"] in ("found", "equivalent", "unnecessary"):
            break
        previous = current
    return dict(
        summary, mode="automatic", rounds=rounds, result=fixed_result(rows, chosen) if chosen else None
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fixed", type=Path, help="local JSON containing a formula object")
    mode.add_argument("--extend", action="store_true", help="continue an incomplete single search")
    args = parser.parse_args()
    os.environ["MARKUSH_LOCAL_ONLY"] = "1"
    reader = {".csv": import_csv, ".xlsx": import_xlsx}.get(args.input.suffix.lower())
    if reader is None:
        parser.error("Expected CSV or XLSX")
    with rdBase.BlockLogs():
        fixed = json.loads(args.fixed.read_text(encoding="utf-8-sig"))["formula"] if args.fixed else None
        if args.fixed and not isinstance(fixed, dict):
            parser.error("Expected a formula object")
        rows = reader(args.input.read_bytes(), retain_unspecified=True)
        if not any(not row["problems"] for row in rows):
            parser.error("No valid inputs")
        out = audit(rows, fixed=fixed, extend=args.extend)
    print(json.dumps(out, ensure_ascii=False))
    check = (out["result"] or {}).get("replay", {})
    return int(bool(check.get("incorrect") or check.get("changed")))


if __name__ == "__main__":
    raise SystemExit(main())

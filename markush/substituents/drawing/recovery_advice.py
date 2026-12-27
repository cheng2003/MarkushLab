"""One bounded, local comparison. A diagnostic cannot issue a commit ticket."""

from collections import defaultdict
from time import monotonic

from rdkit import Chem
from rdkit.Chem.Scaffolds.MurckoScaffold import GetScaffoldForMol

from markush.chemistry import decompose, molecule, normalize_markush_smiles
from markush.contracts import Group, Revision
from markush.formulas.designs.review import batch_review, compare_outcomes
from markush.revisions.conflicts import Stage1Conflict
from .catalog import catalog


def _families(records, missed, deadline):
    """A repeated ring framework is a review cue, not a shared assignment."""
    families = defaultdict(list)
    scanned = 0
    for row in records:
        if row["id"] not in missed:
            continue
        if monotonic() >= deadline:
            break
        if row.get("problems") or row.get("warnings") or not row.get("key") or len(row["key"]) > 600:
            continue
        try:
            mol = molecule(row["key"])
            if not mol or len(Chem.GetMolFrags(mol)) != 1:
                continue
            scaffold = GetScaffoldForMol(mol)
            if monotonic() >= deadline:
                break
            scanned += 1
            if scaffold and scaffold.GetNumHeavyAtoms() >= 5:
                families[Chem.MolToSmiles(scaffold)].append(row)
        except (RuntimeError, ValueError, OverflowError):
            continue
    ordered = sorted(families.items(), key=lambda item: (-len(item[1]), item[1][0]["id"]))
    return [(core, subset) for core, subset in ordered if len({r["key"] for r in subset}) >= 2], scanned


def _series(families, deadline):
    """Only the largest repeated framework can trigger this additional local calculation."""
    if not families or monotonic() >= deadline:
        return None
    core, subset = families[0]
    result = decompose(subset, core, "另列通式")
    if len(result["groups"]) != 1 or result["pending"]:
        return None
    group = result["groups"][0]
    if set(group["assignments"]) != {r["id"] for r in subset}:
        return None
    return dict(core=normalize_markush_smiles(group["core"]), recovered_ids=sorted(group["assignments"]))


def _as_group(name, source, selections):
    fields = {k: source[k] for k in ("core", "x_sites", "atom_choices", "x1") if source.get(k)}
    return Group(name=name, assignments=selections, **fields)


def _compare(batch, trial, rows, missed, hint, series, deadline):
    from markush.work import calculate

    if not hint or monotonic() >= deadline:
        return None
    formula = {k: hint[k] for k in ("core", "x_sites", "atom_choices", "x1") if hint.get(k)}
    other = catalog(dict(records=rows, formula=formula, protected=[], history={}))
    if monotonic() >= deadline or other.get("network", {}).get("blocked"):
        return None
    old, proposed = trial["auto"], other["auto"]
    # For separate series each old hit needs an explicit negative on the second drawing.
    # A missing result, ambiguous choice or interrupted search cannot prove separation.
    expected_misses = set(old) if series else set()
    pending = other["pending"]
    if (
        other["families"]
        or (series and proposed.keys() & old.keys())
        or len(pending) != len(expected_misses)
        or any(p["code"] != "template_mismatch" for p in pending)
        or {p["id"] for p in pending} != expected_misses
    ):
        return None
    combined = {**old, **proposed} if series else proposed
    if set(combined) != {r["id"] for r in rows}:
        return None
    changes = compare_outcomes(old, combined)
    if (
        not changes["gained"]
        or not changes["preserved"]
        or not set(changes["gained"]) <= missed
        or set(changes["gained"]) != set(hint["recovered_ids"])
    ):
        return None
    groups = [_as_group("另列通式" if series else "局部调整", formula, proposed)]
    if series and old:
        groups.insert(0, _as_group("原通式", trial, old))
    # Do not persist, replace a draft, call a provider or offer an apply operation.
    rules = Revision(
        batch_id=batch,
        stage=1,
        title="本机核对副本",
        scheme="grouped" if len(groups) > 1 else "unique",
        groups=groups,
        reason="范围比较",
    ).model_dump()
    if monotonic() >= deadline:
        return None
    proof = calculate(rows, rules, [], lambda _: None)
    if monotonic() >= deadline or set(proof["verified_ids"]) != set(combined):
        return None
    scope = proof["draft_scope"]
    checks = proof["validation"]["checks"]
    if any(not ok for key, ok in checks.items() if key != "scope") or proof["validation"]["issues"]:
        return None
    complete = bool(
        scope["complete"]
        and not scope["failed_combinations"]
        and not scope.get("unverified_ids")
        and not scope.get("review")
    )
    return dict(
        **changes,
        kind="series" if series else "adjust",
        core=formula["core"],
        remaining=sorted({r["id"] for r in rows} - combined.keys()),
        scope_complete=complete,
        extra_count=scope["extra_count"] if complete else None,
    )


def recovery_advice(batch, trial, records, *, eligible, proposals=(), seconds=3):
    """Preserve existing hints when an additional comparison is unavailable."""
    deadline = monotonic() + seconds
    protected = set().union(*(trial.get(k, ()) for k in ("excluded_ids", "undoable_ids", "protected_ids")))
    report = batch_review(
        records,
        matched=trial["auto_ids"],
        ambiguous=[i for family in trial["families"] for i in family["ids"]],
        pending=trial["pending"],
        protected=protected,
    )
    report["options"] = []
    missed = {p["id"] for p in trial["pending"] if p["code"] == "template_mismatch"} - protected
    families = []
    if (
        len(missed) > 1
        and seconds > 0
        and not trial.get("positions")
        and not trial.get("network", {}).get("blocked")
    ):
        families, scanned = _families(records, missed, min(deadline, monotonic() + 0.65))
        report["frameworks"] = [
            dict(first=items[0]["id"], ids=[r["id"] for r in items]) for _, items in families[:5]
        ]
        report["scanned"] = scanned
        report["missed"] = len(missed)
        if families and report["next"] == "compare":
            top = families[0][1]
            report["summary"] = f"先看 {top[0]['id']}，有 {len(top)} 条未匹配结构具有同一环骨架。"
    if (
        not eligible
        or report["next"] != "compare"
        or not trial["pending"]
        or protected
        or any(trial.get(k) for k in ("pins", "positions", "families", "expected_head"))
        or trial.get("network", {}).get("blocked")
        or any(p["code"] != "template_mismatch" for p in trial["pending"])
    ):
        return report
    if (
        seconds <= 0
        or len(records) > 32
        or len({r["id"] for r in records}) != len(records)
        or any(r.get("warnings") or r["problems"] or not r.get("key") or len(r["key"]) > 180 for r in records)
    ):
        report["skipped"] = True
        return report
    try:
        option = proposals[0] if proposals else _series(families, deadline)
        answer = _compare(batch, trial, records, missed, option, not proposals, deadline)
        if answer:
            report["options"].append(answer)
        if (option and not answer) or monotonic() >= deadline:
            report["skipped"] = True
    except (Stage1Conflict, ValueError, RuntimeError, KeyError, OverflowError):
        report["skipped"] = True
    return report

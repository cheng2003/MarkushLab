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
    """Prepare one framework at a time. Only full verification can publish it."""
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


def _covers_batch(proof, identifiers):
    """Full row attribution and draft coverage are independent obligations."""
    scope, validation = proof["draft_scope"], proof["validation"]
    return (
        set(proof["verified_ids"]) == identifiers
        and validation.get("status") in {"partial", "expanded", "verified"}
        and not validation["issues"]
        and all(ok for key, ok in validation["checks"].items() if key != "scope")
        and not scope.get("input_issue_count")
        and not scope["missing_ids"]
        and not scope["unverified_ids"]
        and set(scope.get("covered_ids", ())) == identifiers
    )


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
    if monotonic() >= deadline or not _covers_batch(proof, set(combined)):
        return None
    scope = proof["draft_scope"]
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


def _portfolio(batch, trial, records, missed, families, deadline):
    """A single disjoint partition. Verify all negative edges, then the whole draft."""
    from markush.formulas.designs.representatives import recommend
    from markush.work import calculate

    if not 2 <= len(families) <= 3 or monotonic() >= deadline:
        return None
    all_ids = {r["id"] for r in records}
    old = trial["auto"]
    if (
        not old
        or set(trial["auto_ids"]) != old.keys()
        or len(trial["pending"]) != len(missed)
        or missed != all_ids - old.keys()
        or missed & old.keys()
    ):
        return None
    if set.union(*({r["id"] for r in subset} for _, subset in families)) != missed:
        return None
    if len(records) > 96 or any(len(r["key"]) > 180 for r in records):
        return None
    groups = [_as_group("原通式", trial, old)] if old else []
    decisions, covered = [], set(old)
    for core, subset in families:
        if monotonic() >= deadline:
            return None
        wanted = {r["id"] for r in subset}
        if covered & wanted or len(wanted) != len(subset):
            return None
        chosen = recommend(subset, min(4, len(subset)))
        by_line = {r["line"]: r for r in subset}
        seeds = [by_line[item["line"]] for item in chosen]
        if len(seeds) < 2 or len(by_line) != len(subset):
            return None
        # Prefer a smaller site set inferred from representatives. A missed arm
        # is detected across the entire batch before trying all family members.
        candidates = [seeds, subset] if len(seeds) < len(subset) else [subset]
        seen = set()
        for source in candidates:
            if monotonic() >= deadline:
                return None
            try:
                hint = _series([(core, source)], deadline)
                if not hint or hint["core"] in seen or monotonic() >= deadline:
                    continue
                seen.add(hint["core"])
                other = catalog(
                    dict(records=records, formula={"core": hint["core"]}, protected=[], history={})
                )
            except (RuntimeError, ValueError, OverflowError):
                continue
            pending = other["pending"]
            if (
                monotonic() >= deadline
                or other["families"]
                or other.get("positions")
                or other.get("network", {}).get("blocked")
                or set(other["auto"]) != wanted
                or len(pending) != len(all_ids - wanted)
                or {r["id"] for r in pending if r["code"] == "template_mismatch"} != all_ids - wanted
            ):
                continue
            groups.append(_as_group("补充通式" + str(len(decisions) + 1), hint, other["auto"]))
            decisions.append(
                dict(
                    core=hint["core"],
                    ids=sorted(wanted),
                    examples=[r["id"] for r in seeds],
                    basis="代表分子" if source is seeds else "该组全部分子",
                )
            )
            covered.update(wanted)
            break
        else:
            return None
    if covered != all_ids or monotonic() >= deadline:
        return None
    rules = Revision(
        batch_id=batch, stage=1, title="未匹配系列核对", scheme="grouped", groups=groups, reason="范围比较"
    ).model_dump()
    proof = calculate(records, rules, [], lambda _: None)
    if monotonic() >= deadline or not _covers_batch(proof, all_ids):
        return None
    scope = proof["draft_scope"]
    complete = bool(
        scope["complete"]
        and not scope["failed_combinations"]
        and not scope.get("unverified_ids")
        and not scope.get("review")
    )
    return dict(
        series=decisions,
        gained=sorted(missed),
        retained=len(old),
        scope_complete=complete,
        extra_count=scope["extra_count"] if complete else None,
    )


def recovery_advice(batch, trial, records, *, eligible, proposals=(), seconds=3):
    """Preserve existing hints when an additional comparison is unavailable."""
    deadline = monotonic() + seconds
    protected = set().union(*(trial.get(k, ()) for k in ("excluded_ids", "undoable_ids", "protected_ids")))
    # Exact alternate mappings are decisions, not unfinished computations.
    paths = {p["id"] for p in trial["pending"] if p.get("diagnosis", {}).get("kind") == "stereo_mapping"}
    report = batch_review(
        records,
        matched=trial["auto_ids"],
        ambiguous=paths.union(i for family in trial["families"] for i in family["ids"]),
        pending=[p for p in trial["pending"] if p["id"] not in paths],
        protected=protected,
    )
    report["options"] = []
    if paths and report["next"] == "choose":
        report["summary"] = f"{len(paths)} 条有多种可还原的手性对应，请先核对位置。"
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
        or len(records) > 96
        or len({r["id"] for r in records}) != len(records)
        or any(r.get("warnings") or r["problems"] or not r.get("key") or len(r["key"]) > 180 for r in records)
    ):
        report["skipped"] = True
        return report
    # Preserve a complete single-edit option before considering extra groups.
    if proposals and len(records) <= 32:
        try:
            adjustment = _compare(batch, trial, records, missed, proposals[0], False, deadline)
            if adjustment:
                report["options"].append(adjustment)
                return report
        except (Stage1Conflict, ValueError, RuntimeError, KeyError, OverflowError):
            pass
    if 2 <= len(families) <= 3:
        try:
            portfolio = _portfolio(batch, trial, records, missed, families, deadline)
            if portfolio:
                report["portfolio"] = portfolio
                return report
        except (Stage1Conflict, ValueError, RuntimeError, KeyError, OverflowError):
            report["skipped"] = True
    if proposals or len(records) > 32:
        report["skipped"] = True
        return report
    try:
        option = _series(families, deadline)
        answer = _compare(batch, trial, records, missed, option, True, deadline)
        if answer:
            report["options"].append(answer)
        if (option and not answer) or monotonic() >= deadline:
            report["skipped"] = True
    except (Stage1Conflict, ValueError, RuntimeError, KeyError, OverflowError):
        report["skipped"] = True
    return report

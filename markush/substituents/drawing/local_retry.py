"""Conservative second pass for unfinished rows in a fresh drawing job."""

from collections import Counter
from time import monotonic

from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import atom_variable_count, molecule
from markush.formulas.network_check import ordered_search, search_order
from markush.substituents.matching import candidates, site_equivalence

MAX_RETRY_ROWS = 64
MAX_RETRY_SECONDS = 2.0
MAX_REPEAT_FAILURES = 3
RECOVERABLE = {"calculation_failed", "search_limited", "ownership_pending"}


def _solve_one(formula, row):
    # Start with a clean search. A factored port assignment whose ownership
    # was uncertain in the first pass must compete with every other placement.
    if not atom_variable_count(formula):
        return candidates.solve_rows(formula, [row])
    # Reuse the large-X solver's necessary heavy atom test even for a small
    # domain: an impossible X variant may have exhausted the shared budget.
    # Keep the union over ALL placements and the original formula/limits.
    core, positions, domains = candidates._scaffold_parts(formula)
    query, columns = candidates._x_query(core, positions, domains)
    options = candidates._x_options(molecule(row["key"]), query, columns, domains)
    if not options:
        return {}, {}
    return candidates._solve_options(formula, {row["id"]: row}, options)


def retry_unfinished(payload, active, network, auto, pending):
    """Return a summary and promoted ids. All later review gates still apply."""
    if payload.get("pins") or payload.get("network_strategy") or search_order.get():
        return None, set()
    skip = set(auto)
    for name in ("history", "protected", "fragment_locks", "matching_assignments", "partial_evidence"):
        skip.update(payload.get(name) or ())
    counts = Counter(r["id"] for r in active)
    groups = (network or {}).get("groups", ())
    focus = next((g for g in groups if g.get("ring")), None)
    mode = "rings" if focus else "anchors"
    if not focus and groups:
        focus = groups[0]

    attempts, recovered, limited = 0, set(), False
    deadline = monotonic() + MAX_RETRY_SECONDS
    # Search limits may respond to a different ordering. Spend the budget on
    # them first. Do not replay the same calculation failure across a series.
    repeated = 0
    ordered = sorted(active, key=lambda r: pending.get(r["id"], {}).get("code") == "calculation_failed")
    for row in ordered:
        key = row["id"]
        item = pending.get(key)
        if (
            not item
            or item.get("code") not in RECOVERABLE
            or key in skip
            or counts[key] != 1
            or row["problems"]
            or item.get("options")
            or item.get("alignments")
            or item.get("candidates_truncated")
        ):
            continue
        if attempts >= MAX_RETRY_ROWS or monotonic() >= deadline or repeated >= MAX_REPEAT_FAILURES:
            limited = True
            break
        checkpoint()
        attempts += 1
        review = {}
        raised = False
        try:
            with ordered_search(mode, focus):
                extra, review = _solve_one(payload["formula"], row)
            parts = extra.get(key)
            # Projection checks full isomeric identity, missing sites and every
            # source atom alignment. A forward rebuild alone cannot settle a row.
            valid = (
                parts
                and not review
                and monotonic() < deadline
                and site_equivalence._projected(row, payload["formula"], parts)
            )
        except (candidates.CandidateSearchLimit, TimeoutError):
            valid = False
        except (ValueError, RuntimeError, OverflowError):
            raised = True
            valid = False
        checkpoint()
        # The solver has its own cooperative limit. Reject even a completed
        # answer returned after the shared deadline and do not start another.
        if monotonic() >= deadline:
            limited = True
            break
        failed_again = item["code"] == "calculation_failed" and (
            raised or review.get(key, {}).get("code") == "calculation_failed"
        )
        repeated = repeated + 1 if failed_again else 0
        if valid:
            auto[key] = parts
            del pending[key]
            recovered.add(key)
    summary = dict(attempts=attempts, limited=limited) if attempts else None
    return summary, recovered

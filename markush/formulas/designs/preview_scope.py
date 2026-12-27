"""Optional comparison of free combinations for small, fully assigned drawings."""

from markush.chem.coverage import coverage
from markush.claims.scope_audit import audit_stage1_scope
from markush.contracts import Revision


def preview_extras(rows, group, terms, *, limit=128):
    """Return an exact extra count or None. This preview never authorizes a draft."""
    if not terms or len(rows) > 64 or len(terms) != len(rows):
        return None
    if any(r.get("problems") or r.get("warnings") for r in rows):
        return None
    if set(terms) != {r["id"] for r in rows}:
        return None
    try:
        rules = Revision(
            batch_id="preview",
            stage=1,
            title="候选范围对照",
            groups=[dict(group, name="候选", x_sites=group.get("x_sites") or None, assignments=terms)],
        ).model_dump()
        proof = coverage(rows, rules["groups"], limit=limit)
        if not proof["complete"] or proof["issues"] or set(proof["verified_ids"]) != set(terms):
            return None
        scope = audit_stage1_scope(
            rows, rules, proof["generated_smiles"], limit=limit, input_chirality=proof.get("input_chirality")
        )
        if (
            scope["complete"]
            and not scope["review"]
            and not scope["failed_combinations"]
            and not scope["missing_ids"]
            and not scope["unverified_ids"]
        ):
            return scope["extra_count"]
    except (RuntimeError, ValueError, OverflowError, IndexError):
        # An optional text/combination check must not discard the matching results.
        return None
    return None

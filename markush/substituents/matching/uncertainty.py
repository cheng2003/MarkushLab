"""An unfinished competing match cannot be eliminated as a chemical mismatch."""

# The first applicable code is the stable review label. Preserve every reason.
UNRESOLVED_COMPETITOR = (
    "ownership_pending",
    "calculation_failed",
    "search_limited",
    "timeout",
    "mapping_limit",
    "prior_unresolved",
    "stereo_missing",
    "drawing_blocked",
)


def competitor_evidence(issues):
    codes = {entry["code"] for _, entry in issues}
    code = next(code for code in UNRESOLVED_COMPETITOR if code in codes)
    reasons = sorted((target, entry["reason"]) for target, entry in issues)
    return dict(code=code, reason="；".join(f"{target} · {message}" for target, message in reasons))

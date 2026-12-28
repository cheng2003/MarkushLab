"""Combine local representative trials with an optional, request-scoped adviser."""
from collections.abc import Sequence
from itertools import chain

from markush.infrastructure.ai_preview import checkpoint
from markush.substituents.drawing import ownership
from markush.substituents.drawing.identity import drawing_key
from markush.substituents.fragments.quality import fragment_profile
from markush.substituents.matching.candidates import solve_rows
from .advice_types import Advice, BeforeSend, RankingCandidate
from .trials import chain_segments as chain_segments, run_trial, view_key as view_key


# Limit extra profiling work only. Crossing this limit must never discard
# options or change the reconstruction/ownership evidence from solve_rows.
MAX_REVIEW_TERMS = 8192


def __getattr__(name):
    # Older clients replace complete() through this alias. Do not load a provider
    # for background comparison or a purely local representative trial.
    if name == "workbuddy_sdk":
        from markush.agents import representative_advice
        return representative_advice.workbuddy_sdk
    raise AttributeError(name)


def can_advise(feature):
    from markush.workspace_advice import can_advise as available
    return available(feature)


def request_advice(*args, **kwargs):
    from markush.workspace_advice import request_advice as send
    return send(*args, **kwargs)


def rank_proposals(options: Sequence[RankingCandidate], before_send: BeforeSend) -> Advice:
    from markush.agents.representative_advice import rank_proposals as rank
    return rank(options, before_send, available=can_advise, send=request_advice)


def _review_cost(auto, menus):
    """Measure terms to inspect, never an assignment or an estimate of final claim scope."""
    # Pool the available choices, not their Cartesian product. A term that can
    # occur on either side must be inspected at both sites. fragment_profile
    # deduplicates equivalent SMILES and keeps direction and stereochemistry.
    terms = set()
    for parts in chain(auto.values(), chain.from_iterable(menus)):
        checkpoint()
        terms.update(parts)
        if len(terms) > MAX_REVIEW_TERMS:
            return None

    def readings():
        for term in terms:
            checkpoint()
            yield term

    try:
        profile = fragment_profile({0: readings()})
    except (ValueError, RuntimeError):
        # Unknown is ranked after a measured cost. Never use a partial sum.
        return None
    return {key: profile[key] for key in ("largest", "total_atoms", "max_per_site")}


def evaluate(group, rows, *, unbound=True, constraints=None, pins=None):
    from markush.substituents.matching.port_search import port_search
    folded = []
    search = None
    if unbound:
        context = constraints or {}
        previous = context.get("previous")
        history = context.get("history", {})
        protected = ownership.for_drawing(history, drawing_key(group))
        protected.update(dict.fromkeys(context.get("protected", ())))
        preferred = (ownership.matching_assignments(group, previous["groups"], context, records=rows)
                     if previous else None)
        bound = dict(group, pins=pins) if pins else group
        search = port_search(bound, protected=protected, preferred=preferred)
    auto, pending = solve_rows(group, rows, search=search) if search else solve_rows(group, rows)
    if unbound and pending:
        folded = ownership.fold_assignments(bound, rows, auto, pending, existing=bool(previous),
                                            preferred=preferred, protected=protected)
    if search:
        folded = [k for k in auto if k in search.reduced or k in folded]
    ambiguous = [key for key, issue in pending.items() if issue["code"] == "ambiguous_assignment"]
    unresolved = [dict(id=key, code=item["code"], reason=item["reason"]) for key, item in pending.items()
                  if key not in ambiguous]
    # Ambiguity alone is not evidence: require a concrete verified combination.
    verified = [r["id"] for r in rows if not r["problems"] and
                (r["id"] in auto or pending.get(r["id"], {}).get("options"))]
    summary = dict(matched=list(auto), ambiguous=ambiguous, unresolved=unresolved,
                   fragments=fragment_profile(auto), verified=verified, equivalent=folded)
    # A partial menu can still contain a reconstruction. Preserve that proof
    # but do not measure the review cost of a subset of choices as a whole.
    menus = [pending[key] for key in verified if key not in auto]
    if menus and all(m["code"] == "ambiguous_assignment" and not m.get("candidates_truncated") for m in menus):
        cost = _review_cost(auto, (m["options"] for m in menus))
        if cost is not None:
            summary["review_cost"] = cost
    return summary, auto, pending


def experiment(rows, body, view, mols, maps, before_send, *, budget=18, constraints=None, capture=None):
    # Preserve disabled-model warnings without preparing graph moves when the
    # capability is unavailable. Every request rechecks its own authorization.
    allow_moves = body.use_model and can_advise("representatives")
    choose = None
    if allow_moves:
        from markush.agents.representative_advice import bounded_ranking
        choose = bounded_ranking(rank_proposals, before_send, rounds=body.rounds)
    elif body.use_model:
        def disabled(_options):
            return {"warning": "外部模型未启用。已保留本机试算。"}
        choose = disabled

    return run_trial(rows, body, view, mols, maps, evaluate=evaluate,
                     choose=choose, allow_moves=allow_moves,
                     before_send=before_send, budget=budget, constraints=constraints, capture=capture)

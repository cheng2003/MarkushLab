"""Combine local representative trials with an optional, request-scoped adviser."""
from collections.abc import Sequence

from markush.substituents.drawing import ownership
from markush.substituents.drawing.identity import drawing_key
from markush.substituents.fragments.quality import fragment_profile
from markush.substituents.matching.candidates import solve_rows
from .advice_types import Advice, BeforeSend, RankingCandidate
from .trials import chain_segments as chain_segments, run_trial, view_key as view_key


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
    return dict(matched=list(auto), ambiguous=ambiguous, unresolved=unresolved, fragments=fragment_profile(auto),
                verified=verified, equivalent=folded), auto, pending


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

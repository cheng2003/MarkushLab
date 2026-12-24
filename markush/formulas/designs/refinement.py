"""Generate bounded local proposals from missed rows, then recheck every input per round."""
from collections import Counter
from time import monotonic

from markush.chemistry import atom_variable_count, rebuild
from markush.substituents.matching.candidates import MAX_GAP_ROWS, solve_rows, suggest_missing_site


def refinements(trial, records, *, seconds=4, rounds=3):
    """Leave ambiguous, protected and invalid rows visible. The caller can only start another preview."""
    if (seconds <= 0 or not trial.get("auto") or len(records) > MAX_GAP_ROWS or atom_variable_count(trial)
            or any(trial.get(k) for k in ("atom_choices", "expected_head", "protected_ids", "pins",
                                          "excluded_ids", "undoable_ids"))):
        return []
    rows = {r["id"]: r for r in records if not r["problems"] and r.get("key")}
    if len(rows) != sum(not r["problems"] and bool(r.get("key")) for r in records):
        return []
    old = trial["auto"]
    if not old.keys() <= rows.keys():
        return []
    deadline, chain = monotonic()+seconds, []
    pending = {p["id"]:p for p in trial["pending"]}
    held = {k for family in trial.get("families",[]) for k in family.get("ids",[])}
    invalid = {r["id"] for r in records if r["problems"]}
    core = trial["core"]
    for turn in range(rounds):
        missed = sorted((k for k, p in pending.items() if p["code"] == "template_mismatch"
                         and k in rows and not rows[k].get("warnings")), key=lambda k: rows[k]["key"])
        if not missed or monotonic() >= deadline:
            break
        probes = [missed] + [[key] for key in missed[:6]] if len(missed)>1 else [missed]
        checked = set()
        best = None
        for sample in probes:
            if monotonic() >= deadline:
                break
            seed = dict(core=core, auto=old, pending=[dict(pending[k], id=k) for k in sample])
            chosen = [rows[k] for k in [*old, *sample]]
            option = suggest_missing_site(seed, chosen)
            if not option and sample == missed:
                from .chain_length import suggest_length
                option = suggest_length(seed, chosen)
            if not option or option["core"] in checked:
                continue
            checked.add(option["core"])
            formula = {k:option[k] for k in ("core","x_sites","atom_choices") if k in option}
            try:
                auto, left = solve_rows(formula, list(rows.values()))
                gained = set(auto)-set(old)
                if (not old.keys() <= auto.keys() or not gained or not gained <= set(missed)
                        or not held <= left.keys()):
                    continue
                if any(k not in left or left[k]["code"] != p["code"]
                       for k,p in pending.items() if k not in missed and k in rows):
                    continue
                # Re-prove the same change on all newly gained examples together.
                proof = dict(core=core, auto=old, pending=[dict(pending[k], id=k) for k in sorted(gained)])
                evidence = [rows[k] for k in [*old,*sorted(gained)]]
                if option.get("kind") == "length":
                    from .chain_length import suggest_length
                    confirmed = suggest_length(proof, evidence)
                else:
                    confirmed = suggest_missing_site(proof, evidence)
                if not confirmed or confirmed["core"] != option["core"]:
                    continue
                if any(rebuild(formula["core"], terms,
                               x_sites=formula.get("x_sites",0), atom_choices=formula.get("atom_choices"),
                               input_key=rows[k]["key"]) != rows[k]["key"]
                       for k,terms in auto.items()):
                    continue
            except (ValueError, RuntimeError, KeyError):
                continue
            score = (len(gained), -len(left))
            if best is None or score > best[0]:
                best = score, confirmed, auto, left
            if gained == set(missed):
                break
        if not best or monotonic() >= deadline:
            break
        _, option, auto, left = best
        chain.append(dict(option, turn=turn+1, after=len(auto), recovered_ids=sorted(auto.keys()-old.keys()),
                          remaining=sorted(left.keys() | invalid), reasons=dict(Counter(p["code"] for p in left.values()))))
        old, pending, core = auto, left, option["core"]
        if option.get("kind") in {"length","atom"}:
            break
    return chain

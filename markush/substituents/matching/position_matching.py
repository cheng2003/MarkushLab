"""Merge concrete position trials without losing endpoint identity or suggesting arbitrary matches."""
from collections import defaultdict
from time import monotonic

from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import atom_variable_count, rebuild
from .cut_preferences import site_names
from .candidates import MAX_ROW_CHOICES
from .uncertainty import UNRESOLVED_COMPETITOR, competitor_evidence
from markush.revisions.changes import Stage1Conflict
from markush.revisions.mutations import combo_key
from markush.formulas.variable_attachment import expand, scope_diagram

# A fully checked result is required even if an earlier variant was unique.
MAX_EVALUATIONS = 50000
SEARCH_SECONDS = 180


def concrete(main, case):
    return dict(core=case["core"], x_sites=atom_variable_count(main) or None,
                atom_choices=main.get("atom_choices"),
                attachment=dict(template=main["core"], rule=main["positions"], landing=case["landing"]))


def selected_cases(trial, body, applied):
    options = {(f["key"],o["key"]):o["landing_id"] for f in trial["families"] for o in f["options"]}
    by_id = {**trial["auto_landing"], **{key:options[s.family,s.option]
             for s in body.selections for key in s.ids}}
    return {key:concrete(trial,trial["landings"][by_id[key]]) for key in applied}


def _collect(payload, rows, cases):
    from markush.substituents.drawing.catalog import catalog
    hits, failures, misses = defaultdict(list), {}, {}
    locations = defaultdict(list)
    deadline = monotonic()+SEARCH_SECONDS
    if len(rows)*len(cases)>MAX_EVALUATIONS:
        raise ValueError("待核对的编号与连接图组合过多，未开始匹配。请缩小位置范围或指定组合。")
    for label, case in cases.items():
        checkpoint()
        if monotonic()>deadline:
            raise ValueError("位置搜索未完成，未采用部分结果。请缩小位置范围或指定组合。")
        group = concrete(payload["formula"],case)
        group.pop("attachment")
        if payload.get("pins"):
            from markush.revisions.structure_locks import validate
            try:
                group_pins = [validate(pin,group) for pin in payload["pins"]]
            except (Stage1Conflict,ValueError) as exc:
                raise ValueError("所选位置会改变或混淆锁定选区，请缩小位置范围或调整本次选区。") from exc
        else:
            group_pins = []
        result = catalog(dict(formula=group,records=rows,protected=[],history={},
                              pins=group_pins,
                              expected_head=payload.get("expected_head"),
                              check_cut_preference=payload.get("check_cut_preference",False)))
        if monotonic()>deadline:
            raise ValueError("位置搜索未完成，未采用部分结果。请缩小位置范围或指定组合。")
        strategies = defaultdict(list)
        for plan in [*result["position_choices"], *result.get("batch_cuts",{}).get("plans",())]:
            for key, choice in plan["options_by_id"].items():
                strategies[key,choice].append((plan.get("kind","position"),plan["title"],plan.get("detail","")))
        for entry in result["pending"]:
            key = entry["id"]
            if entry["code"] in UNRESOLVED_COMPETITOR:
                locations[key].append((case["title"], entry))
            else:
                misses.setdefault(key,entry)

        def drawings(key, parts, option=None):
            variants = result.get("stereo_rings", {}) if option is None else option.get("ring_variants", {})
            overrides = variants.get(key, {})
            return {t: overrides.get(t, result.get("rings", {}).get(t)) for t in parts
                    if t in overrides or t in result.get("rings", {})}

        for key, parts in result["auto"].items():
            hits[key].append((label,parts,True,[],drawings(key, parts)))
        for family in result["families"]:
            for key in family["ids"]:
                if len(hits[key])>MAX_ROW_CHOICES:
                    continue
                for option in family["options"]:
                    parts = option["assignments"][key]
                    hits[key].append((label,parts,False,strategies[key,option["key"]],drawings(key, parts, option)))
    for key, issues in locations.items():
        failures[key] = dict(id=key, **competitor_evidence(issues))
    return hits, failures, misses


def position_catalog(payload):
    from markush.substituents.drawing.catalog import _for_drawing, drawing_key
    group = payload["formula"]
    cases = {f"P{i}":v for i,v in enumerate(expand(group,group["positions"]),1)}
    protected = set(payload["protected"])
    rows = [r for r in payload["records"] if r["id"] not in protected and not r["problems"]]
    hits, failures, misses = _collect(payload,rows,cases)
    history = _for_drawing(payload["history"],drawing_key(group))
    auto, by_id, families, pending, undoable, excluded = {}, {}, [], [], [], []
    strategies, buckets = defaultdict(dict), {}
    variants = {}
    for row in rows:
        key = row["id"]
        values = hits[key]
        if len(values)>MAX_ROW_CHOICES and key not in failures:
            failures[key] = dict(id=key,code="search_limited",reason="连接位置和拆分候选过多，请缩小范围。")
        if key in failures or not values:
            issue = failures.get(key) or misses.get(key)
            pending.append(dict(id=key,code=issue["code"] if issue else "template_mismatch",
                                reason=issue["reason"] if key in failures else "在允许的连接位置中未能还原该编号。"))
            continue
        previous = payload["history"].get(key,{})
        scoped = history.get(key,{})
        if scoped.get("excluded"):
            excluded.append(key)
        if len(values)==1 and values[0][2] and not previous.get("chosen"):
            by_id[key], auto[key] = values[0][:2]
            if values[0][4]:
                variants[key] = values[0][4]
            continue
        # Only group rows whose menu of labelled structures AND complete
        # assignments is identical. Same fragment on another landing is distinct.
        signature = tuple((label,combo_key(parts)) for label,parts,_,_,_ in values)
        if signature not in buckets:
            options = [dict(key=f"O{n}", assignments={}, suggested_ids=[], landing_id=label,x_sites=group.get("x_sites"),
                            landing_core=cases[label]["core"], scope_label=cases[label]["title"])
                       for n,(label,_) in enumerate(signature,1)]
            reason = ("有多个可还原的连接位置，请确认实际连接图。" if len({v[0] for v in values})>1
                      else "请核对该位置的片段归属或上次选择。")
            family = dict(key=f"F{len(families)+1}", ids=[], options=options, reason=reason)
            families.append(family)
            buckets[signature] = family
        family = buckets[signature]
        family["ids"].append(key)
        for option,(label,parts,_,plans,figures) in zip(family["options"],values,strict=True):
            option["assignments"][key] = parts
            if figures:
                option.setdefault("ring_variants", {})[key] = figures
            saved = (previous.get("state") or {}).get("formula",{})
            if (scoped.get("chosen")==list(combo_key(parts))
                    and saved.get("core")==cases[label]["core"]
                    and saved.get("attachment",{}).get("landing")==cases[label]["landing"]):
                option["suggested_ids"].append(key)
                undoable.append(key)
            if previous:
                continue
            if sum(v[0]==label for v in values)==1:
                strategies["position",cases[label]["title"],""][key] = option["key"]
            for kind,title,detail in plans:
                strategies[kind,cases[label]["title"]+" · "+title,detail][key]=option["key"]
    pending.extend(dict(id=r["id"],reason="、".join(r["problems"]),code="invalid_input")
                   for r in payload["records"] if r["problems"])
    plans = [dict(id=f"B{i}",kind=kind,title=title,detail=detail,options_by_id=entries)
             for i,((kind,title,detail),entries) in enumerate(strategies.items(),1) if len(entries)>1]
    return dict(**group,site_labels=site_names(group["core"]),landings=cases,auto_landing=by_id,
                position_map=scope_diagram(group),
                **({"stereo_rings": variants} if variants else {}),
                auto=auto,auto_ids=list(auto),families=families,protected_ids=sorted(protected),
                pending=pending,excluded_ids=excluded,undoable_ids=undoable,position_choices=[],
                cut_ids=[],reviewed_cut_ids=[],previous_batch_ids=[k for k in undoable if payload["history"][k].get("batch_source")],
                batch_cuts=dict(plans=plans,edges=[],inherited_ids=[],skipped={}),
                **({"pins":payload["pins"]} if payload.get("pins") else {}))


def validate_applied(trial, body, applied, rows):
    if body.scope_option:
        raise Stage1Conflict("请按实际连接位置核对范围。")
    targets = selected_cases(trial,body,applied)
    for key, group in targets.items():
        if key not in rows or rebuild(group["core"],applied[key],x_sites=atom_variable_count(group),
                                      atom_choices=group["atom_choices"], input_key=rows[key]["key"])!=rows[key]["key"]:
            raise Stage1Conflict("该编号无法按所选位置回拼，不能保存。")
    return targets

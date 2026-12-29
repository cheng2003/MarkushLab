"""Immutable whole-fragment evidence for a drawing job or an existing revision."""
from collections import Counter, defaultdict

from markush.chemistry import chain_length_sites, core_site_labels, identity, molecule
from .projection import Unresolved, outer_regions, project, regions
from markush.substituents.drawing.catalog import drawing_key
from markush.storage import encode, fingerprint


SCHEMA = 2  # Older projections marked decisions from unrelated drawings as previous.
REVIEW = "review"
BOUNDARY = "boundary_pending"
UNSPLIT = "split_pending"
VERIFIED = "verified"


def _hash(value):
    return fingerprint(encode(value))[:32]


def _choices(trial):
    options = defaultdict(list)
    for key, parts in trial["auto"].items():
        options[key].append((trial.get("auto_landing", {}).get(key), parts))
    for family in trial["families"]:
        for option in family["options"]:
            for key, parts in option["assignments"].items():
                options[key].append((option.get("landing_id"), parts))
    return options


def _constraints(formula, region):
    slots = region.slots
    lengths = chain_length_sites(molecule(formula["core"]))
    limits = {f"R{i}": [low, high] for i, (low, high, _) in lengths.items() if f"R{i}" in slots}
    atoms = {s: sorted(values) for s, values in (formula.get("atom_choices") or {}).items() if s in slots}
    result = {}
    if limits:
        result["lengths"] = limits
    if atoms:
        result["elements"] = atoms
    for field in ("positions", "attachment", "combinations"):
        if formula.get(field) is not None:
            result[field] = _hash(formula[field])
    definitions = formula.get("sub_definitions") or []
    relevant = []
    parents = set()
    for definition in definitions:
        if f'R{definition.get("site")}' in slots or definition.get("parent_id") in parents:
            relevant.append(definition)
            parents.add(definition["id"])
    if relevant:
        result["sub_definitions"] = _hash(relevant)
    return result


def _common_chain(formula, base, options):
    """Prove that only the internal cut changed on a single-ended network.

    Rejoin every local choice in its own port namespace. Equal exterior
    fragments *and* equal remaining terms give the very same marked product,
    so a single full source projection suffices. Keep the general path for
    stereo, length rules, scope constraints, or non-independent ends.
    """
    if (len(options) < 2 or any(g.kind not in ("terminal", "chain") for g in base)
            or sum(g.kind == "chain" for g in base) != 1
            or any(formula.get(k) for k in ("positions", "attachment", "sub_definitions", "partial_evidence"))
            or formula.get("combinations") is not None):
        return None
    from rdkit import Chem, rdBase
    from markush.chemistry import linked_r_layout, split_linked_r_values
    from markush.chem.links import linked_r_outer_bonds, validate_linked_r_values
    from markush.substituents.matching.linked_solver import single_anchor_fragment
    from markush.substituents.matching.linked_topology import variable_networks

    if any(c in formula["core"] for c in "@/\\"):
        return None
    core = molecule(formula["core"])
    if chain_length_sites(core):
        return None
    layout = linked_r_layout(core)
    outer = linked_r_outer_bonds(core, layout)
    network, = variable_networks(layout)
    edges = network.graph.edges
    if not edges or network.graph.closures or len(network.attachments) != 1:
        return None
    reference = None
    distinct = set()
    for _, parts in options:
        if any(c in term for term in parts for c in "@/\\"):
            return None
        try:
            with rdBase.BlockLogs():
                terms, _ = split_linked_r_values(parts)
                validate_linked_r_values(layout, terms, outer)
                fragment, remaining = single_anchor_fragment(parts, edges[0], edges)
                if len(remaining) + len(layout) != len(parts):
                    return None
                signature = Chem.MolToSmiles(fragment, isomericSmiles=True), tuple(sorted(remaining))
        except (ValueError, RuntimeError):
            return None
        if reference is not None and reference != signature:
            return None
        reference = signature
        distinct.add(tuple(sorted(parts)))
    return len(distinct)


def _one(row, formula, base, options, reason, *, review_paths=False):
    source = molecule(row.get("raw") or row["key"])
    if not source or identity(source) != row["key"]:
        raise Unresolved("source_mismatch")
    if not options:
        recovered = outer_regions(source, formula, base) if review_paths or reason in {
            "search_limited", "ambiguous_assignment", "template_mismatch", "unsplit", "no_cut"
        } else {}
        for region in base:
            if region.slots in recovered:
                info, mapping = recovered[region.slots]
                state = UNSPLIT if len(region.slots) > 1 else REVIEW
                issue = reason
                if len(region.slots) == 1 and _constraints(formula, region).get("lengths"):
                    from markush.chemistry import validate_chain_terms
                    from markush.chem.rebuild import ChainDomainError
                    try:
                        validate_chain_terms(molecule(formula["core"]), [region.slots[0] + "=" + info["structure"]])
                    except ChainDomainError:
                        issue = "chain_domain"
                yield region, info, dict(mapping, state=state, reason=issue, choices=0)
            else:
                yield region, None, dict(state=REVIEW, reason=reason, choices=0)
        return
    if len({landing for landing, _ in options}) > 1:
        raise Unresolved("multiple_landings")
    local_choices = _common_chain(formula, base, options) if "@" not in row["key"] else None
    if local_choices:
        options = options[:1]
    evidence = defaultdict(list)
    for _, parts in options:
        if row["id"] in (formula.get("partial_evidence") or {}):
            raise Unresolved("partial_evidence")
        if formula.get("combinations") is not None:
            from markush.revisions.mutations import combo_key
            if not any(combo_key(parts) == combo_key(c) for c in formula["combinations"]):
                raise Unresolved("out_of_scope")
        if formula.get("sub_definitions"):
            from .split import trace_sub_definitions
            if any(t["status"] != "verified" for t in trace_sub_definitions(formula, parts)):
                raise Unresolved("sub_definition_review")
        for region, info, mapping, issue, terms in project(row, source, formula, base, parts):
            evidence[region].append((info, mapping, issue, terms))
    # Do not count a bridge and both individual ends for one unresolved row.
    partial = {s for group, hits in evidence.items() if len(hits) != len(options) for s in group.slots}
    for region in base:
        if set(region.slots) & partial:
            yield region, None, dict(state=BOUNDARY, reason="competing_regions", choices=0)
    for region, hits in evidence.items():
        if set(region.slots) & partial:
            continue
        info, mapping, _, _ = hits[0]
        issue = next((error for _, _, error, _ in hits if error), None)
        if not issue and any(i != info or m != mapping for i, m, _, _ in hits):
            issue = "multiple_landings"
        if issue:
            yield region, None, dict(state=BOUNDARY, reason=issue, choices=0)
            continue
        distinct = (local_choices if local_choices and region.kind == "chain"
                    else len({terms for _, _, _, terms in hits}))
        state = UNSPLIT if distinct > 1 else VERIFIED
        yield region, info, dict(mapping, state=state, choices=distinct)


def fragment_index(payload, trial):
    """One source line can occur in multiple groups, once per physical region."""
    formula, rows = payload["formula"], payload["records"]
    try:
        base = regions(formula)
    except (ValueError, RuntimeError):
        # A disconnected drawing has no provable whole boundary.
        return dict(schema=SCHEMA, formula_id=drawing_key(formula), version=payload.get("version"),
                    summary=dict(inputs=len(rows), invalid=sum(bool(r["problems"]) for r in rows),
                                 molecules=0, groups=0, fragments=0, occurrences=0, states={REVIEW: len(rows)}),
                    groups=[], invalid=[dict(id=r["id"], line=r.get("line"), reason="invalid_input"
                                              if r["problems"] else "drawing_blocked") for r in rows])
    names = {f"R{i}": label for i, label in core_site_labels(formula["core"]).items()}
    key = drawing_key(formula)
    options = _choices(trial)
    pending = {r["id"]: r["code"] for r in trial["pending"]}
    review_paths = {p["id"] for p in trial["pending"] if p.get("diagnosis", {}).get("kind") == "stereo_mapping"}
    protected = set(trial["protected_ids"])
    excluded = set(trial["excluded_ids"])
    groups, catalog, counts = {}, {}, Counter()
    extracted, invalid = set(), []
    for ordinal, row in enumerate(rows):
        identifier = row["id"]
        source = dict(id=identifier, line=row.get("line", ordinal+1))
        if row["problems"]:
            invalid.append(dict(source, reason="invalid_input"))
            continue
        locked = identifier in protected
        if locked:
            source["protected"] = True
        if identifier in excluded:
            source["excluded"] = True
        if payload.get("pins") or formula.get("pins"):
            source["pinned"] = True
        prior = payload.get("history", {}).get(identifier, {})
        if prior.get("drawing") == key and prior.get("chosen"):
            source["previous_choice"] = True
        choices = options[identifier]
        if locked and (old := payload.get("fragment_locks", {}).get(identifier)):
            choices = [(None, old)]
        failure = "protected" if locked else pending.get(identifier, "missing_evidence")
        landing = choices[0][0] if choices else None
        try:
            if landing and all(l == landing for l, _ in choices):
                concrete = dict(formula, core=trial["landings"][landing]["core"])
                source["landing"] = landing
                records = list(_one(row, concrete, regions(concrete), choices, failure))
            else:
                records = list(_one(row, formula, base, choices, failure, review_paths=identifier in review_paths))
        except (ValueError, RuntimeError, IndexError, KeyError, TypeError) as error:
            reason = str(error) if isinstance(error, Unresolved) else "projection_failed"
            state = BOUNDARY if reason in ("multiple_landings", "alignment_limit") else REVIEW
            records = [(g, None, dict(state=state, reason=reason, choices=0)) for g in base]
        for region, info, occurrence in records:
            sites = region.slots
            if sites not in groups:
                constraints = _constraints(formula, region)
                groups[sites] = dict(id=_hash([key, sites, constraints]), sites=list(sites),
                                     labels=[names.get(s, s) for s in sites], kind=region.kind,
                                     constraints=constraints, fragments=[], unresolved=[])
            group = groups[sites]
            entry = dict(source, **occurrence)
            if choices and identifier not in trial["auto"] and not locked and len(choices) == 1 and info:
                entry.update(state=REVIEW, reason="confirmation_required")
            counts[entry["state"]] += 1
            if not info:
                group["unresolved"].append(entry)
                continue
            if landing:
                info["landing"] = landing
            token = _hash([group["id"], info])
            if token not in catalog:
                catalog[token] = dict(id=token, **info, sources=[])
                group["fragments"].append(catalog[token])
            catalog[token]["sources"].append(entry)
            extracted.add(ordinal)
    for group in groups.values():
        group["fragments"].sort(key=lambda f: f["id"])
        for fragment in group["fragments"]:
            fragment["count"] = len(fragment["sources"])
            fragment["states"] = dict(Counter(o["state"] for o in fragment["sources"]))
    summary = dict(inputs=len(rows), invalid=len(invalid), molecules=len(extracted), groups=len(groups),
                   fragments=len(catalog), occurrences=sum(f["count"] for f in catalog.values()), states=dict(counts))
    return dict(schema=SCHEMA, formula_id=key, version=payload.get("version"), summary=summary,
                pins=payload.get("pins") or formula.get("pins") or [],
                groups=[groups[k] for k in sorted(groups)], invalid=invalid)


def select(index, *, site=None, fragment=None, identifier=None):
    """Filter one immutable calculation. Totals always refer to the full input."""
    selected = []
    for group in index["groups"]:
        if site and site not in group["sites"]:
            continue
        fragments = []
        for item in group["fragments"]:
            if fragment and item["id"] != fragment:
                continue
            hits = [r for r in item["sources"] if not identifier or r["id"] == identifier]
            if hits:
                fragments.append(dict(item, sources=hits))
        waiting = [r for r in group["unresolved"] if not fragment and (not identifier or r["id"] == identifier)]
        if fragments or waiting:
            selected.append(dict(group, fragments=fragments, unresolved=waiting))
    return dict(index, groups=selected, invalid=[r for r in index["invalid"] if not site and not fragment
                                                and (not identifier or r["id"] == identifier)])


def saved_index(formula, records, protected=()):
    """Old revisions retain the actual assignments. Never infer a fresh cut on read."""
    keys = formula["assignments"]
    payload = dict(formula=formula, records=[r for r in records if r["id"] in keys])
    trial = dict(auto=keys, families=[], pending=[], protected_ids=list(protected), excluded_ids=[])
    return fragment_index(payload, trial)

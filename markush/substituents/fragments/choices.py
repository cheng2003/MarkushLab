"""Translate one physical cut into the verified whole-row options of a drawing.

The catalog and atom indices live on the server. Only existing whole assignments
can be selected. Another region narrows the same set, never splices terms.
"""
from collections import Counter, defaultdict

from markush.substituents.review.assignment_trace import _trace_assignment
from markush.chemistry import linked_r_layout, molecule
from markush.substituents.matching.cut_preferences import check_preference
from .index import SCHEMA, fragment_index
from markush.revisions.changes import Stage1Conflict
from markush.revisions.mutations import combo_key
from markush.storage import encode, fingerprint


def _token(value):
    return fingerprint(encode(value))[:32]


def _mapped_source(f, mapping, row):
    """Verify the stored inverse map, including each dummy's actual anchor."""
    source = molecule(row.get("raw") or row["key"])
    graph = molecule(f["structure"])
    atoms, bonds = mapping["atom_map"], mapping["bond_map"]
    ports = {p["port"]: p for p in mapping["ports"]}
    if (not graph or not source or graph.GetNumAtoms() != len(atoms) or graph.GetNumBonds() != len(bonds)
            or len(set(bonds)) != len(bonds) or len(ports) != len(mapping["ports"])):
        return False
    real = [i for i in atoms if i is not None]
    if len(set(real)) != len(real) or len(real) + len(ports) != len(atoms):
        return False
    translated = list(atoms)
    for atom in graph.GetAtoms():
        i = atom.GetIdx()
        if not atom.GetAtomicNum():
            port = ports[atom.GetAtomMapNum()]
            if (atoms[i] is not None or atom.GetDegree() != 1 or port["anchor"] in real or
                    bonds[atom.GetBonds()[0].GetIdx()] != port["bond"]):
                return False
            translated[i] = port["anchor"]
        else:
            other = source.GetAtomWithIdx(atoms[i])
            if (other.GetAtomicNum() != atom.GetAtomicNum() or other.GetIsotope() != atom.GetIsotope()
                    or other.GetFormalCharge() != atom.GetFormalCharge()):
                return False
    for bond in graph.GetBonds():
        actual = source.GetBondBetweenAtoms(translated[bond.GetBeginAtomIdx()], translated[bond.GetEndAtomIdx()])
        if (not actual or actual.GetIdx() != bonds[bond.GetIdx()]
                or (not actual.GetIsAromatic() and actual.GetBondType() != bond.GetBondType())):
            return False
    return True


def _partition(f, mapping, sites, terms):
    """Invert the canonical region's atom/bond maps for exactly one input."""
    atoms = {a: i for i, a in enumerate(mapping["atom_map"]) if a is not None}
    bonds = {b: i for i, b in enumerate(mapping["bond_map"])}
    anchors = {p["anchor"] for p in mapping["ports"]}
    graph = molecule(f["structure"])
    chosen = [t for t in terms if set(sites).intersection(t["slots"])]
    if (len(chosen) != len(sites) or any(len(t["slots"]) != 1 for t in chosen)
            or {t["slots"][0] for t in chosen} != set(sites)):
        return None
    owners, segments = {}, []
    for t in sorted(chosen, key=lambda term: sites.index(term["slots"][0])):
        if t["alignment"] != "unique":
            return None
        indices = t["atom_indices"]
        if (any(i in owners or i not in atoms for i in indices)
                or not set(t["bond_indices"]) <= bonds.keys()
                or not set(t["attachment_atoms"]) <= atoms.keys() | anchors):
            return None
        slot = t["slots"][0]
        owners.update(dict.fromkeys(indices, slot))
        segments.append(dict(site=slot, value=t["value"], kind=t["kind"],
                             atoms=sorted(atoms[i] for i in indices),
                             bonds=sorted(bonds[i] for i in t["bond_indices"])))
    if owners.keys() != atoms.keys():
        return None
    # Require every boundary and every inner bond, including zero-length
    # terms which can share the same physical bond.
    local = {atoms[i]: slot for i, slot in owners.items()}
    cuts = []
    by_bond = defaultdict(set)
    for segment in segments:
        for i in segment["bonds"]:
            by_bond[i].add(segment["site"])
    for b in graph.GetBonds():
        i = b.GetIdx()
        ends = [b.GetBeginAtomIdx(), b.GetEndAtomIdx()]
        occupied = {local[a] for a in ends if a in local}
        if not occupied <= by_bond[i]:
            return None
        if len(by_bond[i]) > 1:
            cuts.append(dict(bond=i, atoms=ends, order=str(b.GetBondType())))
    # Segment values preserve explicit ports, stereo, direct bonds and H
    # where a list of cut bond indices alone would lose chemical information.
    partition = [(p["site"], p["kind"], p["atoms"], p["bonds"]) for p in segments]
    key = _token([f["id"], partition, combo_key([t["term"] for t in chosen])])
    return dict(id=key, bonds=cuts, segments=segments)


def _status(row, trial):
    key = row["id"]
    if row.get("protected") or key in trial["protected_ids"]:
        return "protected"
    if row.get("excluded") or key in trial["excluded_ids"]:
        return "excluded"
    if row.get("previous_choice") or key in trial.get("undoable_ids", []):
        return "previous"
    if key in trial["auto"] or row["state"] == "verified":
        return "adopted"
    if row["state"] != "split_pending" or not row["choices"] or row.get("reason"):
        return "review"
    return "available"


def _evaluate(row, formula, trial, parts, landing):
    if landing:
        formula = dict(formula, core=trial["landings"][landing]["core"])
    single = dict(formula, name="核对", assignments={row["id"]: parts})
    trace = _trace_assignment(row, single)
    if trace["status"] != "rebuilt" or trace["missing_sites"]:
        return None
    return trace["terms"]


def _common_ring(trial, row, sites, parts, family):
    """A choice in another region must neither open this ring nor pick an orientation."""
    key = row["id"]
    if parts:
        variants = [(parts, trial.get("stereo_rings", {}).get(key, {}))]
    elif family and (row["state"] == "verified" or row.get("reason") == "confirmation_required"):
        variants = []
        for option in family["options"]:
            if row.get("landing") != option.get("landing_id"):
                return None
            variants.append((option["assignments"].get(key, ()), option.get("ring_variants", {}).get(key, {})))
    else:
        return None
    common = None
    for terms, by_term in variants:
        rings = [by_term.get(t, trial.get("rings", {}).get(t)) for t in terms]
        matches = [ring for ring in rings if ring and set(ring["slots"]) == set(sites)]
        if len(matches) != 1 or (common is not None and common != matches[0]):
            return None
        common = matches[0]
    return common


def _locked_figures(formula, record, parts):
    """A locked row never participated in the trial's shared stereoisomer dictionary."""
    from markush.substituents.review.joint_values import trial_rings

    key = record["id"]
    try:
        rings, variants, failed = trial_rings(formula, {key: parts}, [], [record])
    except (KeyError, IndexError, ValueError, RuntimeError):
        return None
    return None if key in failed else {**rings, **variants.get(key, {})}


def _gallery(index, payload, trial, records, families):
    """Display-only source evidence. Never add a saved or automatic cut to the allowed options."""
    gallery, issues, locked_figures = [], [], {}
    try:
        layout = linked_r_layout(molecule(payload["formula"]["core"]))
    except (ValueError, RuntimeError):
        layout = {}
    for group in index["groups"]:
        for row in group["unresolved"]:
            issues.append(dict(id=row["id"], sites=group["labels"], reason=row["reason"]))
        sites = group["sites"]
        for f in group["fragments"]:
            item = {k: f[k] for k in ("id", "kind", "structure", "ends", "condition", "order") if k in f}
            item.update(labels=group["labels"], sites=sites, topology=group["kind"], rows=[])
            saved = {}
            for row in f["sources"]:
                key = row["id"]
                state = _status(row, trial)
                source = {k: row[k] for k in ("id", "line", "atom_map", "bond_map", "ports",
                                               "orientation", "equivalent_maps", "reason") if k in row}
                item["rows"].append(source)
                source["state"] = state
                if len(sites) < 2 or f["kind"] != "structure":
                    continue
                # Joint closures have no interior cut. Use the already verified
                # full ring, including its scaffold atom(s) and actual stereo.
                parts = trial["auto"].get(key) or payload.get("fragment_locks", {}).get(key)
                if group["kind"] == "joint":
                    if row.get("protected") and key in payload.get("fragment_locks", {}):
                        parts = payload["fragment_locks"][key]
                        if key not in locked_figures and key in records:
                            locked_figures[key] = _locked_figures(payload["formula"], records[key], parts)
                        if locked_figures.get(key) is None:
                            source["ring_pending"] = True
                            continue
                        ring = _common_ring({"rings": locked_figures[key]}, row, sites, parts, None)
                    else:
                        ring = _common_ring(trial, row, sites, parts, families.get(key))
                    if ring:
                        source["ring"] = ring
                        if len(item["rows"]) == 1:
                            item["ring"] = ring
                    elif row.get("equivalent_maps"):
                        source["ring_pending"] = True
                    continue
                if not parts or key not in records:
                    continue
                try:
                    terms = _evaluate(records[key], payload["formula"], trial, parts, row.get("landing"))
                    cut = terms and _partition(f, row, sites, terms)
                    if cut and _mapped_source(f, row, records[key]):
                        saved[cut["id"]] = cut
                        source["saved"] = cut["id"]
                except (ValueError, RuntimeError, IndexError, KeyError, TypeError):
                    # Leave the boundary visible without inferring a cut.
                    source["reason"] = "mapping"
            if saved:
                item["saved"] = saved
            gallery.append(item)
    return dict(gallery=gallery, issues=issues, layout=layout)


def build_book(payload, trial):
    """Build a local, read-only menu on demand. Never alter auto/choices."""
    index = trial.get("_fragment_index")
    if not index or index.get("schema") != SCHEMA:
        index = fragment_index(payload, trial)
    formula = payload["formula"]
    rows = {r["id"]: r for r in payload["records"] if not r["problems"]}
    families = {i: fam for fam in trial["families"] for i in fam["ids"]}
    previous_batches = set(trial.get("previous_batch_ids", ()))
    items, unresolved = [], []
    # All cross-site choices for a given source use the same exact evidence.
    traces = {}
    frequency = Counter()

    def collect(f, group):
        cuts, sources = {}, []
        for row in f["sources"]:
            key = row["id"]
            source = dict(id=key, line=row["line"], state=_status(row, trial))
            sources.append(source)
            if source["state"] not in ("available", "previous"):
                continue
            family = families.get(key)
            if not family or key not in rows:
                source["state"] = "review"
                continue
            try:
                mapped = _mapped_source(f, row, rows[key])
            except (ValueError, RuntimeError, KeyError, TypeError, IndexError, OverflowError):
                mapped = False
            if not mapped:
                source["state"] = "mapping"
                continue
            candidates = []
            # An equivalent branch may have several physical cuts. Count it
            # towards search completeness, never offer it as a unique cut.
            deferred, other_terms = set(), set()
            problem = None
            for opt in family["options"]:
                if key not in opt["assignments"]:
                    problem = "review"
                    break
                pair = key, opt["key"]
                parts = opt["assignments"][key]
                try:
                    if row.get("landing") != opt.get("landing_id"):
                        problem = "mapping"
                        break
                    if pair not in traces:
                        traces[pair] = _evaluate(rows[key], formula, trial, parts, row.get("landing"))
                    terms = traces[pair]
                    if not terms:
                        problem = "rebuild"
                        break
                    here = [t for t in terms if set(group["sites"]).intersection(t["slots"])]
                    other_terms.add(tuple(sorted(t["term"] for t in terms if t not in here)))
                    if (any(t["alignment"] == "equivalent" for t in here)
                            and all(t["alignment"] in ("unique", "equivalent") for t in here)):
                        deferred.add(tuple(sorted(t["term"] for t in here)))
                        continue
                    candidate = _partition(f, row, group["sites"], terms)
                    if candidate is None:
                        problem = "mapping"
                        break
                    candidates.append((candidate, opt, parts))
                except (ValueError, RuntimeError, IndexError, KeyError, TypeError):
                    problem = "rebuild"
                    break
            if deferred:
                source["deferred"] = len(deferred)
                # A different region could otherwise force a non-unique
                # assignment by narrowing the row via a second choice.
                if not candidates or len(other_terms) != 1:
                    problem = problem or "mapping"
            if problem or len({c["id"] for c, _, _ in candidates}) + len(deferred) != row["choices"]:
                source["state"] = problem or "review"
                continue
            if source["state"] == "previous":
                prior = {c["id"] for c, opt, _ in candidates if key in opt.get("suggested_ids", ())}
                if len(prior) == 1:
                    source["previous_cut"] = next(iter(prior))
                    history = payload.get("history", {}).get(key, {})
                    # Only offer a deliberate replacement of a proven batch.
                    # A multi-region tie must not discard an existing full choice.
                    if (key in previous_batches and row.get("previous_choice") and history.get("batch_source")
                            and not any(history.get(k) for k in ("manual_confirmation", "review_only", "origin_unverified"))
                            and not deferred and len({c["id"] for c, _, _ in candidates}) == len(candidates) > 1):
                        source["reselectable"] = True
            for candidate, opt, parts in candidates:
                cut = cuts.setdefault(candidate["id"], dict(candidate, options_by_id={}, prior=0, sample=parts))
                if source["state"] == "available" or source.get("reselectable"):
                    cut["options_by_id"].setdefault(key, []).append(opt["key"])
                if source["state"] == "previous" and key in opt.get("suggested_ids", ()):
                    cut["prior"] += 1
        return dict(id=f["id"], sites=group["sites"], labels=group["labels"], structure=f["structure"],
                    rows=sources, cuts=list(cuts.values()))

    blocked = {r["id"]: "review" for g in index["groups"] for r in g["unresolved"]}
    for group in index["groups"]:
        if len(group["sites"]) < 2:
            continue
        for f in group["fragments"]:
            if f["kind"] == "structure" and any(row["state"] != "verified" for row in f["sources"]):
                items.append(collect(f, group))
        for row in group["unresolved"]:
            unresolved.append(dict(id=row["id"], sites=group["sites"], reason=row["reason"]))
    # A cut can settle every variable in an option. Failure to establish
    # another region on the same input must not be bypassed via this one.
    for item in items:
        for row in item["rows"]:
            if row["state"] in ("review", "rebuild", "mapping"):
                blocked[row["id"]] = row["state"]
    for item in items:
        for row in item["rows"]:
            if row["id"] in blocked:
                row.pop("reselectable", None)
            if row["state"] == "available" and row["id"] in blocked:
                row["state"] = blocked[row["id"]]
        for cut in item["cuts"]:
            table = cut["options_by_id"]
            for key in blocked.keys() & table.keys():
                del table[key]
            for seg in cut["segments"]:
                frequency[seg["site"], seg["value"]] += len(table)
    for item in items:
        graph = molecule(item["structure"])
        for cut in item["cuts"]:
            cut["opens_ring"] = any(graph.GetBondWithIdx(b["bond"]).IsInRing() for b in cut["bonds"])
            cut["reuse"] = sum(frequency[s["site"], s["value"]] for s in cut["segments"])
    items.sort(key=lambda f: (-sum(r["state"] == "available" for r in f["rows"]), f["rows"][0]["line"]))
    gallery = _gallery(index, payload, trial, rows, families)
    # A proven closed ring has no internal cut to offer. Keep any whole-row
    # block computed above, without overwriting the prior/locked display state.
    closed = {f["id"] for f in gallery["gallery"]
              if f["topology"] == "joint" and all(r.get("ring") for r in f["rows"])}
    return dict(fragments=[f for f in items if f["id"] not in closed], unresolved=unresolved, **gallery)


def menu(book, formula, instruction):
    """Preferences only rank choices already supported by a local projection."""
    fragments = []
    for item in book["fragments"]:
        cuts = []
        for original in item["cuts"]:
            cut = dict(original)
            sample = cut.pop("sample")
            preferred = None
            if instruction:
                preferred, _ = check_preference(instruction, formula["core"],
                    dict(assignments={"example": sample}, classes=[formula]), atom_choices=formula.get("atom_choices"))
            cuts.append(dict(cut, preference=preferred))
        cuts.sort(key=lambda c: (c["preference"] is not True, c["preference"] is False, -c["prior"],
                                  c["opens_ring"], -len(c["options_by_id"]), -c["reuse"], c["id"]))
        fragments.append(dict(item, cuts=cuts))
    return dict(book, fragments=fragments)


def resolve(book, picks):
    """Intersect only existing full options. A remaining tie is not an assignment."""
    options = {(item["id"], cut["id"]): cut["options_by_id"]
               for item in book["fragments"] for cut in item["cuts"]}
    previous = {row["id"] for item in book["fragments"] for row in item["rows"] if row.get("reselectable")}
    seen, possible = set(), {}
    for pick in picks:
        fragment, cut, ids = pick["fragment"], pick["cut"], pick["ids"]
        table = options.get((fragment, cut))
        if (not table or fragment in seen or not ids or len(set(ids)) != len(ids)
                or not set(ids) <= table.keys()):
            raise Stage1Conflict("片段、切口或可用编号已变化，请重新核对。")
        if not pick.get("replace_previous") and previous.intersection(ids):
            raise Stage1Conflict("未确认改选上次批选的编号，请核对本次应用范围。")
        seen.add(fragment)
        for key in ids:
            overlap = set(table[key])
            if key in possible:
                overlap &= possible[key]
            if not overlap:
                raise Stage1Conflict("所选片段切口无法同时还原同一分子，请核对关联变量。")
            possible[key] = overlap
    return ({k: next(iter(v)) for k, v in possible.items() if len(v) == 1},
            {k for k, v in possible.items() if len(v) > 1})


def validate(trial, body):
    picks = [p.model_dump() for p in body.fragment_picks]
    redo = [p.model_dump() for p in getattr(body, "fragment_redo", ())]
    book = trial.get("_fragment_book")
    if book is None:
        raise Stage1Conflict("片段依据已更新，请重新打开匹配结果。")
    selected, waiting = resolve(book, picks)
    blocked = set(body.excluded_ids) | set(body.undo_ids) | set(body.learned_ids)
    blocked.update(k for batch in body.batches for k in batch.ids)
    if hasattr(body, "individual"):
        blocked.update(key for key, _ in body.individual)
        resolve(book, picks + list(reversed(redo)))
    else:
        given = {k: choice.option for choice in body.selections for k in choice.ids}
        if any(given.get(k) != v for k, v in selected.items()) or waiting & given.keys():
            raise Stage1Conflict("按片段选择的切口与编号的实际取值不符，请重新检查。")
    if blocked.intersection(k for p in picks + redo for k in p["ids"]):
        raise Stage1Conflict("片段选择与人工例外、排除或其他选择冲突，请重新核对。")
    return {k: "按完整片段选择" for k in selected}


def provenance(body, applied):
    return [dict(p.model_dump(), ids=[k for k in p.ids if k in applied])
            for p in body.fragment_picks if any(k in applied for k in p.ids)]


def saved_gallery(index, formula, records, protected):
    """Reproject the actual saved assignment only. Never run the candidate search."""
    from markush.substituents.review.joint_values import trial_rings

    assignments = formula["assignments"]
    trial = dict(auto=assignments, protected_ids=protected, excluded_ids=[])
    if any(g["kind"] == "joint" for g in index["groups"]):
        rings, variants, _ = trial_rings(formula, assignments, [], records)
        trial.update(rings=rings, stereo_rings=variants)
    rows = {r["id"]: r for r in records if not r["problems"] and r["id"] in assignments}
    return _gallery(index, dict(formula=formula), trial, rows, families={})

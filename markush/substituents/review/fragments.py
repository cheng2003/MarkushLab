"""Bind a saved connected region to its exact reviewed terms, never to a menu of alternatives."""
from collections import Counter

from markush.infrastructure.projections import ProjectionCache

from markush.chemistry import core_site_labels, fragment_endpoint_order, linked_r_layout, molecule
from markush.substituents.notation import _linked_figure_order
from markush.substituents.fragments.choices import _mapped_source, _partition
from markush.substituents.fragments.index import SCHEMA, saved_index
from markush.substituents.fragments.projection import regions
from markush.storage import encode, fingerprint
from markush.revisions.mutations import term_key
from .status import missing_fragment, summarize


def _order(names):
    if len(names) < 2:
        return "连接" + names[0] if names else ""
    return "从左至右接" + "、".join(names)


def _segments(cut, layout, names):
    parts = []
    for part in cut["segments"]:
        slot = part["site"]
        dest = _linked_figure_order(part["value"], layout[slot], [], names)
        directions = ["母核" if s == "骨架" else s for s in dest]
        parts.append(dict(part, label=names[int(slot[1:])], direction=_order(directions)))
    return parts


def _whole_direction(fragment, labels):
    ends = fragment["ends"]
    order = fragment_endpoint_order(fragment["structure"])
    if not order or sorted(order) != list(range(1, len(ends)+1)):
        raise ValueError("完整片段连接端与原始记录不一致。")
    types = {"SINGLE": "单键", "DOUBLE": "双键", "TRIPLE": "三键", "AROMATIC": "芳香键"}
    names = []
    for n in order:
        end = ends[n-1]
        names.append(f"母核（{labels[end['slot']]} 侧，{types.get(end['order'], end['order'])}）")
    return _order(names)


def _proof(data):
    return fingerprint(encode([data["fragment_sets"], data["fragment_pending"]]))


def verify_fragments(data):
    if "fragment_proof" not in data and "fragment_sets" not in data:
        return
    if (not {"fragment_sets", "fragment_pending", "fragment_proof"} <= data.keys()
            or _proof(data) != data["fragment_proof"]):
        raise ValueError("完整片段、实际切口或来源发生变化，请重新核对。")
    participating = {key for f in data["fragment_sets"] for key in f["keys"]}
    cells = {}
    for column in data["variables"]:
        if column["key"] not in participating:
            continue
        tokens = cells[column["key"]] = Counter()
        for v in column["values"]:
            term = term_key(v["value"])
            tokens.update((line, identifier, term) for line, identifier in zip(v["lines"], v["ids"], strict=True))
    for item in data["fragment_sets"]:
        for plan in item["plans"]:
            for key, segment in zip(item["keys"], plan["segments"], strict=True):
                term = term_key(segment["value"])
                for s in plan["sources"]:
                    token = (s["line"], s["id"], term)
                    if not cells.get(key, {}).get(token):
                        raise ValueError("完整片段与变量取值的来源不一致。")
                    cells[key][token] -= 1


class SavedProjection:
    """Only structural evidence is reusable, never review decisions or access checks."""

    def __init__(self):
        self._projections = ProjectionCache()

    def read(self, scope, formula, records):
        key = fingerprint(encode([SCHEMA, scope, formula, records]))
        return self._projections.read(scope, key, lambda: saved_index(formula, records))


def bind_fragments(data, records, rules, checked, *, projection_cache=None, scope=None):
    """Only project linked variables. Joint closures stay in display_columns, once per ring."""
    items, pending = [], []
    data.update(fragment_sets=items, fragment_pending=pending)
    records_by_line = {r["line"]: r for r in records}
    reviewed = {r["line"]: r for r in data["rows"]}
    traces = {(r["line"], a["group"]): a for r in checked["validation"]["rows"] for a in r["assignments"]}
    origins = checked.get("source_origins", {})
    fixed = {d["name"] for d in data["diagrams"] if d["fixed"]}
    number = 0
    for index, formula in enumerate(rules["groups"]):
        name = formula["name"]
        if name in fixed:
            continue
        number += 1
        core = molecule(formula["core"])
        layout = linked_r_layout(core)
        if not layout:
            continue
        try:
            networks = [list(r.slots) for r in regions(formula) if len(r.slots) > 1]
        except (ValueError, RuntimeError):
            networks = [list(layout)]
        if not networks:
            continue
        labels = core_site_labels(core)
        names = {f"R{i}": label for i, label in labels.items()}
        projection = (projection_cache.read(scope, formula, records)
                      if projection_cache is not None and scope else saved_index(formula, records))
        formula_label = f"式（I-{number}）"
        for sites in networks:
            keys = [f"{index}/{s}" for s in sites]
            group = next((g for g in projection["groups"] if g["sites"] == sites and g["kind"] != "joint"), None)
            unresolved = {r["id"]: r.get("reason") for r in group["unresolved"]} if group else {}
            expected = {r["line"]: r["id"] for r in data["rows"] if name in r["groups"]}
            used = set()
            for fragment in group["fragments"] if group else ():
                plans = {}
                for row in fragment["sources"]:
                    line, key = row["line"], row["id"]
                    if line in used or expected.get(line) != key:
                        raise ValueError("完整片段的来源行重复或编号不符。")
                    trace = traces[line, name]
                    if (not reviewed[line]["rebuilt"] or trace.get("missing_sites")
                            or fragment["kind"] not in ("structure", "hydrogen")):
                        continue
                    try:
                        cut = _partition(fragment, row, sites, trace["terms"])
                        if not cut:
                            continue
                        record = records_by_line[line]
                        if fragment["kind"] == "hydrogen":
                            if not _mapped_hydrogen(fragment, row, record, sites, trace["terms"]):
                                continue
                        elif not _mapped_source(fragment, row, record):
                            continue
                        if cut["id"] not in plans:
                            plans[cut["id"]] = dict(id=cut["id"], segments=_segments(cut, layout, labels),
                                                    bonds=cut["bonds"], sources=[])
                    except (KeyError, ValueError, IndexError, RuntimeError, TypeError):
                        # A visible boundary alone is not proof of any particular partition.
                        continue
                    plan = plans[cut["id"]]
                    atoms = [sorted(row["atom_map"][a] for a in p["atoms"]) for p in cut["segments"]]
                    bonds = [row["bond_map"][b["bond"]] for b in cut["bonds"]]
                    plan["sources"].append(dict(id=key, line=line, atoms=atoms, bonds=bonds, ports=row["ports"],
                                                locked=reviewed[line]["locked"], origin=origins.get((name, key)),
                                                centers=reviewed[line].get("input_centers")))
                    confirmation = checked.get("source_confirmations", {}).get((name, key))
                    if confirmation:
                        plan["sources"][-1].update(manual_confirmation=confirmation,
                                                   confirmed_here=confirmation["revision"] == checked["source_revision"])
                    used.add(line)
                if not plans:
                    continue
                ordered = sorted(plans.values(), key=lambda p: (-len(p["sources"]), p["sources"][0]["line"]))
                items.append(dict(group=name, formula_label=formula_label, keys=keys, labels=group["labels"],
                                  id=fragment["id"], structure=fragment["structure"],
                                  direction=_whole_direction(fragment, names), plans=ordered))
            if missing := [dict(line=n, id=key, reason=unresolved.get(key) or "mapping")
                           for n, key in expected.items() if n not in used]:
                pending.append(dict(group=name, formula_label=formula_label, keys=keys,
                                    labels=[names[s] for s in sites], sources=missing))
    if pending:
        missing_lines = {s["line"] for issue in pending for s in issue["sources"]}
        # Downgrade once per affected row, even if multiple regions are missing.
        # Keep the original matrix digest for the final revision-bound digest below.
        rows = [missing_fragment(r) if r["line"] in missing_lines else r for r in data["rows"]]
        formulas = ((d["name"], d["fixed"]) for d in data["diagrams"])
        data.update(rows=rows, **summarize(rows, data["variables"], formulas))
    for ordinal, item in enumerate(items, 1):
        item["reference"] = f"完整片段 {ordinal}"
    data["fragment_proof"] = _proof(data)
    verify_fragments(data)
    data["digest"] = fingerprint(encode([checked.get("source_revision"), rules.get("batch_id"),
                                         data["digest"], data["fragment_proof"]]))


def _mapped_hydrogen(fragment, mapping, record, sites, terms):
    """A collapsed chain ends at one real H. There are no heavy-atom indices to invert."""
    if (mapping["state"] != "verified" or mapping["atom_map"] or mapping["bond_map"]
            or fragment["structure"] != "[H][*:1]"):
        return False
    port, = mapping["ports"]
    anchor = port["anchor"]
    if port["slot"] not in sites or fragment["ends"] != [dict(slot=port["slot"], order="SINGLE")]:
        return False
    source = molecule(record.get("raw") or record["key"])
    if not source or not 0 <= anchor < source.GetNumAtoms() or not source.GetAtomWithIdx(anchor).GetTotalNumHs():
        return False
    chosen = [t for t in terms if set(sites).intersection(t["slots"])]
    return (sum(t["kind"] == "hydrogen" for t in chosen) == 1
            and all(t["kind"] in ("hydrogen", "repeat_zero", "single_bond")
                    and tuple(t["attachment_atoms"]) == (anchor,) for t in chosen))


def selection(data, columns, *, definition=False):
    verify_fragments(data)
    keys = {v["key"] for v in columns}
    def selected(item):
        return definition or not keys.isdisjoint(item["keys"])
    return ([f for f in data.get("fragment_sets", ()) if selected(f)],
            [f for f in data.get("fragment_pending", ()) if selected(f)])

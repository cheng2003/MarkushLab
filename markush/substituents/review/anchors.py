"""Review the position of a migrated assignment against the current drawing.

Working backwards from an already chosen cut proves reconstruction, but cannot
expose another valid cut. Ask the same solver used by the first drawing, with
the original rows. A failed or unfinished search never counts as uniqueness.
"""
from dataclasses import dataclass, field

from markush.chemistry import core_site_labels
from markush.substituents.matching.site_mapping import pair_groups, same_mapped_cut, site_map
from markush.substituents.matching.candidates import solve_rows
from markush.revisions.mutations import combo_key, term_key


@dataclass
class AnchorReview:
    equivalent: set = field(default_factory=set)
    moved: set = field(default_factory=set)
    ambiguous: set = field(default_factory=set)
    unverified: set = field(default_factory=set)
    examples: list = field(default_factory=list)

    def warnings(self):
        if self.moved:
            yield f"{len(self.moved)} 条的变量位置或切口发生变化，请核对新图中的取代基分配。"
        if self.ambiguous:
            yield f"{len(self.ambiguous)} 条分子有多种拆分方式可还原原结构，请确认位置后再保存。"
        if self.unverified:
            yield f"{len(self.unverified)} 条尚未核清新旧位置的对应关系，请人工核对。"

    def summary(self):
        return dict(anchor_review_ids=sorted(self.moved | self.ambiguous | self.unverified),
                    anchor_moved_ids=sorted(self.moved),
                    ambiguous_ids=sorted(self.ambiguous), anchor_unverified_ids=sorted(self.unverified),
                    anchor_examples=self.examples)


def _traces(result):
    return {(row["id"], a["group"]): a["terms"]
            for row in result["validation"].get("rows", ()) if row["status"] == "rebuilt"
            for a in row["assignments"]}


def _positions(terms):
    """A bridge's unordered atom set cannot prove its endpoint orientation."""
    positions = {}
    for term in terms:
        slots = term["slots"]
        if len(slots) != 1 or slots[0] in positions:
            return {}
        positions[slots[0]] = (
            (term_key(term["term"]), tuple(term["atom_indices"]), tuple(term["bond_indices"]),
             tuple(term["attachment_atoms"])) if term["alignment"] == "unique" else None)
    return positions


def _compare_cut(before_terms, after_terms):
    # An added or removed site alone need not disturb the user. Compare the
    # surviving sites on the same input molecule, never on canvas atom numbers.
    old, new = _positions(before_terms), _positions(after_terms)
    if not old or not new:
        return "unknown"
    common = old.keys() & new.keys()
    if not (old.keys() <= new.keys() or new.keys() <= old.keys()):
        return "changed"
    if any(old[k] is None or new[k] is None for k in common):
        return "unknown"
    return "retained" if all(old[k] == new[k] for k in common) else "changed"


def review_anchors(old_groups, new_groups, prior, outcome, records):
    review = AnchorReview()
    sources = None
    old_ids, new_ids = set(prior["verified_ids"]), set(outcome["verified_ids"])
    paired = pair_groups(old_groups, new_groups)
    for name, group in new_groups.items():
        old = paired.get(name)
        if not old:
            continue
        ids = old["assignments"].keys() & group["assignments"].keys() & new_ids
        if not ids:
            continue
        # Both snapshots already rebuilt these rows against the same batch.
        # A failure on a different row must not revoke an independent proof.
        reusable = (ids & old_ids).difference(old.get("partial_evidence", {}), group.get("partial_evidence", {}))
        if all(old.get(k) == group.get(k) for k in ("core", "x1", "x_sites", "atom_choices")):
            if old["name"] != name:
                review.equivalent.update(k for k in reusable if combo_key(old["assignments"][k])
                                         == combo_key(group["assignments"][k]))
            continue
        mapping = site_map(old, group, allow_linked=True)
        if mapping:
            proved = {k for k in reusable if same_mapped_cut(
                old["assignments"][k], group["assignments"][k], mapping)}
            review.equivalent.update(proved)
            ids.difference_update(proved)
        if not ids:
            continue
        if sources is None:
            sources = {r["id"]: (i, r) for i, r in enumerate(records) if not r["problems"]}
            before, after = _traces(prior), _traces(outcome)
        rows = [row for _, row in sorted(sources[k] for k in ids if k in sources)]
        try:
            auto, pending = solve_rows(group, rows)
        except (ValueError, RuntimeError, OverflowError):
            review.unverified.update(ids)
            continue
        for key in sorted(ids):
            parts = group["assignments"][key]
            options = (auto[key],) if key in auto else pending.get(key, {}).get("options", ())
            selected = combo_key(parts)
            other = next((p for p in options if combo_key(p) != selected), None)
            if other is not None:
                review.ambiguous.add(key)
                if len(review.examples) < 3:
                    labels = {f"R{i}": label for i, label in core_site_labels(group["core"]).items()}
                    review.examples.append(dict(id=key, group=name, proposed=parts, alternative=other,
                                                labels=labels))
            elif key not in auto:
                review.unverified.add(key)
            elif key in old_ids:
                comparison = _compare_cut(before.get((key, old["name"]), ()), after.get((key, name), ()))
                if comparison == "changed":
                    review.moved.add(key)
                elif comparison == "unknown":
                    review.unverified.add(key)
    return review

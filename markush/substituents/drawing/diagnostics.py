"""Local, job-scoped drawing evidence. Never store terms, SMILES or exception text here."""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from markush.storage import encode, fingerprint


@dataclass
class DrawingResult:
    result: dict
    diagnostics: dict


def _slots(term):
    # Map numbers inside R1=... include internal ports. They are not other R sites.
    owner = re.match(r"([RX]\d+)=", term)
    if owner:
        return [owner[1]]
    return ["R" + n for n in re.findall(r":(\d+)\]", term)]


def _values(options):
    values = defaultdict(set)
    for parts in options:
        for term in parts:
            for slot in _slots(term):
                values[slot].add(term)
    return values


def _by_id(families):
    grouped = defaultdict(list)
    for family in families:
        for option in family["options"]:
            for key, parts in option["assignments"].items():
                grouped[key].append(parts)
    return grouped


def _reference(terms):
    return fingerprint(encode(sorted(terms)))[:24]


class DrawingTrace:
    """One observer per running job. Raw snapshots live only until the job returns."""

    def __init__(self, payload):
        self.payload = payload
        self.rows = {r["id"]: dict(id=r["id"], line=r["line"], stages=[], fragments=[],
                                  rebuild=Counter(), errors=[]) for r in payload["records"]}
        self.previous = {}
        self.reasons = defaultdict(dict)
        self.groups = []
        self.permutations = None

    def reason(self, stage, key, code):
        self.reasons[stage][key] = code

    def error(self, key, function, error, *, stage="candidates"):
        item = dict(stage=stage, function=function, type=type(error).__name__)
        if item not in self.rows[key]["errors"]:
            self.rows[key]["errors"].append(item)

    def observe(self, stage, auto, pending, *, families=(), skip=None):
        extra = _by_id(families)
        for key, row in self.rows.items():
            item = pending.get(key, {})
            if key not in auto and key not in pending and key not in extra:
                continue
            options = [auto[key]] if key in auto else extra.get(key, item.get("options", []))
            state = "auto" if key in auto else "choice" if options else item.get("code", "pending")
            current = tuple(sorted(tuple(sorted(parts)) for parts in options))
            old = self.previous.get(key, ())
            event = dict(stage=stage, count=len(current), state=state)
            if stage == "candidates" and item.get("alignments"):
                event["alignments"] = len(item["alignments"])
            if current != old:
                event["signature"] = _reference(current)
                before, after = _values(old), _values(current)
                event["changed_sites"] = sorted(k for k in before.keys() | after.keys()
                                                if before.get(k) != after.get(k))
                # A correlation can change while each site's set stays the same.
                event["choices_changed"] = True
            reason = self.reasons[stage].get(key) or skip
            if reason:
                event["reason"] = reason
            if item.get("unsplit") and not row["fragments"]:
                row["fragments"] = self._fragments(item["unsplit"], "unsplit")
            if stage == "return" and options:
                row["assignment_refs"] = [_reference(parts) for parts in options]
            if stage == "return" and not row["fragments"] and options:
                # Common terms are evidence only, never proof of an unsplit fragment.
                common = set(options[0]).intersection(*options[1:])
                row["fragments"] = self._fragments(sorted(common), "common_term")
                if not common:
                    row["fragments"] = self._fragments(sorted({t for parts in options for t in parts}), "alternative")
            self.previous[key] = current
            row["stages"].append(event)

    def _fragments(self, terms, source):
        refs = []
        for term in terms:
            slots = _slots(term)
            sites = sorted({s for group in self.groups if set(group).intersection(slots)
                            for s in group} or slots)
            refs.append(dict(sites=sites, ref=_reference([term]), source=source))
        return refs

    def finish(self, result):
        payload = self.payload
        groups = result.get("network", {}).get("groups", [])
        self.groups = [g.get("sites") or g["labels"] for g in groups] or self.groups
        if not self.groups:
            self.groups = [[site] for site in result.get("site_labels", {})]
        batch = result.get("batch_cuts", {})
        for reason, keys in batch.get("skipped", {}).items():
            for key in keys:
                if key in self.rows:
                    self.rows[key]["batch_skip"] = reason
        for family in result["families"]:
            for key in family["ids"]:
                self.rows[key]["family"] = family["key"]
        pending = {p["id"]: p for p in result["pending"]}
        if "landings" in result:
            for key, landing in result["auto_landing"].items():
                self.rows[key]["landings"] = [landing]
            for family in result["families"]:
                for key in family["ids"]:
                    self.rows[key]["landings"] = [o["landing_id"] for o in family["options"]]
            for key in self.rows:
                self.reason("return", key, "position_catalog")
        for key in result["protected_ids"]:
            self.reason("return", key, "protected")
            pending.setdefault(key, dict(code="protected"))
        self.observe("return", result["auto"], pending, families=result["families"])
        suggested = set(result.get("undoable_ids", []))
        for key, row in self.rows.items():
            row["history"] = key in payload["history"]
            if key in suggested:
                row["suggested_from_history"] = True
            if not row["rebuild"]:
                row["rebuild"] = {"observed": False}
            row["pin_count"] = len(payload.get("pins") or ())
        return dict(schema=1, version=payload.get("version"), revision=payload.get("expected_head"),
                    formula=fingerprint(encode(payload["formula"]))[:24], groups=self.groups,
                    permutations=self.permutations, rows=list(self.rows.values()))

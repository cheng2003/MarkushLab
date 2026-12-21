"""Evaluate finite and combinatorial coverage within the enumeration limit."""
import time
from .chem_sites import atom_variable_count
from .chem_rebuild import rebuild
from .input_chirality import listed_products


MAX_COMBINATIONS = 50_000


def coverage(records, groups, scope="finite", limit=MAX_COMBINATIONS):
    expected = {row["id"]: row["key"] for row in records if not row["problems"]}
    pending = [{"id": row["id"], "line": row["line"], "reason": ", ".join(row["problems"])}
               for row in records if row["problems"]]
    assignments = {}
    chirality = {}
    generated = {}
    issues = []
    checked = 0
    truncated = False
    deadline = time.monotonic() + 90
    for group in groups:
        name = group["name"]
        for number, fragments in group["assignments"].items():
            if number in assignments:
                issues.append({"id": number, "group": name, "reason": "同一编号在多个系列中分配。"})
                continue
            assignments[number] = None
            if number not in expected:
                issues.append({"id": number, "group": name, "reason": "编号缺失或输入仍待确认。"})
                continue
            try:
                proof = {}
                key = rebuild(group["core"], fragments, x_sites=atom_variable_count(group),
                              atom_choices=group.get("atom_choices"), input_key=expected[number], evidence=proof)
                assignments[number] = key
                if proof and key == expected[number]:
                    chirality[number] = proof
                if key != expected[number]:
                    issues.append({"id": number, "group": name, "reason": "按编号回拼不一致。", "rebuild": key})
            except ValueError as exc:
                issues.append({"id": number, "group": name, "reason": str(exc)})
        listed = listed_products(group, chirality, assignments)
        combos = group.get("combinations")
        if combos is None:
            combos = group["assignments"].values()
        seen = set()
        for fragments in combos:
            canonical_tuple = tuple(sorted(fragments))
            if canonical_tuple in seen:
                continue
            seen.add(canonical_tuple)
            if checked >= limit or time.monotonic() >= deadline:
                truncated = True
                break
            checked += 1
            try:
                key = rebuild(group["core"], fragments, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
                for concrete in listed(fragments, key):
                    generated.setdefault(concrete, {"smiles": concrete, "group": name, "fragments": fragments})
            except ValueError as exc:
                issues.append({"group": name, "fragments": fragments, "reason": str(exc)})
    known = set(expected.values())
    missing = [number for number, key in expected.items() if key not in generated]
    unassigned = [number for number in expected if number not in assignments]
    complete = scope == "finite" and bool(groups) and not (pending or issues or truncated or unassigned)
    extras = [row for key, row in generated.items() if key not in known]
    return {
        "complete": complete, "exact": complete and not (missing or extras),
        "truncated": truncated, "scope": scope, "checked": checked, "generated_count": len(generated),
        "generated_smiles": list(generated), "missing_ids": missing, "extras": extras,
        "pending": pending, "issues": issues, "unassigned_ids": unassigned,
        **({"input_chirality": chirality} if chirality else {}),
        "unspecified_stereo_ids": [row["id"] for row in records if "unspecified_stereo" in row.get("warnings", ())],
        "covered_ids": [number for number, key in expected.items() if key in generated],
        "verified_ids": [number for number, key in assignments.items() if key == expected.get(number) and key],
    }

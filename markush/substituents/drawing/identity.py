"""Stable keys for one drawing independent of the worker, database and HTTP adapters."""
import json

from markush.chemistry import atom_variable_count, normalize_markush_smiles
from markush.infrastructure.serialization import digest


def value_digest(value):
    return digest(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",",":")).encode())


def canonical_formula(group):
    result = dict(core=group["core"], x_sites=atom_variable_count(group) or None, atom_choices=group.get("atom_choices"))
    for name in ("positions","attachment"):
        if group.get(name):
            result[name] = group[name]
    return result


def drawing_key(group):
    formula = canonical_formula(group)
    formula["core"] = normalize_markush_smiles(formula["core"])
    if formula["atom_choices"]:
        formula["atom_choices"] = {k:sorted(v) for k,v in formula["atom_choices"].items()}
    return value_digest(formula)

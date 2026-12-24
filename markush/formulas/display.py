"""Compact, read-only views of already computed formula groups."""
import re

from markush.substituents.matching.cut_preferences import site_names


def group_labels(group, cache):
    core = group["core"]
    if core not in cache:
        cache[core] = site_names(core)
    labels = dict(cache[core])
    for i in range(1, (group.get("x_sites") or int(bool(group.get("x1")))) + 1):
        labels[f"X{i}"] = f"X{i}"
    return labels


def version_caption(data, cache):
    groups = data.get("groups") or []
    names = {name for group in groups for name in group_labels(group, cache).values()}
    return {"count": len(groups), "labels": sorted(names)}


_HYDROGEN = re.compile(r"^(?:\[H\]\[\*:(\d+)\]|\[\*:(\d+)\]\[H\])$")


def drawing_caption(previous, plan):
    """Show assignment values, never infer a definition or a claim from input options."""
    cache = {}
    old = (previous or {}).get("groups") or []
    applied = set(plan["summary"].get("applied_ids", []))
    groups = []
    for group in plan["rules"]["groups"]:
        labels = group_labels(group, cache)
        rows = group["assignments"]
        choices = group.get("atom_choices") or {}
        observed = {}
        hydrogen = {}
        for parts in rows.values():
            present = set()
            for part in parts:
                name, sep, value = part.partition("=")
                if sep and name in choices:
                    observed.setdefault(name, set()).add(value)
                match = _HYDROGEN.fullmatch(part)
                if match:
                    present.add("R" + (match[1] or match[2]))
            for name in present:
                hydrogen[name] = hydrogen.get(name, 0) + 1
        groups.append({
            "name": group["name"], "count": len(rows), "adopted": len(applied.intersection(rows)),
            "labels": list(labels.values()),
            "hydrogen": [labels[key] for key, count in hydrogen.items() if count == len(rows) and key in labels],
            "choices": choices, "observed": {k: sorted(v) for k, v in observed.items()},
        })
    return {"before": version_caption(previous or {}, cache), "groups": groups}

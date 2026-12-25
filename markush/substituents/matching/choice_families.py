"""Group equivalent choices for review without selecting assignments."""

from markush.chemistry import ATOM_VARIABLE, LINKED_R_VALUE, molecule
from markush.revisions.mutations import combo_key, term_key


def _shape(term):
    """A class is a presentation aid, never permission to adopt an assignment."""
    if ATOM_VARIABLE.fullmatch(term):
        return ("X", term)
    linked = LINKED_R_VALUE.fullmatch(term)
    value = linked[2] if linked else term
    mol = molecule(value)
    site = linked[1] if linked else "R"
    if (
        not linked
        or any(a.GetIsotope() or a.GetFormalCharge() or a.GetChiralTag() for a in mol.GetAtoms())
        or any(b.GetStereo() for b in mol.GetBonds())
    ):
        return (site, term_key(term))
    if not mol.GetNumHeavyAtoms():
        return (site, term_key(term))
    # Abstract terminal substituents and one-atom links. Keep the exact
    # longer inner fragments, bond types and numbered connection ports.
    ports = [a for a in mol.GetAtoms() if not a.GetAtomicNum()]
    if len(ports) == 2 and mol.GetNumHeavyAtoms() == 1:
        return (
            site,
            "link",
            tuple(sorted((p.GetAtomMapNum(), str(p.GetBonds()[0].GetBondType())) for p in ports)),
        )
    if len(ports) != 1:
        return (site, term_key(term))
    (port,) = ports
    near = port.GetNeighbors()[0]
    return (
        site,
        "tail",
        port.GetAtomMapNum(),
        str(port.GetBonds()[0].GetBondType()),
        mol.GetNumHeavyAtoms(),
        mol.GetRingInfo().NumRings(),
        near.GetIsAromatic(),
        near.IsInRing(),
        near.GetDegree(),
        str(near.GetHybridization()) if near.IsInRing() else "",
    )


def grouped_choices(pending):
    """Share a button only if every option has a unique counterpart in every member."""
    families = {}
    for identifier, item in pending.items():
        if not item["options"]:
            continue
        signatures = [tuple(sorted(_shape(t) for t in parts)) for parts in item["options"]]
        if len(set(signatures)) != len(signatures):
            signatures = [combo_key(parts) for parts in item["options"]]
        ordered = sorted(zip(signatures, item["options"], strict=True), key=lambda pair: pair[0])
        signature = tuple(k for k, _ in ordered)
        # At most one variable may differ within each proposed cut. Recompute
        # the intersection against every member, not only the first example.
        if existing := families.get(signature):
            for option, (_, parts) in zip(existing["options"], ordered, strict=True):
                common = option["common"] & set(combo_key(parts))
                if len(common) < len(parts) - 1:
                    signature = ("exact", tuple(combo_key(p) for _, p in ordered))
                    break
        family = families.setdefault(
            signature,
            {
                "key": f"F{len(families) + 1}",
                "reason": item["reason"],
                "ids": [],
                "options": [
                    dict(key=f"O{i}", assignments={}, suggested_ids=[]) for i in range(1, len(ordered) + 1)
                ],
            },
        )
        family["ids"].append(identifier)
        if item.get("alignments"):
            family.setdefault("alignments", {})[identifier] = item["alignments"]
        for option, (_, parts) in zip(family["options"], ordered, strict=True):
            option["assignments"][identifier] = parts
            keys = set(combo_key(parts))
            option["common"] = option.get("common", keys) & keys
    for family in families.values():
        for option in family["options"]:
            del option["common"]
    return list(families.values())

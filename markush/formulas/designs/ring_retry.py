"""One bounded attempt to recover a shared large ring hidden in a bridging substituent."""
from time import monotonic

from markush.chemistry import molecule


def complete(option, identifiers):
    """Reconstruction alone, duplicate IDs and partial inverse menus cannot qualify."""
    return (not option["ambiguous"] and not option["unresolved"]
            and all(len(option[field]) == len(identifiers) and set(option[field]) == identifiers
                    for field in ("matched", "verified")))


def missing_ring(best, targets, identifiers):
    # Use the same minimum chain lengths and ring threshold as the full design comparison.
    from markush.formulas.design import ring_size

    return (best is not None and "group" in best and len(targets) == len(identifiers)
            and complete(best, identifiers) and (best.get("fragments") or {}).get("multi_end", 0) > 0
            and ring_size(molecule(best["group"]["core"])) < 8
            and all(ring_size(mol) >= 8 for mol in targets))


def recover(rows, best, geometry):
    """Retry topology discovery only. Never reuse a half-verified assignment."""
    from markush.formulas.design import ring_size
    from markush.formulas.topology_candidates import discover_topologies
    from markush.formulas.total_formula import checked_total_candidate
    from markush.revisions.validation import consistent_reference

    # One search window and at most one full forward / inverse comparison.
    # The full checks are indivisible, just as for an ordinary series alternative.
    for _, group, alignment in discover_topologies(
            rows, deadline=monotonic() + 18, include_conserved=True):
        if not consistent_reference(alignment) or ring_size(molecule(group["core"])) < 8:
            continue
        result = checked_total_candidate(rows, group, alignment)
        if not result:
            return None
        candidate = result["group"]
        shape = geometry(candidate)
        if (shape["fixed"] > best["fixed"] and shape["rings"] >= best["rings"]
                and ring_size(molecule(candidate["core"])) >= 8):
            return result
        break
    return None


def improves(best, summary, identifiers, forward, inverse):
    from markush.chem.keys import combo_key

    before = best["fragments"]
    after = summary.get("fragments")
    return (bool(after) and complete(summary, identifiers)
            and set(inverse or ()) == set(forward) == identifiers
            and all(combo_key(inverse[k]) == combo_key(forward[k]) for k in identifiers)
            and after["largest"] < before["largest"]
            and all(after[k] <= before[k] for k in ("total_atoms", "max_per_site", "multi_end")))

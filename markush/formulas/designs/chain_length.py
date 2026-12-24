"""Suggest one internal methylene length change only when every original R value is preserved."""
from time import monotonic

from markush.chemistry import (atom_variable_count, chain_length_sites, core_site_labels,
                        linked_r_layout, molecule, rebuild)
from markush.formulas.selection import selection_candidate
from markush.substituents.matching.candidates import MAX_GAP_ROWS, solve_rows
from markush.revisions.mutations import combo_key
from .proposals import chain_segments


def suggest_length(trial, records):
    if (not trial.get("auto") or not trial.get("pending") or len(records) > MAX_GAP_ROWS
            or atom_variable_count(trial) or trial.get("atom_choices")
            or any(trial.get(k) for k in ("expected_head", "protected_ids", "excluded_ids", "undoable_ids", "families", "pins"))
            or any(p.get("code") != "template_mismatch" for p in trial["pending"])
            or any(r["problems"] or r.get("warnings") or not r["key"] for r in records)):
        return None
    original = trial["auto"]
    missing = [p["id"] for p in trial["pending"]]
    if (len(records) != len(original)+len(missing) or
            {r["id"] for r in records} != original.keys() | set(missing)):
        return None
    mol = molecule(trial["core"])
    if (not mol or linked_r_layout(mol) or chain_length_sites(mol)
            or any(a.GetIsotope() or a.GetAtomMapNum() and a.GetAtomicNum() for a in mol.GetAtoms())):
        return None
    labels = core_site_labels(mol)
    deadline = monotonic()+3
    found = {}
    chains = list(chain_segments(mol))
    if len(chains) > 5:
        return None
    for segment in chains:
        if monotonic() > deadline:
            return None
        keep = set(range(mol.GetNumAtoms()))-segment
        try:
            probe = selection_candidate(mol, keep, "C0-C20")["core"]
            slots = chain_length_sites(molecule(probe))
            if len(slots) != 1:
                continue
            slot, = slots
            if slots[slot][2] != 2 or slot in labels:
                continue
            assignments, pending = solve_rows(dict(core=probe), records)
            if pending or len(assignments) != len(records):
                continue
            lengths = {}
            for key, terms in assignments.items():
                prefix = f"R{slot}="
                part, = [t[len(prefix):] for t in terms if t.startswith(prefix)]
                lengths[key] = molecule(part).GetNumHeavyAtoms()
                if key in original and (lengths[key] != len(segment) or
                        combo_key(t for t in terms if not t.startswith(prefix)) != combo_key(original[key])):
                    break
            else:
                low, high = min(lengths.values()), max(lengths.values())
                if low == high:
                    continue
                label = f"C{low}-C{high}"
                proposed = selection_candidate(mol, keep, label)["core"]
                if core_site_labels(proposed) != {**labels, slot:label}:
                    continue
                verified, pending = solve_rows(dict(core=proposed), records)
                if pending or any(combo_key(verified[r["id"]]) != combo_key(assignments[r["id"]])
                                  or rebuild(proposed, verified[r["id"]], input_key=r["key"]) != r["key"] for r in records):
                    continue
                found[proposed] = dict(core=proposed, kind="length", label=label, after=len(records),
                                       recovered_ids=missing, lengths=lengths,
                                       reason=f"同一连接段的亚甲基数在 {low} 到 {high} 之间变化。"
                                              "已复核原取值与两端连接，建议比较可变链长。")
        except (ValueError, KeyError, RuntimeError):
            continue
    if len(found) == 1 and monotonic() <= deadline:
        return next(iter(found.values()))
    return None

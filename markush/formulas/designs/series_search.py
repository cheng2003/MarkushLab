"""Challenge a narrow series or a tiny whole-batch drawing without trusting a sample."""

from rdkit import Chem, rdBase

from markush.chemistry import molecule

from .proposals import evaluate
from .series_frames import check, frames, spread
from .series_layouts import drawings, environment


def _fixed(item):
    # Existing group summaries store geometry only in the comparison key.
    return item["fixed"] if "fixed" in item else -item["rank"][-3]


def needs_comparison(count, options):
    # Leave very small panels to the existing direct and representative trials.
    if count < 16:
        return False
    complete = [p for p in options if len(p["matched"]) == count]
    if not complete:
        return True
    top = min(complete, key=lambda p: p["rank"])
    return top.get("outside_mean", 0) >= _fixed(top)


def _hypotheses(mols, signature, deadline):
    panel = [environment(m) for m in mols]
    pool = {}
    for core in frames(mols, deadline):
        for hits, unique, fixed, ports, group in drawings(core, panel, deadline):
            key = signature(group)
            entry = (hits, unique, fixed, -ports, group)
            if key not in pool or entry[:4] > pool[key][:4]:
                pool[key] = entry
    return pool


def _pilots(pool, sample, floor, deadline):
    # Independently test broad cuts and more substantial cores. Multiplicity
    # of a substructure is not a count of inverse solutions.
    orders = (
        lambda t: (t[0], t[2], t[1], t[3]),
        lambda t: (t[0] * t[2], t[1], t[2]),
        lambda t: (t[1], t[2], t[0], t[3]),
    )
    eligible = [k for k, t in pool.items() if t[2] > floor]
    tested = set()
    for wave in zip(
        *(sorted(eligible, key=lambda k: fn(pool[k]), reverse=True)[:5] for fn in orders), strict=True
    ):
        for key in wave:
            if key in tested:
                continue
            check(deadline)
            tested.add(key)
            hits, _, fixed, _, group = pool[key]
            try:
                preview, _, _ = evaluate(group, sample)
            except (RuntimeError, ValueError, OverflowError):
                continue
            auto = len(preview["matched"])
            if auto >= len(sample) * 0.25:
                yield (auto, hits, fixed, -preview["fragments"]["largest"], key)


def _complete_sites(group, mols, signature, seen, deadline):
    """Revisit rare missing ports on a widespread asymmetric drawing.

    The full panel may suggest a new R position. Never downgrade the number
    of fixed atoms or exchange unique placements for more possible hits.
    """
    core = Chem.RWMol(molecule(group["core"]))
    for atom in reversed(list(core.GetAtoms())):
        if not atom.GetAtomicNum():
            core.RemoveAtom(atom.GetIdx())
        else:
            atom.SetAtomMapNum(0)
            atom.SetNumExplicitHs(0)
            atom.SetNoImplicit(False)
    Chem.SanitizeMol(core)
    fixed = core.GetNumHeavyAtoms() - group.get("x_sites", 0)
    panel = []
    for mol in mols:
        check(deadline)
        panel.append(environment(mol))
    best, choice = (0, 0), group
    for hits, unique, size, count, proposal in drawings(core.GetMol(), panel, deadline):
        if size < fixed or hits != unique or signature(proposal) in seen:
            continue
        if (hits, -count) > best:
            best, choice = (hits, -count), proposal
    return choice


def challengers(rows, mols, known, signature, deadline, *, seen=(), trace=None):
    """Return at most one coverage and one size challenger for full inverse checks."""
    complete = [p for p in known if len(p["matched"]) == len(rows)]
    floor = _fixed(min(complete, key=lambda p: p["rank"])) if complete else 0
    trace = {} if trace is None else trace
    distinct = {}
    for row, mol in zip(rows, mols, strict=True):
        if mol.GetNumAtoms() > 256 or len(distinct) >= 4096:
            trace["limited"] = True
            return []
        distinct.setdefault(row["key"], (row, mol))
    if len(distinct) < 12:
        return []
    keys = sorted(distinct)
    panel = [distinct[k][1] for k in spread(keys, 48)]
    sample = [distinct[k][0] for k in spread(keys, 12)]
    trials = []
    with rdBase.BlockLogs():
        try:
            pool = _hypotheses(panel, signature, deadline)
            for key in seen:
                pool.pop(key, None)
            trials.extend(_pilots(pool, sample, floor, deadline))
        except TimeoutError:
            trace["limited"] = True
        if not trials:
            return []
        first = max(trials)
        second = max(trials, key=lambda t: (t[0] * t[2], t[1], t[3], t[4]))
        broad = pool[first[-1]]
        choice = broad[-1]
        if broad[0] == broad[1] and broad[0] >= 0.85 * len(panel) and len(panel) < len(keys):
            try:
                choice = _complete_sites(choice, [distinct[k][1] for k in keys], signature, seen, deadline)
            except (TimeoutError, RuntimeError, ValueError):
                trace["limited"] = True
    # The generation clock stops before the full inverse checks. Completing one
    # expensive verification must not silently discard the other selected cut.
    result = [choice]
    if second[2] > first[2]:
        result.append(pool[second[-1]][-1])
    return result

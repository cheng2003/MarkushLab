"""Show exact, conflicting scaffold correspondences without assigning one to a row."""

from collections import defaultdict
from itertools import product
from time import monotonic

from rdkit import Chem

from markush.chem import input_chirality as centers
from markush.chem.rebuild import ASSIGNMENT_TERM
from markush.chem.term_semantics import CandidateSearchLimit
from markush.chemistry import atom_variable_count, identity, molecule, rebuild, rebuild_molecule, serialize_draft_mol
from markush.substituents.matching.candidates import is_stereo_extension


def checked_sources(payload):
    """A damaged source row cannot borrow another row's canonical identity."""
    protected = set(payload["protected"])
    rows = []
    for row in payload["records"]:
        key = row.get("key") or ""
        if not row["problems"] and row["id"] not in protected and key.count("@") >= 2:
            try:
                source = molecule(row.get("raw") or key)
                if source is None or identity(source) != key:
                    raise ValueError
            except (TypeError, ValueError, RuntimeError):
                row = dict(row, problems=["原始结构与编号记录不一致，请核对输入。"])
        rows.append(row)
    return rows


def confirmed_paths(records, trial):
    """Label only final candidates, never rejected placements or prior decisions."""
    candidates = defaultdict(list)
    for key, parts in trial["auto"].items():
        candidates[key].append(parts)
    for family in trial["families"]:
        for option in family["options"]:
            for key, parts in option["assignments"].items():
                candidates[key].append(parts)

    def proven(target, parts):
        proof = {}
        try:
            actual = rebuild(trial["core"], parts, x_sites=atom_variable_count(trial),
                             atom_choices=trial.get("atom_choices"), input_key=target, evidence=proof)
        except (ValueError, RuntimeError):
            return False
        return actual == target and "equivalent_path" in proof

    return [r["id"] for r in records if r["id"] in candidates and r["key"].count("@") >= 2
            and all(proven(r["key"], parts) for parts in candidates[r["id"]])]


def _orders(source, stripped):
    orders = source.GetSubstructMatches(
        stripped, useChirality=True, uniquify=False, maxMatches=centers._LIMIT + 1
    )
    if len(orders) > centers._LIMIT:
        raise CandidateSearchLimit("手性对应数量超过核验上限")
    return orders


def _linked_atoms(stripped):
    by_site = defaultdict(list)
    for atom in stripped.GetAtoms():
        if atom.HasProp(ASSIGNMENT_TERM):
            name, sep, _ = atom.GetProp(ASSIGNMENT_TERM).partition("=")
            if sep and name.startswith("R") and name[1:].isdigit():
                by_site[name].append(atom.GetIdx())
    return by_site


def _projections(assembly, core, source, key, deadline):
    # Use the original input order for all highlighted atoms, not the canonical key.
    tagged = Chem.Mol(assembly)
    for atom in tagged.GetAtoms():
        atom.SetIntProp("_row_atom", atom.GetIdx())
    stripped = Chem.RemoveHs(tagged)
    if (stripped.GetNumAtoms(), stripped.GetNumBonds()) != (source.GetNumAtoms(), source.GetNumBonds()):
        return None
    sites = _linked_atoms(stripped)
    if not sites:
        return None
    allowed = {a.GetIdx() for a in core.GetAtoms() if a.GetAtomicNum() and not a.GetChiralTag()}
    positions = defaultdict(lambda: defaultdict(set))
    for order in _orders(source, stripped):
        if monotonic() >= deadline:
            raise TimeoutError
        additions = centers._transfer(assembly, stripped, source, order, allowed)
        if not additions:
            return None
        if additions not in positions:
            if len(positions) >= 8:
                raise CandidateSearchLimit("手性方案过多")
            if identity(centers.apply_centers(assembly, additions)) != key:
                return None
        for name, atoms in sites.items():
            positions[additions][name].add(tuple(sorted(order[i] for i in atoms)))
    if len(positions) < 2:
        return None
    # Claim a site only when each distinct transfer identifies exactly one
    # different region. Symmetries within a region must not create extra options.
    for name in sorted(sites):
        values = [projection[name] for projection in positions.values()]
        if any(len(v) != 1 for v in values):
            continue
        arcs = {next(iter(v)) for v in values}
        if len(arcs) == len(positions):
            indices = {tuple(i for i, _ in addition) for addition in positions}
            if len(indices) == 1:
                return name, sorted(arcs), next(iter(indices))
    return None


def _explicit_drawings(core, indices, parts, source, key, name, deadline):
    """Trial drawings only. Re-serialization can renumber ports and reverse neighbour order."""
    if len(indices) > 3:
        return {}
    candidates = defaultdict(set)
    for tags in product(
        (Chem.ChiralType.CHI_TETRAHEDRAL_CW, Chem.ChiralType.CHI_TETRAHEDRAL_CCW), repeat=len(indices)
    ):
        if monotonic() >= deadline:
            raise TimeoutError
        draft = Chem.Mol(core)
        for index, tag in zip(indices, tags, strict=True):
            draft.GetAtomWithIdx(index).SetChiralTag(tag)
        try:
            text = serialize_draft_mol(draft, verify_connections=True)
            if not is_stereo_extension(core, molecule(text)):
                continue
            # Check without input_key: the drawing and these terms must stand alone.
            built = rebuild_molecule(text, parts, trace=True)
            if identity(built) != key:
                continue
            plain = Chem.RemoveHs(built)
            tracked = _linked_atoms(plain).get(name)
            if not tracked:
                continue
            maps = {tuple(sorted(order[i] for i in tracked)) for order in _orders(source, plain)}
            if len(maps) == 1:
                candidates[next(iter(maps))].add(text)
        except CandidateSearchLimit:
            raise
        except (ValueError, RuntimeError):
            # Omit a trial if this spelling cannot carry the original labelled ports.
            continue
    return {arc: next(iter(drawings)) for arc, drawings in candidates.items() if len(drawings) == 1}


def stereo_paths(text, parts, source, key, deadline):
    core = molecule(text)
    assembly = rebuild_molecule(text, parts, trace=True)
    if identity(assembly) == key:
        return None
    evidence = _projections(assembly, core, source, key, deadline)
    if not evidence:
        return None
    name, arcs, indices = evidence
    drawings = _explicit_drawings(core, indices, parts, source, key, name, deadline)
    labels = [
        a.GetIdx() for a in core.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == int(name[1:])
    ]
    return dict(
        kind="stereo_mapping",
        sites=[name],
        core_atoms=sorted([*indices, *labels]),
        alternatives=[
            dict(atoms=list(arc), **({"suggested_core": drawings[arc]} if arc in drawings else {}))
            for arc in arcs
        ],
    )

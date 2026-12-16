"""Batch and edited drawings share the same finite, round-trip checked row candidates."""
from collections import defaultdict
from itertools import islice, permutations, product
from math import prod

from rdkit import Chem

from .chemistry import (ATOM_VARIABLE, ELEMENT_VALUES, LINKED_R_VALUE, atom_variable_count, atom_variable_positions,
                        decompose, draft_attachment_atoms, molecule, rebuild, serialize_draft_mol, set_x1_element)
from .term_semantics import remove_vacant, vacant_endpoint
from .stage1_mutations import combo_key, term_key

MAX_ROW_CHOICES = 64
MAX_X_COMBINATIONS = 16


def concrete_core(group, values):
    core = molecule(group["core"])
    count = atom_variable_count(group)
    if count:
        positions = atom_variable_positions(core, count, atom_choices=group.get("atom_choices"))
        choices = dict(term.split("=", 1) for term in values)
        for i, atom in positions.items():
            symbol = choices.get(f"X{i}")
            if symbol not in ELEMENT_VALUES:
                raise ValueError(f"缺少 X{i} 取值")
            atom.SetAtomMapNum(0)
            set_x1_element(atom, ELEMENT_VALUES[symbol])
    return core


def possible_absences(core, choices):
    for site in draft_attachment_atoms(core):
        try:
            vacant_endpoint(core, site, choices)
        except ValueError:
            continue
        yield site


def instantiate_core(group, values, previous_absent):
    """Some X substitutions cannot be sanitized until a non-existent R port is removed."""
    base = concrete_core(group, values)
    choices = group.get("atom_choices")
    possible = set(possible_absences(base, choices)) if choices else set()
    tried = set()
    for vacant in (possible & previous_absent, set(), possible):
        key = tuple(sorted(vacant))
        if key in tried:
            continue
        tried.add(key)
        concrete = remove_vacant(Chem.Mol(base), key, choices)
        if not Chem.SanitizeMol(concrete, catchErrors=True):
            return serialize_draft_mol(concrete), [f"[*:{i}]" for i in key]
    raise ValueError("当前 X 取值与母核的连接或芳香性不兼容。")


def aligned_terms(core, mol, orders, sites):
    """Enumerate cuts at explicit ports, including two labelled branches on the same atom.

    Mappings exchanging a fixed group with a variable stay manual even when the
    resulting term sets coincide. Never use a prefix of an unfinished search.
    """
    ports = [a.GetAtomMapNum() for a in core.GetAtoms() if not a.GetAtomicNum()]
    found = {}
    trials = 0
    for order in orders:
        mapped = set(order)
        slots = defaultdict(list)
        for (anchor, kind), port in zip(sites, ports, strict=True):
            slots[order[anchor], kind].append(port)
        edges = defaultdict(list)
        for index in order:
            for bond in mol.GetAtomWithIdx(index).GetBonds():
                if bond.GetOtherAtomIdx(index) not in mapped:
                    edges[index, bond.GetBondType()].append(bond.GetIdx())
        possibilities = []
        for label, ids in slots.items():
            n = len(edges[label])
            possibilities.append(list(islice(permutations(ids, n), MAX_ROW_CHOICES+1)))
        if trials + prod(map(len, possibilities)) > 256 or any(len(p) > MAX_ROW_CHOICES for p in possibilities):
            return []
        for placement in product(*possibilities):
            trials += 1
            cuts = {bond:p for label, values in zip(slots, placement, strict=True)
                    for bond, p in zip(edges[label], values, strict=True)}
            parts = [f"[H][*:{p}]" for p in ports if p not in cuts.values()]
            if cuts:
                broken = Chem.FragmentOnBonds(mol, list(cuts), dummyLabels=[(v,v) for v in cuts.values()])
                for atom in list(broken.GetAtoms())[mol.GetNumAtoms():]:
                    atom.SetAtomMapNum(atom.GetIsotope())
                    atom.SetIsotope(0)
                for indices in Chem.GetMolFrags(broken):
                    if not mapped.intersection(indices):
                        parts.append(Chem.MolFragmentToSmiles(broken, atomsToUse=list(indices), isomericSmiles=True))
            found[combo_key(parts)] = sorted(parts)
            if len(found) > MAX_ROW_CHOICES:
                return []
    return list(found.values())


def linked_terms(row, initial):
    """Reconstitute each complete proposed assignment, keeping unrelated branches."""
    keep = [part for part in initial if term_key(part) != row["original"]]
    if len(initial) - len(keep) != 1:
        return []
    cuts = [cut for key in ("cuts", "optional_bond_cuts", "ring_hydrogen_cuts") for cut in row.get(key, ())]
    if len(cuts) > MAX_ROW_CHOICES:
        return []
    return [[*keep, *(f"{site}={part}" for site,part in zip(row["sites"], cut, strict=True))] for cut in cuts]


def solve_rows(group, records):
    """Keep ambiguous alignments separate from unique solutions, even across X choices."""
    count = atom_variable_count(group)
    choices = group.get("atom_choices")
    core = molecule(group["core"])
    if not core:
        raise ValueError("当前通式无法解析。")
    if count:
        atom_variable_positions(core, count, atom_choices=choices)
    domains = [(choices or {}).get(f"X{i}", ("CH","N")) for i in range(1, count+1)]
    rows = {r["id"]:r for r in records if not r["problems"]}
    if not rows:
        return {}, {}
    if prod(map(len,domains)) > MAX_X_COMBINATIONS:
        return {}, {key:dict(reason="X 取值组合超过试算上限，请缩小取值范围。", options=[]) for key in rows}
    found = defaultdict(dict)
    reasons, uncertain, incomplete, alignments = {}, set(), set(), {}
    sources = defaultdict(list)

    def accept(identifier, parts):
        if len(parts) > 100 or any(len(t) > 4000 for t in parts):
            incomplete.add(identifier)
            return
        try:
            if rebuild(group["core"], parts, x_sites=count, atom_choices=choices) != rows[identifier]["key"]:
                return
        except (ValueError, RuntimeError):
            return
        values = found[identifier]
        if len(values) >= MAX_ROW_CHOICES:
            incomplete.add(identifier)
        else:
            values[combo_key(parts)] = parts

    for option in product(*domains):
        variables = [f"X{i}={s}" for i,s in enumerate(option,1)]
        try:
            concrete, vacancies = instantiate_core(group, variables, set()) if count else (group["core"], [])
        except ValueError:
            continue
        split = decompose(list(rows.values()), concrete, collect_choices=True)
        for result in split["groups"]:
            for key, terms in result["assignments"].items():
                sources[key].append(None)
                accept(key, [*variables, *vacancies, *terms])
        for item in split["pending"]:
            key = item["id"]
            reason = item["reason"]
            if item.get("alignments"):
                alignments[key] = item["alignments"]
            if item.get("candidate_groups") or item.get("atoms"):
                uncertain.add(key)
                sources[key].append([*variables, *vacancies, *item["fragments"]]
                                    if item.get("fragments") else None)
                for terms in item.get("candidate_groups", ()):
                    accept(key, [*variables, *vacancies, *terms])
            if item.get("candidates_truncated") or any(s in reason for s in ("上限","过多","未完成","超时")):
                incomplete.add(key)
            if key not in reasons or key in uncertain or key in incomplete:
                reasons[key] = reason
    auto, pending = {}, {}
    for key in rows:
        options = list(found[key].values())
        if key in incomplete:
            pending[key] = dict(reason="搜索达到上限，未能核完全部归属，请单独核对。", options=[])
        elif len(options) == 1 and key not in uncertain:
            auto[key] = options[0]
        else:
            reason = ("有多种可回拼的归属，请确认各位置的取值。" if len(options)>1 else
                      "同一取值有多个骨架对齐位置，仍需核对连接位置。" if options else
                      reasons.get(key, "无法按当前画法完整回拼。"))
            pending[key] = dict(reason=reason, options=options, alignments=alignments.get(key, []))
            # A position rule can resolve a cut, never a competing scaffold or X assignment.
            if len(options) > 1 and len(sources[key]) == 1 and sources[key][0]:
                pending[key]["unsplit"] = sources[key][0]
    return auto, pending


def drawing_positions(group, records, pending, families):
    """A shortcut may only select exact options already verified for each numbered row."""
    from .linked_r_batch import linked_r_chain, position_choices

    originals = {k:v["unsplit"] for k,v in pending.items() if v.get("unsplit")}
    if len(originals) < 2 or len(linked_r_chain(molecule(group["core"]))) != 1:
        return []
    choices = {(key, combo_key(parts)): option["key"]
               for family in families for option in family["options"]
               for key,parts in option["assignments"].items() if key in originals}
    proposals = position_choices({**group, "assignments":originals}, records, verified_options=choices)
    return [p for p in proposals if p["matching"] >= 2]


def _shape(term):
    """A class is a presentation aid, never permission to adopt an assignment."""
    if ATOM_VARIABLE.fullmatch(term):
        return ("X",term)
    linked = LINKED_R_VALUE.fullmatch(term)
    value = linked[2] if linked else term
    mol = molecule(value)
    site = linked[1] if linked else "R"
    if (not linked or any(a.GetIsotope() or a.GetFormalCharge() or a.GetChiralTag() for a in mol.GetAtoms())
            or any(b.GetStereo() for b in mol.GetBonds())):
        return (site,term_key(term))
    if not mol.GetNumHeavyAtoms():
        return (site,term_key(term))
    # Abstract terminal substituents and one-atom links. Keep the exact
    # longer inner fragments, bond types and numbered connection ports.
    ports = [a for a in mol.GetAtoms() if not a.GetAtomicNum()]
    if len(ports) == 2 and mol.GetNumHeavyAtoms() == 1:
        return (site, "link", tuple(sorted((p.GetAtomMapNum(), str(p.GetBonds()[0].GetBondType())) for p in ports)))
    if len(ports) != 1:
        return (site,term_key(term))
    port, = ports
    near = port.GetNeighbors()[0]
    return (site, "tail", port.GetAtomMapNum(), str(port.GetBonds()[0].GetBondType()),
            mol.GetNumHeavyAtoms(), mol.GetRingInfo().NumRings(), near.GetIsAromatic(),
            near.IsInRing(), near.GetDegree(), str(near.GetHybridization()) if near.IsInRing() else "")


def grouped_choices(pending):
    """Share a button only if every option has a unique counterpart in every member."""
    families = {}
    for identifier, item in pending.items():
        if not item["options"]:
            continue
        signatures = [tuple(sorted(_shape(t) for t in parts)) for parts in item["options"]]
        if len(set(signatures)) != len(signatures):
            signatures = [combo_key(parts) for parts in item["options"]]
        ordered = sorted(zip(signatures, item["options"], strict=True), key=lambda pair:pair[0])
        signature = tuple(k for k,_ in ordered)
        # At most one variable may differ within each proposed cut. Recompute
        # the intersection against every member, not only the first example.
        if existing := families.get(signature):
            for option, (_, parts) in zip(existing["options"], ordered, strict=True):
                common = option["common"] & set(combo_key(parts))
                if len(common) < len(parts)-1:
                    signature = ("exact", tuple(combo_key(p) for _,p in ordered))
                    break
        family = families.setdefault(signature, {"key":f"F{len(families)+1}", "reason":item["reason"], "ids":[],
            "options":[dict(key=f"O{i}", assignments={}, suggested_ids=[]) for i in range(1,len(ordered)+1)]})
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

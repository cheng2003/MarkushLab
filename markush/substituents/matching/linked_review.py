"""Describe pending cuts and preview reuse of a reviewed decision."""
from collections import defaultdict
from functools import lru_cache
from rdkit import Chem
from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import molecule, split_linked_r_values
from .linked_positions import apply_review_cut, apply_position_split, remerge_linked_r_assignments
from .linked_solver import chain_sites, chain_split_plan


def chain_review_summary(group, records, edges, *, plan=None):
    if plan is None:
        plan = chain_split_plan(group, records, edges)
    pending_ids = set(plan["assignments"])
    choices = manual = 0
    for pending in plan["pending_groups"]:
        pending_ids.update(pending["ids"])
        if pending["cuts"] or pending.get("ring_hydrogen_cuts") or pending.get("optional_bond_cuts"):
            choices += len(pending["ids"])
        else:
            manual += len(pending["ids"])
    sites = chain_sites(edges)
    site_keys = set(sites)
    missing = set()
    for identifier in pending_ids:
        defined = {part.partition("=")[0] for part in group["assignments"][identifier]}
        missing.update(site_keys - defined)
    return {"pending": len(pending_ids), "choices": choices, "manual": manual,
            "ready": len(plan["assignments"]), "missing_sites": [site for site in sites if site in missing]}


@lru_cache(maxsize=2048)
def chain_cut_end(smiles, port, anchor=None):
    fragment = molecule(smiles)
    ends = [atom for atom in fragment.GetAtoms()
            if not atom.GetAtomicNum() and atom.GetAtomMapNum() == port and atom.GetDegree() == 1]
    if len(ends) != 1:
        return None
    end, = ends
    atom, = end.GetNeighbors()
    ring_position = "芳环" if atom.GetIsAromatic() else "环内" if atom.IsInRing() else "链上"
    environment = (atom.GetSymbol(), ring_position, str(atom.GetHybridization()))
    if anchor is None:
        return environment
    entrances = [marker.GetIdx() for marker in fragment.GetAtoms()
                 if not marker.GetAtomicNum() and marker.GetAtomMapNum() == anchor]
    if len(entrances) != 1:
        return None
    distance = len(Chem.GetShortestPath(fragment, entrances[0], end.GetIdx())) - 2
    return (*environment, distance) if distance > 0 else None


def cut_environments(cut, connections):
    return tuple((chain_cut_end(near, edge.join, edge.anchor), chain_cut_end(far, edge.join))
                 for edge, near, far in zip(connections, cut, cut[1:]))


def describe_cut_environments(environments):
    boundary = "、".join(f"{left[1]}{left[0]}到{right[1]}{right[0]}" for left, right in environments)
    distances = "、".join(str(left[3]) for left, _ in environments)
    return boundary, f"从各自连接端到切口，依次保留 {distances} 个原子。"


def summarize_applied_chain_cuts(previous, current, records, edges):
    pending = chain_split_plan(previous, records, edges)["pending_groups"]
    offset = {edge.near_site: index for index, edge in enumerate(edges)}
    families = {}
    for entry in pending:
        if len(entry["cuts"]) < 2:
            continue
        for identifier in entry["ids"]:
            parts = current["assignments"].get(identifier)
            if not parts:
                continue
            values, _ = split_linked_r_values(parts)
            cut = tuple(values.get(site) for site in entry["sites"])
            if cut not in entry["cuts"]:
                continue
            environments = cut_environments(cut, edges[offset[entry["sites"][0]]:])
            if not all(left and right for left, right in environments):
                continue
            key = (entry["sites"], environments)
            if key not in families:
                label, reason = describe_cut_environments(environments)
                families[key] = {"label": label, "reason": reason, "ids": [],
                                 "examples": [{"original": entry["original"], "sites": entry["sites"],
                                               "cut": cut, "ids": [identifier]}]}
            families[key]["ids"].append(identifier)
    return sorted(families.values(), key=lambda entry: -len(entry["ids"]))


def chain_cut_families(pending_groups, edges):
    """Collect uniquely located cuts with the same oriented bond environments."""
    offset = {edge.near_site: index for index, edge in enumerate(edges)}
    families = defaultdict(list)
    for entry in pending_groups:
        checkpoint()
        if len(entry["cuts"]) < 2:
            continue
        connections = edges[offset[entry["sites"][0]]:]
        candidates = defaultdict(list)
        for option, cut in enumerate(entry["cuts"], 1):
            environments = cut_environments(cut, connections)
            if all(left and right for left, right in environments):
                candidates[environments].append((option, cut))
        for environments, matches in candidates.items():
            if len(matches) == 1:
                (option, cut), = matches
                families[(entry["sites"], environments)].append(
                    {"original": entry["original"], "sites": entry["sites"], "ids": entry["ids"],
                     "option": option, "cut": cut})
    return sorted(families.items(), key=lambda item: -sum(len(row["ids"]) for row in item[1]))


def pending_ring_exceptions(group, records, edges):
    plan = apply_position_split(group, records, "after_first_ring")
    result = []
    for pending in plan["pending_groups"]:
        ring_cuts = [(cut["near"], cut["far"]) for cut in pending["cuts"] if cut.get("kind") == "ring_hydrogen"]
        if ring_cuts:
            result.append({**pending, "sites": chain_sites(edges), "ring_hydrogen_cuts": ring_cuts,
                           "cuts": [(cut["near"], cut["far"]) for cut in pending["cuts"]
                                    if cut.get("kind") != "ring_hydrogen"]})
    return result


def verify_reviewed_cut(group, records, edges, ids, cut, *, terminal_rule=None):
    subset = {identifier: group["assignments"][identifier] for identifier in ids}
    review_group = {**group, "assignments": subset}
    result = (apply_review_cut(review_group, records, cut) if len(edges) == 1
              else chain_split_plan(review_group, records, edges, review_cut=cut, terminal_rule=terminal_rule))
    return result["assignments"]


@lru_cache(maxsize=2048)
def fragment_with_port_signature(smiles):
    fragment = molecule(smiles)
    ports = []
    for atom in fragment.GetAtoms():
        port = atom.GetAtomMapNum() if not atom.GetAtomicNum() else 0
        if not atom.GetAtomicNum():
            ports.append(port)
        at_port = any(not neighbor.GetAtomicNum() for neighbor in atom.GetNeighbors())
        atom.SetProp("cut_signature", str((port, atom.GetIsotope(), atom.GetFormalCharge(),
                                          str(atom.GetHybridization()) if at_port else "",
                                          fragment.GetRingInfo().NumAtomRings(atom.GetIdx()))))
    return fragment, tuple(sorted(ports))


def exceptional_cut_matches(reference, target, kind):
    part = len(reference) - (2 if kind == "ring_hydrogen_cuts" else 1)
    if reference[:part] != target[:part] or reference[part + 1:] != target[part + 1:]:
        return False
    query, reference_ports = fragment_with_port_signature(reference[part])
    fragment, target_ports = fragment_with_port_signature(target[part])
    if reference_ports != target_ports:
        return False
    parameters = Chem.SubstructMatchParameters()
    parameters.useChirality = True
    parameters.atomProperties = ["cut_signature"]
    return fragment.HasSubstructMatch(query, parameters)


def preview_similar_chain_cuts(group, records, edges, reference_id, review_cut):
    """Reuse an explicit cut when the retained fragments and oriented cut agree."""
    if len(edges) == 1:
        group = {**group, "assignments": remerge_linked_r_assignments(group)}
        pending = pending_ring_exceptions(group, records, edges)
    else:
        pending = chain_split_plan(group, records, edges)["pending_groups"]
    source = next((entry for entry in pending if reference_id in entry["ids"]), None)
    kinds = ("ring_hydrogen_cuts", "optional_bond_cuts")
    kind = next((key for key in kinds if source and review_cut in source.get(key, ())), None)
    if not source or (not kind and (len(edges) == 1 or review_cut not in source["cuts"])):
        raise ValueError("请从当前待确认分组中选择需要复用的切法。")
    related = []
    if kind:
        for entry in pending:
            if entry is source or entry["sites"] != source["sites"]:
                continue
            matches = [cut for cut in entry.get(kind, ()) if exceptional_cut_matches(review_cut, cut, kind)]
            if len(matches) == 1:
                related.append({"original": entry["original"], "sites": entry["sites"],
                                "ids": entry["ids"], "cut": matches[0]})
    else:
        for _, members in chain_cut_families(pending, edges):
            if any(reference_id in member["ids"] and review_cut == member["cut"] for member in members):
                related = [member for member in members
                           if reference_id not in member["ids"] and member["cut"][:-1] == review_cut[:-1]]
                break

    assignments = verify_reviewed_cut(group, records, edges, source["ids"], review_cut)
    source_ids = list(assignments)
    similar_ids = []
    examples = []
    for entry in related:
        checked = verify_reviewed_cut(group, records, edges, entry["ids"], entry["cut"])
        assignments.update(checked)
        similar_ids.extend(checked)
        if checked and len(examples) < 4:
            examples.append({**entry, "ids": list(checked)})
    return {"assignments": assignments, "source_ids": source_ids, "similar_ids": similar_ids,
            "examples": examples, "kind": kind, "pending_count": sum(
                identifier not in assignments for entry in pending for identifier in entry["ids"]
            )}

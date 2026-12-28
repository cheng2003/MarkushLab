"""Attachment-rooted, lossless decomposition of observed R groups.

A single ring system (including fused/spiro rings) or the chain before
the next ring is a useful level. Only an unambiguous, strictly smaller
child can be recursed into. Definitions go through the same assembly,
naming, trace and claim validators as drawings made by hand.
"""
from collections import deque
from copy import deepcopy
from itertools import combinations
from time import monotonic

from rdkit import Chem, rdBase

from markush.infrastructure.ai_preview import checkpoint
from markush.chemistry import molecule, ring_atom_systems
from .split import (
    TemplateSearchLimit, preview_fragment_split, site_fragments_in_group,
    source_alias, sub_definition_sources, sub_definition_status,
)
from markush.claims.upper_layering import canonical, option_values


MAX_DEPTH = 4
MAX_DEFINITIONS = 8
MAX_SOURCES = 192
MAX_TEMPLATES = 24
MAX_EXAMPLES = 12


def _check(end):
    checkpoint()
    if monotonic() >= end:
        raise TimeoutError


def _root(mol):
    ports = [a for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
    if len(ports) != 1 or ports[0].GetDegree() != 1 or not ports[0].GetAtomMapNum():
        raise ValueError("请从单个 R 位、连接端明确的片段开始分层。")
    return ports[0]


def _cut(mol, bonds, site):
    split = Chem.FragmentOnBonds(mol, bonds, dummyLabels=[(0, 0)]*len(bonds))
    for piece in Chem.GetMolFrags(split, asMols=True):
        if not any(not a.GetAtomicNum() and a.GetAtomMapNum() == site for a in piece.GetAtoms()):
            continue
        children = [a for a in piece.GetAtoms() if not a.GetAtomicNum() and not a.GetAtomMapNum()]
        if len(children) != len(bonds):
            return None
        # Number ports by the retained graph, never by the input atom order.
        order = Chem.CanonicalRankAtoms(piece, includeChirality=True)
        labels = (i for i in range(1, len(children)+2) if i != site)
        for atom in sorted(children, key=lambda a: order[a.GetIdx()]):
            atom.SetAtomMapNum(next(labels))
        return piece
    return None


def _templates(text):
    original = molecule(text)
    if not original or original.GetNumHeavyAtoms() < 3 or original.GetNumAtoms() > 128:
        return
    mol = molecule(canonical(original))
    port = _root(mol)
    root = port.GetNeighbors()[0]
    boundary, chain = set(), set()
    if root.IsInRing():
        unit = next(r for r in ring_atom_systems(mol) if root.GetIdx() in r)
        for i in unit:
            for b in mol.GetAtomWithIdx(i).GetBonds():
                j = b.GetOtherAtomIdx(i)
                if j not in unit and j != port.GetIdx() and b.GetBondType() == Chem.BondType.SINGLE:
                    boundary.add(b.GetIdx())
    else:
        visited = {port.GetIdx(), root.GetIdx()}
        pending = [root]
        while pending:
            atom = pending.pop()
            for b in atom.GetBonds():
                other = b.GetOtherAtom(atom)
                if other.GetIdx() in visited:
                    continue
                visited.add(other.GetIdx())
                if not other.IsInRing():
                    pending.append(other)
                if b.GetBondType() == Chem.BondType.SINGLE and not b.IsInRing():
                    (boundary if other.IsInRing() else chain).add(b.GetIdx())
    # Prefer natural ring boundaries. For entirely acyclic tails also try
    # shared prefixes. Never split a ring bond to get a longer template.
    for k in range(min(3, len(boundary)), 0, -1):
        for cuts in combinations(sorted(boundary), k):
            piece = _cut(mol, cuts, port.GetAtomMapNum())
            if piece:
                yield True, piece.GetNumHeavyAtoms(), canonical(piece)
    for cut in sorted(chain):
        piece = _cut(mol, [cut], port.GetAtomMapNum())
        if piece and piece.GetNumHeavyAtoms() >= 2:
            yield False, piece.GetNumHeavyAtoms(), canonical(piece)


def _site(rules, original, name, parent_id):
    mol = molecule(original)
    if not mol:
        raise ValueError("请先选择已有的取代基。")
    site = _root(mol).GetAtomMapNum()
    targets = []
    for group in rules["groups"]:
        if name and group["name"] != name:
            continue
        if not parent_id:
            sources = site_fragments_in_group(group, site)
            if source_alias(sources, original):
                targets.append((group, None, None, sources))
        else:
            for parent in group.get("sub_definitions", []):
                if parent["id"] != parent_id or parent.get("source") != "manual":
                    continue
                for index in range(len(parent["variables"])):
                    sources = sub_definition_sources(parent, index)
                    if source_alias(sources, original):
                        targets.append((group, parent, index, sources))
    if len(targets) != 1:
        raise ValueError("未能唯一确定要拆分的位置，请在当前草稿中重新选择具体片段。")
    return targets[0]


def _verified(preview):
    definition = preview["definition"]
    if (preview["limited_fragments"] or len(definition["options"]) < 2
            or any(len(item["values"]) < 2 for item in preview["per_variable_values"])):
        return False
    for option in definition["options"]:
        for item in option["fragments"]:
            if sub_definition_status(definition, option, item["smiles"]) != "verified":
                return False
            parent_size = molecule(item["smiles"]).GetNumHeavyAtoms()
            if any(value and molecule(value).GetNumHeavyAtoms() >= parent_size for value in option_values(option)):
                return False
    return True


def _best(rules, name, parent, sources, selected, end, stats):
    if not 2 <= len(sources) <= MAX_SOURCES:
        if len(sources) > MAX_SOURCES:
            stats["limited"] = True
        return None
    samples = sorted(sources, key=lambda s: (-len(sources[s]), s))
    if selected:
        samples.remove(selected)
        samples.insert(0, selected)
    choices = {}
    if len(samples) > MAX_EXAMPLES:
        stats["limited"] = True
    for value in samples[:MAX_EXAMPLES]:
        _check(end)
        for natural, atoms, template in _templates(value):
            _check(end)
            choices.setdefault(template, (natural, atoms, value))
            if len(choices) >= MAX_TEMPLATES:
                stats["limited"] = True
                break
        if len(choices) >= MAX_TEMPLATES:
            break
    best, rank = None, None
    for template, (natural, atoms, example) in sorted(choices.items()):
        _check(end)
        try:
            trial = preview_fragment_split(
                rules, selected or example, template, replacement_format="smiles", group_name=name,
                display_mode="paired", parent_id=parent["id"] if parent else None,
                require_unique=True, deadline=end,
            )
        except TemplateSearchLimit:
            stats["limited"] = True
            continue
        except ValueError:
            continue
        if trial["limited_fragments"]:
            stats["limited"] = True
        if trial["matched_count"] < 2 or not _verified(trial):
            continue
        score = (trial["matched_molecule_count"], trial["matched_count"], natural,
                 -len(trial["variables"]), atoms)
        if rank is None or score > rank:
            best, rank = trial, score
    return best


def propose_tree(previous, original, name=None, parent_id=None, *, deadline=None):
    """Build an opt-in change. Partial children remain explicit at their parent."""
    end = monotonic()+6 if deadline is None else deadline
    rules = deepcopy(previous)
    group, parent, index, sources = _site(rules, original, name, parent_id)
    definitions = group.setdefault("sub_definitions", [])
    work = deque([(parent, index, sources, source_alias(sources, original), 1)])
    layers = []
    stats = {"limited": False}
    try:
        while work:
            _check(end)
            if len(layers) >= MAX_DEFINITIONS or len(definitions) >= 40:
                stats["limited"] = True
                break
            parent, index, sources, selected, level = work.popleft()
            with rdBase.BlockLogs():
                trial = _best(rules, group["name"], parent, sources, selected, end, stats)
            if not trial:
                continue
            definition = trial["definition"]
            # If one value occurs at two sibling sites the original anchor
            # may be insufficient. Do not silently move the split.
            if definition.get("parent_index") != index:
                continue
            _check(end)
            definitions.append(definition)
            covered = {item["smiles"] for item in trial["matched_fragments"]}
            residual = sorted({key for value in sources.keys()-covered for key in sources[value]})
            pairings = [
                {"values": list(option_values(option)),
                 "ids": sorted({key for item in option["fragments"] for key in item["input_ids"]})}
                for option in definition["options"]
            ]
            layers.append(dict(level=level, retained_ids=residual, pairings=pairings, **{
                k:trial[k] for k in ("site_label","variables","figure","matched_count","total_site_fragments",
                                     "matched_molecule_count","already_covered_count","unmatched_count",
                                     "per_variable_values")}))
            for i in range(len(definition["variables"])):
                children = sub_definition_sources(definition, i)
                if len(children) >= 2:
                    if level == MAX_DEPTH:
                        stats["limited"] = True
                    else:
                        work.append((definition, i, children, None, level+1))
    except TimeoutError:
        stats["limited"] = True
    if not layers:
        message = ("本次分层搜索达到上限，原片段已保留。" if stats["limited"] else
                   "未找到至少两种可唯一回拼的同位片段，已保留原取值。可以手动指定切口。")
        raise ValueError(message)
    return rules, dict(group=group["name"], layers=layers, **stats)

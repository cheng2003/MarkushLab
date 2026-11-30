from collections import defaultdict
from typing import NamedTuple

from rdkit import Chem, rdBase

from .chemistry import atom_variable_count, linked_r_layout, molecule, rebuild, split_linked_r_values


class SplitConnection(NamedTuple):
    near_site: str
    far_site: str
    anchor: int
    join: int
    bond_type: str


def split_connection(core):
    layout = linked_r_layout(core) if core is not None else {}
    if len(layout) == 2:
        for site, ports in layout.items():
            if len(ports) != 2:
                continue
            anchors = [port for port in ports if port["atom_index"] is not None]
            joins = [port for port in ports if port["atom_index"] is None]
            if len(anchors) == len(joins) == 1:
                anchor, join = anchors[0], joins[0]
                if anchor["port"] == int(site[1:]) and len(layout[join["target"]]) == 1:
                    return SplitConnection(site, join["target"], anchor["port"], join["port"], join["bond_type"])
    raise ValueError("批量拆分适用于从一个已有 R 位向外接一个新 R 位。")


def split_fragments(fragment, connection):
    anchors = [atom for atom in fragment.GetAtoms() if not atom.GetAtomicNum()
               and atom.GetAtomMapNum() == connection.anchor and atom.GetDegree() == 1]
    if len(anchors) != 1 or len(Chem.GetMolFrags(fragment)) != 1:
        return {}
    tagged = [(fragment, bond.GetIdx()) for bond in fragment.GetBonds()
              if not bond.IsInRing() and str(bond.GetBondType()) == connection.bond_type
              and bond.GetBeginAtom().GetAtomicNum() > 1 and bond.GetEndAtom().GetAtomicNum() > 1]
    root = anchors[0].GetNeighbors()[0]
    if fragment.GetNumHeavyAtoms() == 1 and connection.bond_type == "SINGLE" and root.GetTotalNumHs():
        # A one-atom substituent can keep that atom and place H at the new variable.
        explicit = Chem.AddHs(fragment, onlyOnAtoms=[root.GetIdx()])
        for bond in explicit.GetAtomWithIdx(root.GetIdx()).GetBonds():
            if bond.GetOtherAtomIdx(root.GetIdx()) >= fragment.GetNumAtoms():
                tagged.append((explicit, bond.GetIdx()))
                break

    options = defaultdict(set)
    with rdBase.BlockLogs():
        for source, index in tagged:
            cut = Chem.FragmentOnBonds(source, [index], dummyLabels=[(0, 0)])
            for atom in list(cut.GetAtoms())[source.GetNumAtoms():]:
                atom.SetAtomMapNum(connection.join)
            pieces = Chem.GetMolFrags(cut, asMols=True, sanitizeFrags=False)
            if len(pieces) != 2 or any(Chem.SanitizeMol(piece, catchErrors=True) for piece in pieces):
                continue
            near, far = pieces
            if not any(not atom.GetAtomicNum() and atom.GetAtomMapNum() == connection.anchor for atom in near.GetAtoms()):
                near, far = far, near
            options[Chem.MolToSmiles(Chem.RemoveHs(near))].add(Chem.MolToSmiles(Chem.RemoveHs(far)))
    return options


def batch_split(group, records, retained_fragment=None):
    """List cuts in existing assignments, or verify one chosen cut against the batch."""
    connection = split_connection(molecule(group["core"]))
    valid = {item["id"]: item["key"] for item in records if not item["problems"]}
    originals, pending, options, preserved = {}, {}, {}, []
    molecules, cuts = {}, {}
    hydrogen = f"[H][*:{connection.join}]"
    for identifier, parts in group["assignments"].items():
        if identifier not in valid:
            pending[identifier] = "该编号的输入仍待确认。"
            continue
        try:
            values, ordinary = split_linked_r_values(parts)
        except ValueError as exc:
            pending[identifier] = str(exc)
            continue
        if values:
            preserved.append(identifier)
            continue
        attached = []
        for index, text in enumerate(ordinary):
            if text not in molecules:
                molecules[text] = molecule(text)
            fragment = molecules[text]
            if fragment is not None and any(not atom.GetAtomicNum() and atom.GetAtomMapNum() == connection.anchor
                                            for atom in fragment.GetAtoms()):
                attached.append(index)
        if len(attached) != 1:
            pending[identifier] = f"找不到唯一的原 {connection.near_site} 片段。"
            continue
        index, = attached
        original = ordinary[index]
        if original not in cuts:
            cuts[original] = split_fragments(molecules[original], connection)
        candidates = cuts[original]
        if not candidates:
            pending[identifier] = "原片段上没有能按该键型拆开的连接。"
            continue
        originals[identifier] = (ordinary[:index] + ordinary[index+1:], candidates)
        outer_sites = {f"R{atom.GetAtomMapNum()}" for atom in molecules[original].GetAtoms()
                       if not atom.GetAtomicNum() and atom.GetAtomMapNum() != connection.anchor}
        for near, possible in candidates.items():
            if len(possible) != 1:
                continue
            far, = possible
            option = options.setdefault(near, {"retained_fragment": near, "original": original, "far_fragment": far,
                                               "matching": 0, "hydrogen": 0, "bridged": 0, "other_sites": set()})
            option["matching"] += 1
            option["hydrogen"] += int(far == hydrogen)
            option["bridged"] += int(bool(outer_sites))
            option["other_sites"].update(outer_sites)
            if option["far_fragment"] == hydrogen and far != hydrogen:
                option.update(original=original, far_fragment=far)

    if retained_fragment is None:
        ordered = sorted(options.values(), key=lambda item: (-item["matching"], len(item["retained_fragment"]), item["retained_fragment"]))
        return {"near_site": connection.near_site, "far_site": connection.far_site,
                "options": [{**item, "other_sites": sorted(item["other_sites"])} for item in ordered],
                "preserved": len(preserved)}

    if retained_fragment not in options:
        raise ValueError("当前草稿没有这个拆法，请重新查找。")
    assignments = {}
    for identifier, (ordinary, candidates) in originals.items():
        possible = candidates.get(retained_fragment, ())
        if len(possible) != 1:
            pending[identifier] = "找到多种可行拆分。" if possible else "没有找到所选的保留片段。"
            continue
        far, = possible
        parts = [*ordinary, f"{connection.near_site}={retained_fragment}", f"{connection.far_site}={far}"]
        if len(parts) > 100 or any(len(part) > 4000 for part in parts):
            pending[identifier] = "拆分后的片段或组合超出草稿支持长度。"
            continue
        try:
            rebuilt = rebuild(group["core"], parts, x_sites=atom_variable_count(group), atom_choices=group.get("atom_choices"))
        except ValueError as exc:
            pending[identifier] = str(exc)
            continue
        if rebuilt != valid[identifier]:
            pending[identifier] = "拆分后未能拼回原分子。"
            continue
        assignments[identifier] = parts
    return {"assignments": assignments, "preserved": len(preserved),
            "pending": [{"id": identifier, "reason": reason} for identifier, reason in pending.items()]}

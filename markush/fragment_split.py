"""Manual splitting of Stage 1 substituent fragments into hierarchical sub-R variables."""

from collections import defaultdict
from itertools import permutations, product
import re

from rdkit import Chem, rdBase
from rdkit.Chem import rdqueries

from .chemistry import (
    LINKED_R_VALUE,
    core_site_labels,
    custom_variable_label,
    draft_attachment_atoms,
    draft_smiles_molecule,
    is_atom_variable,
    molecule,
    read_molfile_with_custom_labels,
)
from .storage import uid
from .upper_layering import UPPER_PORT, canonical, join_branch, normalized_fragment, option_values


MAX_SUB_VARIABLES = 4
_smiles_params = Chem.SmilesParserParams()
_smiles_params.removeHs = False
HYDROGEN = {port: Chem.MolFromSmiles(f"[H][*:{port}]", _smiles_params) for port in range(UPPER_PORT, UPPER_PORT + MAX_SUB_VARIABLES)}


def sub_variable_name(site, offset):
    if offset < 26:
        return f"R{site}{chr(ord('a') + offset)}"
    return f"R{site}a{offset - 25}"


def _read_template_mol(template_input, replacement_format="molfile"):
    if replacement_format == "molfile":
        mol = read_molfile_with_custom_labels(template_input, auto_number=False)
        if mol is None or not mol.GetNumAtoms():
            raise ValueError("请绘制有效的片段模板结构。")
        return mol
    mol = draft_smiles_molecule(template_input, auto_number=False)
    if mol is None or not mol.GetNumAtoms():
        raise ValueError("请提供有效的片段模板 SMILES。")
    return mol


def molfile_to_mapped_smiles(molfile):
    """Convert a Ketcher V3000/V2000 molfile with R-group labels to mapped SMILES."""
    mol = _read_template_mol(molfile, replacement_format="molfile")
    with rdBase.BlockLogs():
        if Chem.SanitizeMol(mol, catchErrors=True):
            raise ValueError("结构化学价态有误，请检查绘制内容。")
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.HasProp("atomLabel"):
            atom.ClearProp("atomLabel")
    cleaned = Chem.RemoveHs(mol)
    return canonical(cleaned)


def parse_fragment_template(original_smiles, template_input, *, replacement_format="molfile", return_labels=False):
    """Validate a user-edited fragment template containing 1..4 new sub-R positions."""
    before = molecule(original_smiles)
    if before is None or not before.GetNumAtoms():
        raise ValueError("原片段结构无法解析。")
    before_sites = draft_attachment_atoms(before)
    if len(before_sites) != 1:
        raise ValueError("目前仅支持对单个 R 位的取代基拆分子 R 位，暂不支持跨多 R 位的桥接基团。")
    site, before_atom = next(iter(before_sites.items()))
    expected_bond = before_atom.GetBonds()[0].GetBondType()

    after = _read_template_mol(template_input, replacement_format=replacement_format)
    if len(Chem.GetMolFrags(after)) != 1:
        raise ValueError("拆分模板须为一个连续的片段骨架。")

    mother_candidates = []
    sub_candidates = []
    for atom in after.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        if atom.GetDegree() != 1:
            raise ValueError("每个连接端点或子 R 位只能以单条键连在骨架原子上。")
        neighbor = atom.GetNeighbors()[0]
        if neighbor.GetAtomicNum() == 0:
            raise ValueError("请至少保留 1 个与原连接端相连的骨架原子，再引出子 R 位。")
        label = atom.GetAtomMapNum()
        if label == site:
            mother_candidates.append(atom)
        else:
            sub_candidates.append((label, atom))

    if not mother_candidates:
        raise ValueError(f"请保留原有的连接端（波浪线，对应 R{site}），不要删除它。")
    if len(mother_candidates) > 1:
        suggestion = 1 if site != 1 else 2
        raise ValueError(f"新增的子 R 位编号不能与原连接端 R{site} 重复，请改选其他编号（例如 R{suggestion}）。")

    mother_atom = mother_candidates[0]
    if mother_atom.GetBonds()[0].GetBondType() != expected_bond:
        raise ValueError(f"连接回 R{site} 的波浪线键型必须与原片段一致。")

    if not sub_candidates:
        raise ValueError("请在要拆分的位置至少放置 1 个新的子 R 位（例如用左侧 R-Group 工具放置 R1、R2 等）。")
    if len(sub_candidates) > MAX_SUB_VARIABLES:
        raise ValueError(f"单次拆分最多支持 {MAX_SUB_VARIABLES} 个子 R 位。")
    if after.GetNumHeavyAtoms() < 1:
        raise ValueError("模板中至少须保留 1 个骨架原子。")

    seen_labels = set()
    seen_custom_names = set()
    for label, sub_atom in sub_candidates:
        custom = custom_variable_label(sub_atom)
        if custom:
            if custom in seen_custom_names:
                raise ValueError(f"新增的子变量名 {custom} 重复，请为每个拆分支链使用不同的变量名。")
            seen_custom_names.add(custom)
        if label > 0:
            if label in seen_labels:
                raise ValueError(f"新增的子 R 位编号 R{label} 重复，请为每个拆分支链使用不同的 R 编号。")
            seen_labels.add(label)

    # Sort labeled sub-sites by R number first, then unlabeled dummies by atom index.
    sub_candidates.sort(key=lambda item: (item[0] == 0, item[0], item[1].GetIdx()))
    custom_names = [
        (lbl if (lbl := custom_variable_label(sub_atom)) and not re.fullmatch(r"R[1-9]\d*", lbl) else None)
        for _, sub_atom in sub_candidates
    ]

    editable = Chem.Mol(after)
    for atom in editable.GetAtoms():
        if atom.HasProp("atomLabel"):
            atom.ClearProp("atomLabel")
        if atom.GetAtomicNum() == 0:
            atom.SetIsotope(0)
            atom.SetAtomMapNum(0)
    editable.GetAtomWithIdx(mother_atom.GetIdx()).SetAtomMapNum(1)
    for offset, (_, sub_atom) in enumerate(sub_candidates):
        editable.GetAtomWithIdx(sub_atom.GetIdx()).SetAtomMapNum(UPPER_PORT + offset)

    with rdBase.BlockLogs():
        if Chem.SanitizeMol(editable, catchErrors=True):
            raise ValueError("拆分模板的化学价态有误，请检查结构。")
    if return_labels:
        return site, canonical(Chem.RemoveHs(editable)), len(sub_candidates), custom_names
    return site, canonical(Chem.RemoveHs(editable)), len(sub_candidates)


def rejoin_template(template_scaffold, branches):
    """Reassemble a normalized template scaffold and its sub-variable branches."""
    rebuilt = template_scaffold
    for port, branch in enumerate(branches, UPPER_PORT):
        piece = molecule(branch) if branch else HYDROGEN[port]
        if piece is None:
            return None
        rebuilt = join_branch(molecule(rebuilt), piece)
        if not rebuilt:
            return None
    return rebuilt


def replace_sub_definition_structure(definition, original, replacement):
    """Update the decomposition and return replacements for its complete R fragments."""
    editing_scaffold = original == definition["figure"]
    scaffold = replacement if editing_scaffold else definition["scaffold"]
    replacements = {}
    options = {}
    site = definition["site"]
    for option in definition["options"]:
        before = tuple(option_values(option))
        values = tuple(replacement if not editing_scaffold and value == original else value for value in before)
        target = options.setdefault(values, {})
        changed = editing_scaffold or values != before
        if changed:
            try:
                text = rejoin_template(scaffold, values)
                full = molecule(text)
            except (ValueError, RuntimeError):
                full = None
            ports = draft_attachment_atoms(full) if full is not None else {}
            if ports.keys() != {1} or ports[1].GetDegree() != 1:
                raise ValueError("修改后的子 R 位结构无法拼成单一完整片段，请检查连接方向和键型。")
            ports[1].SetAtomMapNum(site)
            assembled = canonical(full)
            if len(assembled) > 4000:
                raise ValueError("拼接后的完整片段超出 SMILES 长度限制。")
        for fragment in option["fragments"]:
            old = fragment["smiles"]
            updated = assembled if changed else old
            if old in replacements and replacements[old] != updated:
                raise ValueError("同一个完整片段对应了不同的子 R 位组合，请先核对拆分定义。")
            replacements[old] = updated
            target.setdefault(updated, set()).update(fragment.get("input_ids", ()))

    definition["scaffold"] = scaffold
    definition["options"] = [
        {**({"value": values[0]} if len(values) == 1 else {"values": list(values)}),
         "fragments": [{"smiles": smiles, "input_ids": sorted(ids)} for smiles, ids in fragments.items()]}
        for values, fragments in options.items()
    ]
    return replacements


def _build_template_query(template_mol, sub_count):
    sub_ports = set(range(UPPER_PORT, UPPER_PORT + sub_count))
    mother_idx = None
    mother_neighbor_old = None
    mother_bond_type = None
    removed_dummies = []
    anchor_ports_old = defaultdict(list)

    for atom in template_mol.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        port = atom.GetAtomMapNum()
        if port == 1:
            mother_idx = atom.GetIdx()
            bond = atom.GetBonds()[0]
            mother_neighbor_old = bond.GetOtherAtomIdx(mother_idx)
            mother_bond_type = bond.GetBondType()
        elif port in sub_ports:
            bond = atom.GetBonds()[0]
            anchor_old = bond.GetOtherAtomIdx(atom.GetIdx())
            anchor_ports_old[anchor_old].append((port, bond.GetBondType()))
            removed_dummies.append(atom.GetIdx())

    rw = Chem.RWMol(template_mol)
    removed_set = set(removed_dummies)
    index_map = {}
    new_idx = 0
    for old_idx in range(template_mol.GetNumAtoms()):
        if old_idx not in removed_set:
            index_map[old_idx] = new_idx
            new_idx += 1

    for idx in sorted(removed_dummies, reverse=True):
        rw.RemoveAtom(idx)

    q_mother = index_map[mother_idx]
    q_mother_neighbor = index_map[mother_neighbor_old]
    anchor_ports = {index_map[old]: sorted(ports) for old, ports in anchor_ports_old.items()}

    # Replace mother dummy with a strict dummy-atom query and relax valence on anchors.
    dummy_query = rdqueries.AtomNumEqualsQueryAtom(0)
    rw.ReplaceAtom(q_mother, dummy_query)
    for q_idx in range(rw.GetNumAtoms()):
        atom = rw.GetAtomWithIdx(q_idx)
        atom.SetAtomMapNum(0)
        if q_idx in anchor_ports:
            atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
            atom.SetNumExplicitHs(0)

    query = rw.GetMol()
    query.UpdatePropertyCache(strict=False)
    Chem.FastFindRings(query)
    query_bonds = {
        (min(b.GetBeginAtomIdx(), b.GetEndAtomIdx()), max(b.GetBeginAtomIdx(), b.GetEndAtomIdx())): b.GetBondType()
        for b in query.GetBonds()
    }
    return query, q_mother, q_mother_neighbor, mother_bond_type, anchor_ports, query_bonds


def match_fragment_to_template(fragment_smiles, template_scaffold, sub_count, *, _compiled=None):
    """Decompose an observed substituent fragment against a template with exact round-trip check."""
    frag = normalized_fragment(fragment_smiles)
    if frag is None:
        return None
    frag_canon = canonical(frag)
    template_mol = molecule(template_scaffold)
    if template_mol is None:
        return None

    if _compiled is None:
        _compiled = _build_template_query(template_mol, sub_count)
    query, q_mother, q_mother_neighbor, mother_bond_type, anchor_ports, query_bonds = _compiled

    frag_mother = next(
        (atom.GetIdx() for atom in frag.GetAtoms() if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() == 1),
        None,
    )
    if frag_mother is None:
        return None

    matches = frag.GetSubstructMatches(query, uniquify=False, useChirality=False)
    if not matches:
        return None

    sub_ports = list(range(UPPER_PORT, UPPER_PORT + sub_count))
    best = None

    for match in matches:
        if match[q_mother] != frag_mother:
            continue
        mbond = frag.GetBondBetweenAtoms(match[q_mother], match[q_mother_neighbor])
        if mbond is None or mbond.GetBondType() != mother_bond_type:
            continue

        matched_f = set(match)
        f_to_q = {f_idx: q_idx for q_idx, f_idx in enumerate(match)}

        # Ensure no extra internal bonds exist among matched atoms in frag (prevents ring-fusion mismatch).
        internal_ok = True
        for bond in frag.GetBonds():
            u, v = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
            if u in matched_f and v in matched_f:
                qu, qv = f_to_q[u], f_to_q[v]
                qkey = (min(qu, qv), max(qu, qv))
                if query_bonds.get(qkey) != bond.GetBondType():
                    internal_ok = False
                    break
        if not internal_ok:
            continue

        # Ensure non-anchor atoms have no external heavy-atom neighbors.
        exterior_ok = True
        anchor_ext_bonds = {}
        for q_idx, f_idx in enumerate(match):
            if q_idx == q_mother:
                continue
            ext = [
                bond for bond in frag.GetAtomWithIdx(f_idx).GetBonds()
                if bond.GetOtherAtomIdx(f_idx) not in matched_f
                and frag.GetAtomWithIdx(bond.GetOtherAtomIdx(f_idx)).GetAtomicNum() > 1
            ]
            if q_idx not in anchor_ports:
                if ext:
                    exterior_ok = False
                    break
            else:
                if len(ext) > len(anchor_ports[q_idx]):
                    exterior_ok = False
                    break
                anchor_ext_bonds[q_idx] = ext
        if not exterior_ok:
            continue

        # Generate valid bond-to-port assignments for each anchor.
        per_anchor_options = []
        possible = True
        for q_anchor, ports_list in sorted(anchor_ports.items()):
            ext = anchor_ext_bonds[q_anchor]
            k_ports = len(ports_list)
            # Pad external bonds with None (meaning H at that port).
            padded = list(ext) + [None] * (k_ports - len(ext))
            valid_here = []
            seen_assign = set()
            for perm in permutations(padded, k_ports):
                key = tuple(b.GetIdx() if b is not None else None for b in perm)
                if key in seen_assign:
                    continue
                seen_assign.add(key)
                ok = True
                for bond, (_, req_type) in zip(perm, ports_list):
                    if bond is None:
                        if req_type != Chem.BondType.SINGLE:
                            ok = False
                            break
                    elif bond.GetBondType() != req_type:
                        ok = False
                        break
                if ok:
                    valid_here.append([(port, bond) for (port, _), bond in zip(ports_list, perm)])
            if not valid_here:
                possible = False
                break
            per_anchor_options.append(valid_here)
        if not possible:
            continue

        for combo in product(*per_anchor_options):
            port_to_bond = {port: bond for group_assign in combo for port, bond in group_assign}
            cut_bonds = [(bond.GetIdx(), port) for port, bond in port_to_bond.items() if bond is not None]

            if not cut_bonds:
                branches = tuple(None for _ in sub_ports)
            else:
                bond_indices = [idx for idx, _ in cut_bonds]
                with rdBase.BlockLogs():
                    cut = Chem.FragmentOnBonds(frag, bond_indices, dummyLabels=[(0, 0)] * len(bond_indices))
                # Identify branch-side dummy atoms for each cut bond.
                # RDKit appends two dummy atoms per cut bond in order:
                # first attached to bond.GetEndAtomIdx(), second attached to bond.GetBeginAtomIdx() (or vice-versa);
                # inspect each newly added dummy atom's sole neighbor to determine which side is outside matched_f.
                base_n = frag.GetNumAtoms()
                bond_port_lookup = {idx: port for idx, port in cut_bonds}
                # Map each cut bond's outer endpoint atom index to its assigned port.
                outer_endpoint_to_ports = defaultdict(list)
                for idx, port in cut_bonds:
                    b = frag.GetBondWithIdx(idx)
                    u, v = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
                    outer = v if u in matched_f else u
                    outer_endpoint_to_ports[outer].append(port)

                assigned_dummy_ports = 0
                for d_idx in range(base_n, cut.GetNumAtoms()):
                    d_atom = cut.GetAtomWithIdx(d_idx)
                    neighbor_idx = d_atom.GetNeighbors()[0].GetIdx()
                    if neighbor_idx not in matched_f and outer_endpoint_to_ports.get(neighbor_idx):
                        d_atom.SetAtomMapNum(outer_endpoint_to_ports[neighbor_idx].pop(0))
                        assigned_dummy_ports += 1
                if assigned_dummy_ports != len(cut_bonds):
                    continue

                pieces = Chem.GetMolFrags(cut, asMols=True, sanitizeFrags=False)
                extracted = {}
                valid_pieces = True
                for piece in pieces:
                    ports_in_piece = [
                        atom.GetAtomMapNum()
                        for atom in piece.GetAtoms()
                        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() in sub_ports
                    ]
                    has_mother = any(
                        atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() == 1
                        for atom in piece.GetAtoms()
                    )
                    if has_mother:
                        if ports_in_piece:
                            valid_pieces = False
                            break
                        continue
                    if len(ports_in_piece) != 1:
                        # Either a disconnected fragment or a ring bridging two sub-sites.
                        valid_pieces = False
                        break
                    with rdBase.BlockLogs():
                        if Chem.SanitizeMol(piece, catchErrors=True):
                            valid_pieces = False
                            break
                    extracted[ports_in_piece[0]] = canonical(Chem.RemoveHs(piece))
                if not valid_pieces or len(extracted) != len(cut_bonds):
                    continue
                branches = tuple(extracted.get(port) for port in sub_ports)

            # Ultimate exactness guarantee: reassemble template + branches and compare canonical isomeric SMILES.
            try:
                rebuilt = rejoin_template(template_scaffold, branches)
            except (ValueError, RuntimeError):
                continue
            if rebuilt == frag_canon:
                rank = (tuple(b is None for b in branches), tuple(b or "" for b in branches))
                if best is None or rank < best[0]:
                    best = (rank, branches)

    return best[1] if best is not None else None


def named_sub_definition(group_name, site, scaffold, options, *, offset=0, definition_id=None,
                         display_mode="independent", custom_variables=None):
    drawn = molecule(scaffold)
    sub_count = len(options[0]["values"]) if "values" in options[0] else 1
    custom_list = list(custom_variables) if custom_variables and len(custom_variables) == sub_count else [None] * sub_count
    variables = [custom_list[index] or sub_variable_name(site, offset + index) for index in range(sub_count)]
    for atom in drawn.GetAtoms():
        port = atom.GetAtomMapNum()
        if UPPER_PORT <= port < UPPER_PORT + sub_count:
            atom.SetProp("atomLabel", variables[port - UPPER_PORT])
    figure = Chem.MolToCXSmiles(drawn, Chem.SmilesWriteParams(), Chem.CXSmilesFields.CX_ATOM_LABELS)
    result = {
        "id": definition_id or uid(),
        "group": group_name,
        "site": site,
        "scaffold": scaffold,
        "figure": figure,
        "variables": variables,
        "category": None,
        "category_max": 0,
        "options": options,
        "source": "manual",
        "display_mode": display_mode,
    }
    if any(custom_list):
        result["custom_variables"] = custom_list
    return result


def _site_fragments_in_group(group, site):
    by_smiles = defaultdict(list)
    allowed = group.get("combinations")
    allowed_set = {tuple(sorted(combo)) for combo in allowed} if allowed is not None else None

    for identifier, combo in group["assignments"].items():
        if allowed_set is not None and tuple(sorted(combo)) not in allowed_set:
            continue
        for part in combo:
            if is_atom_variable(part) or LINKED_R_VALUE.fullmatch(part):
                continue
            mol = molecule(part)
            if mol is None:
                continue
            ports = [atom.GetAtomMapNum() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
            if ports == [site]:
                by_smiles[part].append(identifier)

    if allowed is not None:
        for combo in allowed:
            for part in combo:
                if is_atom_variable(part) or LINKED_R_VALUE.fullmatch(part):
                    continue
                mol = molecule(part)
                if mol is None:
                    continue
                ports = [atom.GetAtomMapNum() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
                if ports == [site] and part not in by_smiles:
                    by_smiles[part] = []

    return dict(by_smiles)


def preview_fragment_split(rules, original_smiles, template_input, *, replacement_format="molfile",
                           group_name=None, display_mode="independent"):
    """Match a user-drawn fragment template against all observed fragments at the same R site."""
    site, scaffold, sub_count, custom_names = parse_fragment_template(
        original_smiles, template_input, replacement_format=replacement_format, return_labels=True,
    )
    target_group = None
    for group in rules["groups"]:
        if group_name and group["name"] != group_name:
            continue
        site_frags = _site_fragments_in_group(group, site)
        if original_smiles in site_frags:
            target_group = group
            break
    if target_group is None:
        raise ValueError("当前基础草稿中未找到该片段所属的通式系列。")

    site_frags = _site_fragments_in_group(target_group, site)
    existing = [item for item in target_group.get("sub_definitions", []) if item["site"] == site]
    already_covered = {
        frag["smiles"]
        for item in existing
        for opt in item["options"]
        for frag in opt["fragments"]
    }
    if original_smiles in already_covered:
        raise ValueError("该片段已被现有的子 R 位拆分覆盖，请先撤销对应拆分后再重新拆。")

    offset = sum(len(item.get("variables", [])) for item in existing)
    template_mol = molecule(scaffold)
    compiled = _build_template_query(template_mol, sub_count)

    grouped = defaultdict(list)
    matched_fragments = []
    for smiles, input_ids in site_frags.items():
        if smiles in already_covered:
            continue
        branches = match_fragment_to_template(smiles, scaffold, sub_count, _compiled=compiled)
        if branches is None:
            continue
        grouped[branches].append({"smiles": smiles, "input_ids": input_ids})
        matched_fragments.append({"smiles": smiles, "values": list(branches), "input_ids": input_ids})

    if not matched_fragments:
        raise ValueError("当前模板未能回拼匹配该位点的任何片段，请检查保留的骨架、立体构型或连接键型。")
    if not any(row["smiles"] == original_smiles for row in matched_fragments):
        raise ValueError("当前模板未能回拼匹配你正在编辑的原片段，请检查是否在原片段上改动了骨架原子或键型。")

    options = []
    for branches in sorted(grouped, key=lambda item: (any(item), tuple(b or "" for b in item))):
        if sub_count == 1:
            options.append({"value": branches[0], "fragments": grouped[branches]})
        else:
            options.append({"values": list(branches), "fragments": grouped[branches]})

    definition = named_sub_definition(
        target_group["name"], site, scaffold, options,
        offset=offset, display_mode=display_mode, custom_variables=custom_names,
    )
    variables = definition["variables"]
    site_name = core_site_labels(target_group["core"]).get(site, f"R{site}")
    per_variable_values = []
    for index, var_name in enumerate(variables):
        seen = []
        for branches in grouped:
            value = branches[index]
            if value not in seen:
                seen.append(value)
        seen.sort(key=lambda val: (val is not None, val or ""))
        per_variable_values.append({"name": var_name, "values": seen})

    matched_molecules = {identifier for row in matched_fragments for identifier in row["input_ids"]}
    total_available = len(site_frags) - len(already_covered & set(site_frags))
    return {
        "group": target_group["name"],
        "site": site,
        "site_label": site_name,
        "definition": definition,
        "variables": variables,
        "figure": definition["figure"],
        "per_variable_values": per_variable_values,
        "matched_fragments": matched_fragments,
        "matched_count": len(matched_fragments),
        "matched_molecule_count": len(matched_molecules),
        "total_site_fragments": len(site_frags),
        "unmatched_count": max(0, total_available - len(matched_fragments)),
        "already_covered_count": len(already_covered & set(site_frags)),
    }


def prune_group_sub_definitions(group):
    """Drop stale sub-definitions or fragments after core/fragment edits."""
    definitions = group.get("sub_definitions")
    if not definitions:
        return
    core = molecule(group["core"])
    valid_sites = set(draft_attachment_atoms(core)) if core is not None else set()
    kept = []
    offsets = defaultdict(int)
    for item in definitions:
        site = item["site"]
        if site not in valid_sites:
            continue
        present = _site_fragments_in_group(group, site)
        updated_options = []
        for option in item["options"]:
            remaining_frags = [
                {"smiles": frag["smiles"], "input_ids": present[frag["smiles"]]}
                for frag in option["fragments"]
                if frag["smiles"] in present
            ]
            if remaining_frags:
                updated_options.append({**option, "fragments": remaining_frags})
        if not updated_options:
            continue
        rebuilt = named_sub_definition(
            group["name"], site, item["scaffold"], updated_options,
            offset=offsets[site], definition_id=item.get("id"),
            display_mode=item.get("display_mode", "independent"),
            custom_variables=item.get("custom_variables"),
        )
        offsets[site] += len(rebuilt["variables"])
        kept.append(rebuilt)
    group["sub_definitions"] = kept

"""Manual splitting of Stage 1 substituent fragments into hierarchical sub-R variables."""

from collections import defaultdict
from functools import lru_cache
from itertools import permutations, product
import re
from time import monotonic

from rdkit import Chem, rdBase
from rdkit.Chem import rdqueries

from markush.agents.ai_preview import checkpoint
from markush.chemistry import (
    ASSIGNMENT_TERM,
    LINKED_R_VALUE,
    core_site_labels,
    custom_variable_label,
    draft_attachment_atoms,
    draft_smiles_molecule,
    is_atom_variable,
    molecule,
    read_molfile_with_custom_labels,
)
from markush.formulas.names import group_name_issues, occupied_names, variable_locations
from markush.storage import uid
from markush.claims.upper_layering import UPPER_PORT, canonical, join_branch, normalized_fragment, option_values


# Bound actual search work, independently of the number of positions in a template.
MAX_TEMPLATE_STATES = 4096
_smiles_params = Chem.SmilesParserParams()
_smiles_params.removeHs = False


@lru_cache(maxsize=128)
def _hydrogen(port):
    return Chem.MolFromSmiles(f"[H][*:{port}]", _smiles_params)


class TemplateSearchLimit(ValueError):
    """No match may be selected from a truncated template search."""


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
    """Validate the parent attachment and derive child positions from the drawing."""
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
        drawn_names = [custom_variable_label(atom) or (f"R{port}" if port else None)
                       for port, atom in sub_candidates]
        return site, canonical(Chem.RemoveHs(editable)), len(sub_candidates), custom_names, drawn_names
    return site, canonical(Chem.RemoveHs(editable)), len(sub_candidates)


def rejoin_template(template_scaffold, branches):
    """Reassemble a normalized template scaffold and its sub-variable branches."""
    rebuilt = template_scaffold
    for port, branch in enumerate(branches, UPPER_PORT):
        if branch is not None and not branch.strip():
            return None
        piece = molecule(branch) if branch is not None else _hydrogen(port)
        if piece is None or [a.GetAtomMapNum() for a in piece.GetAtoms() if not a.GetAtomicNum()] != [port]:
            return None
        rebuilt = join_branch(molecule(rebuilt), piece)
        if not rebuilt:
            return None
    return rebuilt


def child_ownership_query(definition):
    """Keep each branch's provenance through zipping, including explicit terminal H."""
    combined = molecule(definition["scaffold"])
    for port, value in enumerate(definition["values"], UPPER_PORT):
        branch = Chem.Mol(_hydrogen(port)) if value["kind"] == "hydrogen" else molecule(value["value"])
        for atom in branch.GetAtoms():
            if atom.GetAtomicNum():
                atom.SetProp(ASSIGNMENT_TERM, value["name"])
        combined = Chem.CombineMols(combined, branch)
    with rdBase.BlockLogs():
        joined = Chem.molzip(combined)
        if joined is None or Chem.SanitizeMol(joined, catchErrors=True):
            return None
    return joined


def _rewrite_sub_definition(definition, endpoint, transform_values, scaffold_override=None):
    scaffold = scaffold_override if scaffold_override is not None else definition["scaffold"]
    replacements = {}
    options = {}
    for option in definition["options"]:
        before = tuple(option_values(option))
        values = transform_values(before)
        target = options.setdefault(values, {})
        changed = scaffold_override is not None or values != before
        if changed:
            try:
                text = rejoin_template(scaffold, values)
                full = molecule(text)
            except (ValueError, RuntimeError):
                full = None
            ports = draft_attachment_atoms(full) if full is not None else {}
            if ports.keys() != {1} or ports[1].GetDegree() != 1:
                raise ValueError("修改后的子 R 位结构无法拼成单一完整片段，请检查连接方向和键型。")
            ports[1].SetAtomMapNum(endpoint)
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


def replace_sub_definition_structure(group, definition, original, replacement):
    """Reconstruct edited values in their ancestor templates up to the complete R fragment."""
    by_id = {item["id"]: item for item in group.get("sub_definitions", ())}
    visited = set()

    def propagate(current, transform, scaffold=None):
        identifier = current["id"]
        if identifier in visited:
            raise ValueError("子变量定义存在循环，请核对父子关系。")
        visited.add(identifier)
        parent_id = current.get("parent_id")
        if not parent_id:
            return _rewrite_sub_definition(current, current["site"], transform, scaffold)
        parent = by_id.get(parent_id)
        index = current.get("parent_index")
        if (not parent or index is None or not 0 <= index < len(parent["variables"])
                or parent["site"] != current["site"]):
            raise ValueError("当前子变量的父定义或连接端点已失效，请刷新后核对。")
        replacements = _rewrite_sub_definition(current, UPPER_PORT + index, transform, scaffold)

        def update_parent(values):
            return tuple(replacements.get(value, value) if position == index else value
                         for position, value in enumerate(values))

        return propagate(parent, update_parent)

    if original == definition["figure"]:
        return propagate(definition, lambda values: values, replacement)
    return propagate(definition, lambda values: tuple(replacement if value == original else value for value in values))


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


def match_fragment_to_template(fragment_smiles, template_scaffold, sub_count, *, _compiled=None, require_unique=False):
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

    matches = frag.GetSubstructMatches(query, uniquify=False, useChirality=False, maxMatches=MAX_TEMPLATE_STATES + 1)
    if len(matches) > MAX_TEMPLATE_STATES:
        raise TemplateSearchLimit("模板匹配达到搜索上限，请缩小拆分范围。原片段已保留。")
    if not matches:
        return None

    sub_ports = list(range(UPPER_PORT, UPPER_PORT + sub_count))
    best = None
    budget = MAX_TEMPLATE_STATES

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
            # Assign only real bonds. Permuting identical hydrogen placeholders
            # would multiply the work by the factorial of their count.
            valid_here = []
            for indices in permutations(range(k_ports), len(ext)):
                budget -= 1
                if budget < 0:
                    raise TemplateSearchLimit("子位点分配达到搜索上限，请缩小拆分范围。原片段已保留。")
                perm = [None] * k_ports
                for index, bond in zip(indices, ext):
                    perm[index] = bond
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
            budget -= 1
            if budget < 0:
                raise TemplateSearchLimit("子位点组合达到搜索上限，请缩小拆分范围。原片段已保留。")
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
                if require_unique and best is not None and branches != best[1]:
                    return None
                rank = (tuple(b is None for b in branches), tuple(b or "" for b in branches))
                if best is None or rank < best[0]:
                    best = (rank, branches)

    return best[1] if best is not None else None


def named_sub_definition(group_name, site, scaffold, options, *, offset=0, definition_id=None,
                         display_mode="independent", custom_variables=None, parent_id=None, parent_index=None):
    drawn = molecule(scaffold)
    sub_count = len(option_values(options[0]))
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
    if parent_id is not None:
        result.update(parent_id=parent_id, parent_index=parent_index)
    return result


def site_fragments_in_group(group, site):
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


def sub_definition_sources(parent, index):
    """Collect each concrete child value and the original input IDs that use it."""
    sources = defaultdict(set)
    for option in parent["options"]:
        values = option_values(option)
        if index < len(values) and values[index]:
            sources[values[index]].update(identifier for fragment in option["fragments"]
                                          for identifier in fragment.get("input_ids", ()))
    return {value: sorted(ids) for value, ids in sources.items()}


def sub_definition_option_matches(definition, option, smiles):
    original = normalized_fragment(smiles)
    if original is None:
        return False
    try:
        return rejoin_template(definition["scaffold"], option_values(option)) == canonical(original)
    except (ValueError, RuntimeError, KeyError, IndexError, AttributeError):
        return False


@lru_cache(maxsize=4096)
def _child_status(smiles, scaffold, values):
    if not sub_definition_option_matches({"scaffold": scaffold}, {"values": values}, smiles):
        return "unresolved"
    try:
        unique = match_fragment_to_template(smiles, scaffold, len(values), require_unique=True)
    except (ValueError, RuntimeError, KeyError, IndexError, AttributeError):
        return "unresolved"
    return "ambiguous" if unique is None else "verified"


def sub_definition_status(definition, option, smiles):
    values = tuple(option_values(option))
    if len(values) != len(definition["variables"]):
        return "unresolved"
    expected = (UPPER_PORT + definition["parent_index"] if definition.get("parent_id")
                else definition["site"])
    parent = molecule(smiles)
    if parent is None or [a.GetAtomMapNum() for a in parent.GetAtoms() if not a.GetAtomicNum()] != [expected]:
        return "unresolved"
    return _child_status(smiles, definition["scaffold"], values)


def trace_sub_definitions(group, parts):
    chosen = {}
    names = core_site_labels(group["core"])
    for item in group.get("sub_definitions", ()):
        parent_id = item.get("parent_id")
        if parent_id:
            parent = chosen.get(parent_id)
            index = item["parent_index"]
            if not parent or index >= len(parent["values"]):
                continue
            value = parent["values"][index]
            alternatives = {value["value"]} if value["value"] else set()
            position = value["name"]
        else:
            alternatives = set(parts)
            position = names.get(item["site"], f"R{item['site']}")
        matches = {(fragment["smiles"], tuple(option_values(option))):
                   sub_definition_status(item, option, fragment["smiles"])
                   for option in item["options"] for fragment in option["fragments"]
                   if fragment["smiles"] in alternatives}
        if not matches:
            continue
        (smiles, values), status = next(iter(matches.items()))
        if len(matches) != 1:
            status = "ambiguous"
        if status != "verified":
            values = (None,) * len(item["variables"])
        chosen[item["id"]] = {"id": item["id"], "parent_id": parent_id, "variable": position,
                              "parent_index": item.get("parent_index"),
                              "status": status, "scaffold": item["scaffold"],
                              "fragment": smiles, "values": [
                                  {"name": name, "value": value,
                                   "kind": "unresolved" if status != "verified" else
                                           "hydrogen" if value is None else "fragment"}
                                  for name, value in zip(item["variables"], values, strict=True)
                              ]}
    return list(chosen.values())


def preview_fragment_split(rules, original_smiles, template_input, *, replacement_format="molfile",
                           group_name=None, display_mode="independent", parent_id=None,
                           require_unique=False, deadline=None, suggest_names=False):
    """Match a user-drawn fragment template against all observed fragments at the same R site."""
    site, scaffold, sub_count, custom_names, drawn_names = parse_fragment_template(
        original_smiles, template_input, replacement_format=replacement_format, return_labels=True,
    )
    target_group, parent, parent_index = None, None, None
    for group in rules["groups"]:
        if group_name and group["name"] != group_name:
            continue
        if parent_id:
            group = dict(group)
            prune_group_sub_definitions(group)
            parent = next((item for item in group.get("sub_definitions", ())
                           if item["id"] == parent_id and item.get("source") == "manual"), None)
            if not parent:
                continue
            matches = [(index, sources) for index in range(len(parent["variables"]))
                       if original_smiles in (sources := sub_definition_sources(parent, index))]
            if len(matches) != 1:
                raise ValueError("请从父定义中的一个明确子变量取值继续拆分。")
            (parent_index, site_frags), = matches
            site = parent["site"]
        else:
            site_frags = site_fragments_in_group(group, site)
        if original_smiles in site_frags:
            if not group_name and not parent_id and any(
                other is not group and original_smiles in site_fragments_in_group(other, site)
                for other in rules["groups"]
            ):
                raise ValueError("多个通式使用此片段，请指定要拆分的通式。")
            target_group = group
            break
    if target_group is None:
        raise ValueError("当前基础草稿中未找到该片段所属的通式系列。")

    all_at_site = [item for item in target_group.get("sub_definitions", ()) if item["site"] == site]
    if len(target_group.get("sub_definitions", ())) >= 40:
        raise ValueError("当前通式已有 40 条子 R 位定义，请先核对已有拆分。")
    existing = [item for item in all_at_site if item.get("parent_id") == parent_id
                and item.get("parent_index") == parent_index]
    already_covered = {
        frag["smiles"]
        for item in existing
        for opt in item["options"]
        for frag in opt["fragments"]
    }
    if original_smiles in already_covered:
        raise ValueError("该片段已被现有的子 R 位拆分覆盖，请先撤销对应拆分后再重新拆。")

    offset = sum(len(item["variables"]) for item in all_at_site)
    # Ketcher numbers on a split template designate temporary outlets, not
    # references to positions in the parent. Capture them before normalization.
    taken = occupied_names(target_group)
    reserved = taken.union(filter(None, custom_names))
    changes = {}
    for index, name in enumerate(drawn_names):
        if custom_names[index] and not (suggest_names and name in taken):
            # Leave explicit, non-conflicting labels alone. Clients without a
            # confirmation step keep the strict validation of explicit names.
            continue
        number = offset + index
        suggested = sub_variable_name(site, number)
        default = suggested
        while suggested in reserved:
            number += 1
            suggested = sub_variable_name(site, number)
        reserved.add(suggested)
        if suggested != default or custom_names[index]:
            custom_names[index] = suggested
        if name in taken or default in taken:
            conflict = name if name in taken else default
            if conflict in changes:
                raise ValueError(f"新位置的变量名 {conflict} 重复，请分别命名后再预览。")
            changes[conflict] = suggested

    template_mol = molecule(scaffold)
    compiled = _build_template_query(template_mol, sub_count)

    grouped = defaultdict(list)
    matched_fragments = []
    limited = []
    for smiles, input_ids in site_frags.items():
        if deadline is not None:
            checkpoint()
            if monotonic() >= deadline:
                raise TimeoutError
        if smiles in already_covered:
            continue
        try:
            branches = match_fragment_to_template(smiles, scaffold, sub_count, _compiled=compiled,
                                                  require_unique=require_unique or parent_id is not None)
        except TemplateSearchLimit as error:
            if smiles == original_smiles:
                raise
            limited.append({"smiles": smiles, "input_ids": input_ids, "reason": str(error)})
            continue
        if branches is None:
            continue
        grouped[branches].append({"smiles": smiles, "input_ids": input_ids})
        matched_fragments.append({"smiles": smiles, "values": list(branches), "input_ids": input_ids})

    if not matched_fragments:
        raise ValueError("当前模板未能回拼匹配该位点的任何片段，请检查保留的骨架、立体构型或连接键型。")
    if not any(row["smiles"] == original_smiles for row in matched_fragments):
        if parent_id:
            raise ValueError("所选取值未得到唯一的可回拼拆分，请核对骨架和子位点位置。")
        raise ValueError("当前模板未能回拼匹配你正在编辑的原片段，请检查是否在原片段上改动了骨架原子或键型。")
    if parent_id and not any(any(row["values"]) for row in matched_fragments if row["smiles"] == original_smiles):
        raise ValueError("请从所选子变量取值中拆出实际片段。")

    options = []
    for branches in sorted(grouped, key=lambda item: (any(item), tuple(b or "" for b in item))):
        if sub_count == 1:
            options.append({"value": branches[0], "fragments": grouped[branches]})
        else:
            options.append({"values": list(branches), "fragments": grouped[branches]})

    definition = named_sub_definition(
        target_group["name"], site, scaffold, options,
        offset=offset, display_mode="paired" if parent_id else display_mode, custom_variables=custom_names,
        parent_id=parent_id, parent_index=parent_index,
    )
    variables = definition["variables"]
    proposed = {**target_group, "sub_definitions": [*target_group.get("sub_definitions", ()), definition]}
    if conflict := next(group_name_issues(proposed), None):
        raise ValueError(conflict["reason"])
    site_name = parent["variables"][parent_index] if parent else core_site_labels(target_group["core"]).get(site, f"R{site}")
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
    conflicts = []
    if changes:
        existing = dict(variable_locations(target_group))
        proposed_positions = dict(variable_locations({"core": target_group["core"], "sub_definitions": [definition]}))
        conflicts = [{"name": name, "suggestion": suggestion, "previous": existing.get(name),
                      "proposed": proposed_positions[suggestion]} for name, suggestion in changes.items()]
    return {
        "group": target_group["name"],
        "site": site,
        "site_label": site_name,
        "name_conflicts": conflicts,
        "definition": definition,
        "variables": variables,
        "figure": definition["figure"],
        "per_variable_values": per_variable_values,
        "matched_fragments": matched_fragments,
        "limited_fragments": limited,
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
    by_id = {}
    offsets = defaultdict(int)
    for item in definitions:
        site = item["site"]
        if site not in valid_sites:
            continue
        parent_id = item.get("parent_id")
        parent_index = item.get("parent_index")
        if parent_id:
            parent = by_id.get(parent_id)
            if not parent or parent_index is None or parent_index >= len(parent["variables"]):
                continue
            present = sub_definition_sources(parent, parent_index)
        else:
            present = site_fragments_in_group(group, site)
        updated_options = []
        for option in item["options"]:
            remaining_frags = [
                {"smiles": frag["smiles"], "input_ids": present[frag["smiles"]]}
                for frag in option["fragments"]
                if frag["smiles"] in present
                and (not parent_id or sub_definition_option_matches(item, option, frag["smiles"]))
            ]
            if remaining_frags:
                updated_options.append({**option, "fragments": remaining_frags})
        if not updated_options:
            continue
        # Older drafts may store an alias only in the figure and variables.
        # Recognize the whole default sequence from sub_variable_name, since
        # removing a sibling shifts offsets (R2c may now become R2a).
        custom = item.get("custom_variables") or [
            None if re.fullmatch(rf"R{site}(?:[a-z]|a[1-9]\d*)", name) else name
            for name in item["variables"]
        ]
        rebuilt = named_sub_definition(
            group["name"], site, item["scaffold"], updated_options,
            offset=offsets[site], definition_id=item.get("id"),
            display_mode=item.get("display_mode", "independent"),
            custom_variables=custom,
            parent_id=parent_id, parent_index=parent_index,
        )
        offsets[site] += len(rebuilt["variables"])
        kept.append(rebuilt)
        by_id[rebuilt["id"]] = rebuilt
    group["sub_definitions"] = kept

"""Reconstruct and verify molecules, including stereo and port direction."""
import json
from collections import Counter, defaultdict
from .term_semantics import (
    CH_SITE, ChemicalExclusion, ReconstructionUncertain, absent_site, remove_vacant, validate_ch_sites,
)
from rdkit import Chem, rdBase
from .chem_input import molecule, identity
from .chem_sites import (
    ATOM_VALUES, ELEMENT_VALUES, ATOM_VARIABLE, LINKED_R_VALUE, atom_variable_positions,
    is_atom_variable, set_x1_element, validate_core_components, labels, attachment_bond_types,
    chain_length_sites,
)
from .chem_links import (
    linked_r_layout, split_linked_r_values, linked_r_outer_bonds, direct_bond_type,
    validate_linked_r_values, cut_linked_r_sites, cut_form,
)


def rebuild(core_text, fragments, *, x1=False, x_sites=0, atom_choices=None, input_key=None, evidence=None):
    result = rebuild_molecule(core_text, fragments, x1=x1, x_sites=x_sites, atom_choices=atom_choices,
                              input_key=input_key, evidence=evidence)
    try:
        return identity(result)
    except RuntimeError as exc:
        raise ReconstructionUncertain("回拼后的结构标识未能核算，请复核连接原子、键型或化合价。") from exc


ASSIGNMENT_TERM = "_markush_assignment_term"
DIRECT_ASSIGNMENT_TERMS = "_markush_direct_assignment_terms"


def zip_direct_fragments(combined, direct_links, *, trace):
    """Resolve connected runs of zero-atom linkers to one bond per run."""
    neighbors = defaultdict(list)
    orders = {}
    for p1, p2, term, order in direct_links:
        if p1 == p2:
            raise ValueError("单键直接连接需要两个不同的端点。")
        neighbors[p1].append((p2, term))
        neighbors[p2].append((p1, term))
        orders[term] = order
    anchors_by_port = defaultdict(list)
    for atom in combined.GetAtoms():
        if not atom.GetAtomicNum() and atom.GetAtomMapNum() in neighbors:
            anchors_by_port[atom.GetAtomMapNum()].append(atom)
    remaining = set(neighbors)
    linked_atoms = {}
    while remaining:
        start = min(remaining)
        stack = [start]
        anchors = []
        terms = set()
        while stack:
            port = stack.pop()
            if port not in remaining:
                continue
            remaining.remove(port)
            if len(neighbors[port]) + len(anchors_by_port[port]) != 2:
                raise ValueError("单键直接连接缺少对应的骨架端点。")
            anchors.extend(anchors_by_port[port])
            for target, term in neighbors[port]:
                stack.append(target)
                terms.add(term)
        if len(anchors) != 2 or any(atom.GetDegree() != 1 for atom in anchors):
            raise ValueError("省略的连接段须有两个外部端点。")
        if any(atom.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE for atom in anchors):
            raise ValueError("省略的连接段两侧须以单键衔接。")
        if len(terms) > 1 and any(orders[term] != Chem.BondType.SINGLE for term in terms):
            raise ValueError("可变键不能和其他省略的连接段共用同一个位置。")
        order = orders[next(iter(terms))]
        ends = [atom.GetNeighbors()[0] for atom in anchors]
        pair = tuple(sorted(atom.GetIdx() for atom in ends))
        if pair[0] == pair[1]:
            raise ValueError("单键直接连接不能回到同一个原子。")
        if (pair in linked_atoms or combined.GetBondBetweenAtoms(*pair) is not None
                or any(not atom.GetAtomicNum() for atom in ends)):
            raise ValueError("单键直接连接须对应唯一的实际原子连接。")
        linked_atoms[pair] = sorted(terms)
        for anchor, end in zip(anchors, ends, strict=True):
            anchor.SetAtomMapNum(start)
            if order != Chem.BondType.SINGLE:
                anchor.GetBonds()[0].SetBondType(order)
            if trace:
                end.SetIntProp("_direct_link_index", end.GetIdx())

    result = Chem.molzip(combined)
    if trace:
        mapped = {atom.GetIntProp("_direct_link_index"): atom.GetIdx()
                  for atom in result.GetAtoms() if atom.HasProp("_direct_link_index")}
        for (first, second), terms in linked_atoms.items():
            bond = result.GetBondBetweenAtoms(mapped[first], mapped[second])
            bond.SetProp(DIRECT_ASSIGNMENT_TERMS, json.dumps(terms))
    return result


class ChainDomainError(ChemicalExclusion):
    """A structurally connectable value violates a declared carbon chain."""


def validate_chain_terms(core, fragments):
    chains = chain_length_sites(core)
    if not chains:
        return
    for part in fragments:
        if is_atom_variable(part):
            continue
        linked = LINKED_R_VALUE.fullmatch(part)
        value = molecule(linked[2] if linked else part)
        if value is None:
            continue  # The port/structure validator reports malformed terms.
        ports = [a.GetAtomMapNum() for a in value.GetAtoms() if not a.GetAtomicNum()]
        sites = {int(linked[1][1:])} if linked else set(ports)
        for site in sites.intersection(chains):
            low, high, degree = chains[site]
            n = value.GetNumHeavyAtoms()
            single = all(b.GetBondType() == Chem.BondType.SINGLE for b in value.GetBonds())
            linear = all(a.GetDegree() <= 2 and not a.GetFormalCharge() and not a.GetNumRadicalElectrons()
                         for a in value.GetAtoms())
            if n:
                valid = all(a.GetAtomicNum() in (0, 6) for a in value.GetAtoms()) and not value.GetRingInfo().NumRings()
            else:
                valid = (value.GetNumAtoms() == 2 and value.GetNumBonds() == 1 and
                         (degree == 2 or any(a.GetAtomicNum() == 1 and not a.GetIsotope() for a in value.GetAtoms())))
            if not (valid and single and linear and len(ports) == degree and low <= n <= high):
                raise ChainDomainError(f"R{site} 的取值不符合 C{low}-C{high} 直链碳链及连接端要求。")


def rebuild_molecule(core_text, fragments, *, x1=False, x_sites=0, atom_choices=None, trace=False,
                     input_key=None, evidence=None, trace_ports=False):
    retain = bool(input_key and "@" in input_key)
    trace = trace or retain
    core = molecule(core_text)
    if not core:
        raise ValueError("无法解析骨架。")
    if trace:
        # Atom indices can change when vacant ports disappear or a linked
        # fragment is zipped back. Keep provenance only on the in-memory trace.
        for atom in core.GetAtoms():
            if atom.GetAtomicNum():
                atom.SetIntProp("_lock_source_index", atom.GetIdx())
    validate_core_components(core)
    validate_chain_terms(core, fragments)
    values, fragments = split_linked_r_values(fragments)
    layout = linked_r_layout(core) if values else {}
    count = x_sites or int(x1)
    ch_sites = set()
    source = core
    if count:
        positions = atom_variable_positions(core, count, atom_choices=atom_choices)
        if layout:
            # Assign the same Kekulé form as the ports *before* changing X maps
            # or elements. Re-kekulizing after substitution can reverse a cut.
            core = cut_form(core)
            positions = {n: core.GetAtomWithIdx(a.GetIdx()) for n, a in positions.items()}
        chosen = {}
        substituents = []
        for part in fragments:
            if match := ATOM_VARIABLE.fullmatch(part):
                site, value = match.groups()
                number = int(site)
                allowed = atom_choices.get(f"X{number}", []) if atom_choices is not None else ATOM_VALUES
                if site != str(number) or number not in positions or number in chosen or value not in allowed:
                    raise ValueError(f"X{site} 重复、未定义或取值超出该位的元素选项。")
                chosen[number] = value
            else:
                substituents.append(part)
        for number, atom in positions.items():
            if number not in chosen:
                raise ValueError(f"整组组合缺少 X{number} 的取值。")
            atom.SetAtomMapNum(0)
            set_x1_element(atom, ELEMENT_VALUES[chosen[number]])
            if source is not core:
                # Validate missing substituents against the still aromatic,
                # substituted structure, before the ring is opened.
                original = source.GetAtomWithIdx(atom.GetIdx())
                original.SetAtomMapNum(0)
                set_x1_element(original, ELEMENT_VALUES[chosen[number]])
            if chosen[number] == "CH":
                atom.SetIntProp(CH_SITE, number)
                ch_sites.add(number)
            if trace:
                atom.SetProp(ASSIGNMENT_TERM, f"X{number}={chosen[number]}")
        fragments = substituents
    elif atom_choices:
        raise ValueError("原子选项缺少对应的 X 位。")
    vacant, connected = [], []
    for text in fragments:
        if number := absent_site(text):
            vacant.append(number)
        else:
            connected.append(text)
    linked_fragments = {}
    internal_ports = Counter()
    if values:
        outer = linked_r_outer_bonds(core, layout)
        linked_fragments = validate_linked_r_values(layout, values, outer)
        if set(vacant) - outer.keys():
            raise ValueError("缺省连接只能指定原通式中的普通末端 R 位。")
        internal_ports.update(entry["port"] for ports in layout.values() for entry in ports if entry["atom_index"] is None)
        core = cut_linked_r_sites(core, layout, vacant=vacant, atom_choices=atom_choices,
                                  vacancy_source=source)
    else:
        core = remove_vacant(core, vacant, atom_choices)
    fragments = connected
    required = labels(core, core=True)
    if any(count != 1 for count in required.values()):
        raise ValueError("骨架 R 位编号必须唯一。")
    required.update(internal_ports)
    observed = Counter()
    bond_types = attachment_bond_types(core)
    combined = core
    pieces = [(text, molecule(text)) for text in fragments]
    pieces.extend((f"{site}={values[site]}", fragment) for site, fragment in linked_fragments.items())
    direct_links = []
    for term, mol in pieces:
        if not mol or len(Chem.GetMolFrags(mol)) != 1:
            raise ValueError("每个取代基需为一个有效的连接结构。")
        frag_labels = labels(mol)
        if not frag_labels:
            raise ValueError("取代基缺少连接编号。")
        direct = direct_bond_type(mol)
        if direct in (Chem.BondType.DOUBLE, Chem.BondType.TRIPLE) and LINKED_R_VALUE.fullmatch(term):
            # validate_linked_r_values has checked both anchor atoms and port IDs.
            observed.update(frag_labels)
            direct_links.append((*(a.GetAtomMapNum() for a in mol.GetAtoms()), term, direct))
            continue
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() in bond_types:
                number = atom.GetAtomMapNum()
                if atom.GetBonds()[0].GetBondType() != bond_types[number]:
                    raise ChemicalExclusion(f"R{number} 的连接键型不一致。")
        observed.update(frag_labels)
        if direct == Chem.BondType.SINGLE:
            ports = tuple(a.GetAtomMapNum() for a in mol.GetAtoms())
            direct_links.append((*ports, term, direct))
        else:
            if trace:
                for atom in mol.GetAtoms():
                    if atom.GetAtomicNum():
                        atom.SetProp(ASSIGNMENT_TERM, term)
                        if trace_ports:
                            atom.SetProp("_fragment_ports", json.dumps(
                                [a.GetAtomMapNum() for a in atom.GetNeighbors() if not a.GetAtomicNum()]))
            combined = Chem.CombineMols(combined, mol)
    if observed != required:
        mismatches = {site for site in required.keys() | observed.keys() if required[site] != observed[site]}
        names = "、".join(f"R{site}" for site in sorted(mismatches))
        if mismatches == required.keys() - observed.keys():
            raise ValueError(f"当前组合缺少 {names} 的取代基定义，请在整组组合中补充后重新核算。")
        if mismatches == observed.keys() - required.keys():
            raise ValueError(f"片段包含 {names}，请补充这些变量与通式的连接定义。")
        raise ValueError(f"连接标签不匹配：{names}")
    try:
        with rdBase.BlockLogs():
            if direct_links:
                result = zip_direct_fragments(combined, direct_links, trace=trace)
            else:
                has_dummies = any(a.GetAtomicNum() == 0 for a in combined.GetAtoms())
                result = Chem.molzip(combined) if has_dummies else combined
            try:
                Chem.SanitizeMol(result)
            except (Chem.AtomValenceException, Chem.KekulizeException, Chem.AtomKekulizeException) as exc:
                raise ChemicalExclusion("该取值组合的化合价或芳香环键型不成立。") from exc
        if len(Chem.GetMolFrags(result)) != 1 or any(a.GetAtomicNum() == 0 for a in result.GetAtoms()):
            raise ValueError("回拼残留未连接的片段。")
        validate_ch_sites(result, ch_sites)
        if retain:
            from .input_chirality import retain_input_centers
            return retain_input_centers(result, molecule(core_text), input_key, evidence)
        return result
    except RuntimeError as exc:
        raise ReconstructionUncertain("回拼未能核完，请复核连接原子、键型或化合价。") from exc

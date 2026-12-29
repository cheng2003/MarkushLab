"""Joint placement of standalone bridges, connected variable networks and ordinary ports."""

from collections import defaultdict
from itertools import permutations, product
from functools import lru_cache
from math import prod
import time

from rdkit import Chem, rdBase

from markush.chemistry import (
    draft_smiles_molecule, chain_length_sites, validate_chain_terms,
    linked_r_layout,
    linked_r_outer_bonds,
    molecule,
    rebuild,
    serialize_draft_mol,
)
from markush.revisions.mutations import combo_key
from markush.chem.term_semantics import CandidateSearchLimit, ChemicalExclusion
from markush.chem.links import LinkedValueMismatch, validate_linked_r_values
from .linked_topology import variable_networks
from markush.formulas.network_check import priority_sites, search_order


MAX_SUBSTRUCT_MATCHES = 1024
MAX_SCAFFOLD_PLACEMENTS = 256
MAX_PORT_STATES = 256
MAX_MOLECULE_SECONDS = 2.0
MAX_PENDING_CANDIDATES = 8


def _pending_candidates(solutions):
    """Keep a bounded sample of complete candidates, separate from identified fragments."""
    candidates = [solutions[key] for key in sorted(solutions)[:MAX_PENDING_CANDIDATES]]
    return {"candidate_groups": candidates, "candidates_truncated": len(solutions) > MAX_PENDING_CANDIDATES}

_BOND_ENUM = {
    "SINGLE": Chem.BondType.SINGLE,
    "DOUBLE": Chem.BondType.DOUBLE,
    "TRIPLE": Chem.BondType.TRIPLE,
}
_DIRECT_SYMBOL = {
    "SINGLE": "",
    "DOUBLE": "=",
    "TRIPLE": "#",
}


class _SearchLimited(Exception):
    """Raised when matching or port assignment exceeds the per-molecule budget."""


def _bond_key(u, v):
    return (u, v) if u < v else (v, u)


def _bond_matches(mol_bt, is_arom, req_bt):
    if not is_arom:
        return mol_bt == req_bt
    return req_bt in ("SINGLE", "DOUBLE")


def _prepare_core(core, layout=None):
    """Extract scaffold components, port definitions, and direct-bond eligibility."""
    if layout is None:
        layout = linked_r_layout(core)
    networks = variable_networks(layout, reverse=search_order.get() == "rings")
    if not networks:
        raise ValueError("没有可识别的多端变量。")

    outer = linked_r_outer_bonds(core, layout)
    core_to_bare = {}
    for atom in core.GetAtoms():
        if atom.GetAtomicNum():
            core_to_bare[atom.GetIdx()] = len(core_to_bare)

    linked_sites = {}
    anchor_ports = defaultdict(list)
    lengths = chain_length_sites(core)
    hydrogen_roots = set()
    for network in networks:
        site, ports = network.root, network.attachments
        # The whole path can vanish only at an explicitly optional chain.
        # Its split and all repeat domains are still checked by expand().
        if (len(ports) == 1 and network.graph.edges and ports[0]["bond_type"] == "SINGLE"
                and all(lengths.get(int(edge.near_site[1:]), (1,))[0] == 0
                        and edge.bond_type == "SINGLE" for edge in network.graph.edges)):
            hydrogen_roots.add(site)
        entries = []
        for entry in ports:
            anchor = core_to_bare[entry["atom_index"]]
            port_spec = (anchor, entry["port"], entry["bond_type"])
            entries.append(port_spec)
            anchor_ports[anchor].append((site, entry["port"], entry["bond_type"]))
        linked_sites[site] = tuple(entries)

    ordinary_by_anchor = defaultdict(list)
    ordinary_ports = []
    for atom in core.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.GetDegree() == 1:
            port = atom.GetAtomMapNum()
            if port in outer:
                anchor = core_to_bare[atom.GetNeighbors()[0].GetIdx()]
                bt = outer[port]
                ordinary_by_anchor[anchor].append((port, bt))
                ordinary_ports.append((anchor, port, bt))
                anchor_ports[anchor].append((None, port, bt))

    rw = Chem.RWMol(core)
    for index in reversed(range(core.GetNumAtoms())):
        if core.GetAtomWithIdx(index).GetAtomicNum() == 0:
            rw.RemoveAtom(index)
    for anchor in anchor_ports:
        atom = rw.GetAtomWithIdx(anchor)
        atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
        atom.SetNumExplicitHs(0)
    bare = rw.GetMol()
    bare.UpdatePropertyCache(strict=False)
    Chem.FastFindRings(bare)

    bare_bonds = {
        _bond_key(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()): bond.GetBondType()
        for bond in bare.GetBonds()
    }

    direct_eligible = defaultdict(list)
    for site, ports in linked_sites.items():
        if len(ports) == 2 and ports[0][2] == "SINGLE" and ports[1][2] == "SINGLE":
            pair = _bond_key(ports[0][0], ports[1][0])
            if pair[0] != pair[1] and pair not in bare_bonds:
                direct_eligible[pair].append(site)

    comp_maps = []
    comp_mols = Chem.GetMolFrags(bare, asMols=True, sanitizeFrags=False, fragsMolAtomMapping=comp_maps)
    components = []
    for comp_mol, atom_map in zip(comp_mols, comp_maps, strict=True):
        comp_mol.UpdatePropertyCache(strict=False)
        Chem.FastFindRings(comp_mol)
        local_of = {bare_idx: local_idx for local_idx, bare_idx in enumerate(atom_map)}
        comp_anchors = [local_idx for local_idx, bare_idx in enumerate(atom_map) if bare_idx in anchor_ports]
        comp_non_anchors = [
            (local_idx, comp_mol.GetAtomWithIdx(local_idx).GetDegree())
            for local_idx, bare_idx in enumerate(atom_map)
            if bare_idx not in anchor_ports
        ]
        comp_atom_props = [
            (atom.GetFormalCharge(), atom.GetIsotope())
            for atom in comp_mol.GetAtoms()
        ]
        comp_bond_set = {
            _bond_key(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx())
            for bond in comp_mol.GetBonds()
        }
        comp_direct_pairs = {
            _bond_key(local_of[u], local_of[v])
            for (u, v) in direct_eligible
            if u in local_of and v in local_of
        }
        comp_anchor_limits = [
            (local_idx, len(anchor_ports[bare_idx]), comp_mol.GetAtomWithIdx(local_idx).GetDegree())
            for local_idx, bare_idx in enumerate(atom_map)
            if bare_idx in anchor_ports
        ]
        components.append({
            "mol": comp_mol,
            "atom_map": tuple(atom_map),
            "anchors": tuple(comp_anchors),
            "non_anchors": tuple(comp_non_anchors),
            "atom_props": tuple(comp_atom_props),
            "bonds": comp_bond_set,
            "direct_pairs": comp_direct_pairs,
            "anchor_limits": tuple(comp_anchor_limits),
        })

    return {
        "expand": _network_expander(networks, layout, outer, core),
        "bare": bare,
        "bare_bonds": bare_bonds,
        "components": components,
        "linked_sites": linked_sites,
        "hydrogen_roots": hydrogen_roots,
        "ordinary_by_anchor": dict(ordinary_by_anchor),
        "ordinary_ports": tuple(ordinary_ports),
        "anchor_ports": dict(anchor_ports),
        "direct_eligible": dict(direct_eligible),
    }


def _network_expander(networks, layout, outer, core):
    """Split an exterior component only after locating all its scaffold anchors together."""
    from .linked_graph import graph_candidates
    from .linked_solver import chain_sites

    lengths = chain_length_sites(core)
    zero = {f"R{i}": degree for i, (low, _, degree) in lengths.items() if not low}
    grouped = {n.root:n for n in networks if n.graph.edges}
    if not grouped:
        return None

    @lru_cache(maxsize=512)
    def options(site, value):
        graph = grouped[site].graph
        sites = chain_sites(graph.edges)
        local = {k: layout[k] for k in sites}
        start = (value, *("" for _ in graph.edges))
        for terminal in (False, True):
            cuts, _ = graph_candidates(start, graph, terminal_hydrogen=terminal, open_cycle=bool(graph.closures),
                                       zero_sites=zero)
            accepted = []
            for cut in cuts:
                parts = dict(zip(sites, cut, strict=True))
                try:
                    validate_linked_r_values(local, parts, outer)
                    terms = tuple(f"{k}={v}" for k,v in parts.items())
                    if lengths:
                        validate_chain_terms(core, terms)
                except (LinkedValueMismatch, ChemicalExclusion):
                    continue
                accepted.append(terms)
            if accepted:
                return tuple(accepted)
        return ()

    def expand(terms):
        pools, rest = [], []
        for term in terms:
            key, _, value = term.partition("=")
            if key not in grouped:
                rest.append(term)
                continue
            pools.append(options(key, value))
        if len(pools) != len(grouped) or not all(pools):
            return
        if prod(map(len, pools)) > MAX_PORT_STATES:
            raise _SearchLimited()
        for combination in product(*pools):
            yield sorted([*rest, *(term for segment in combination for term in segment)])
    return expand


def _find_placements(mol, spec, deadline):
    """Find valid full scaffold placements across all bare components."""
    per_component = []
    limited = False

    for comp in spec["components"]:
        if time.monotonic() >= deadline:
            raise _SearchLimited()
        raw_matches = mol.GetSubstructMatches(
            comp["mol"], uniquify=False, useChirality=True, maxMatches=MAX_SUBSTRUCT_MATCHES
        )
        if len(raw_matches) >= MAX_SUBSTRUCT_MATCHES:
            limited = True
        dedup = {}
        for match in raw_matches:
            if time.monotonic() >= deadline:
                raise _SearchLimited()
            if any(
                (mol.GetAtomWithIdx(m_idx).GetFormalCharge(), mol.GetAtomWithIdx(m_idx).GetIsotope()) != prop
                for m_idx, prop in zip(match, comp["atom_props"], strict=True)
            ):
                continue
            if any(mol.GetAtomWithIdx(match[l_idx]).GetDegree() != deg for l_idx, deg in comp["non_anchors"]):
                continue
            if any(
                mol.GetAtomWithIdx(match[l_idx]).GetDegree() > base_deg + max_ports
                for l_idx, max_ports, base_deg in comp["anchor_limits"]
            ):
                continue
            # Check extra internal bonds inside this component.
            local_of_mol = {m_idx: l_idx for l_idx, m_idx in enumerate(match)}
            extra_ok = True
            for l_idx, m_idx in enumerate(match):
                for bond in mol.GetAtomWithIdx(m_idx).GetBonds():
                    other = bond.GetOtherAtomIdx(m_idx)
                    other_l = local_of_mol.get(other)
                    if other_l is not None and other_l > l_idx:
                        pair = (l_idx, other_l)
                        if pair not in comp["bonds"] and pair not in comp["direct_pairs"]:
                            extra_ok = False
                            break
                if not extra_ok:
                    break
            if not extra_ok:
                continue
            key = (frozenset(match), tuple(match[l_idx] for l_idx in comp["anchors"]))
            if key not in dedup:
                dedup[key] = match
        if not dedup:
            return [], limited
        per_component.append((comp["atom_map"], list(dedup.values())))

    if search_order.get():
        per_component.sort(key=lambda item: (len(item[1]), -len(item[0])))
    # Combine disjoint component placements into full `order` tuples.
    n_bare = spec["bare"].GetNumAtoms()
    placements = []
    used_atoms = set()
    chosen = [None] * len(per_component)

    def combine(idx):
        nonlocal limited
        if time.monotonic() >= deadline:
            raise _SearchLimited()
        if idx == len(per_component):
            order = [0] * n_bare
            for (atom_map, _), match in zip(per_component, chosen, strict=True):
                for bare_idx, mol_idx in zip(atom_map, match, strict=True):
                    order[bare_idx] = mol_idx
            placements.append(tuple(order))
            if len(placements) >= MAX_SCAFFOLD_PLACEMENTS:
                limited = True
                return True
            return False
        _, matches = per_component[idx]
        for match in matches:
            if any(m_idx in used_atoms for m_idx in match):
                continue
            used_atoms.update(match)
            chosen[idx] = match
            stop = combine(idx + 1)
            used_atoms.difference_update(match)
            if stop:
                return True
        return False

    combine(0)
    return placements, limited


def _exterior_components(mol, matched):
    outside = set(range(mol.GetNumAtoms())) - matched
    comp_of = {}
    comp_atoms = []
    while outside:
        start = min(outside)
        outside.remove(start)
        stack = [start]
        atoms = [start]
        comp_id = len(comp_atoms)
        comp_of[start] = comp_id
        while stack:
            current = stack.pop()
            for neighbor in mol.GetAtomWithIdx(current).GetNeighbors():
                nb_idx = neighbor.GetIdx()
                if nb_idx in outside:
                    outside.remove(nb_idx)
                    comp_of[nb_idx] = comp_id
                    atoms.append(nb_idx)
                    stack.append(nb_idx)
        comp_atoms.append(frozenset(atoms))
    return comp_of, comp_atoms


def _cut_and_extract(mol, matched, cut_list, comp_owner, comp_atoms):
    """Cut `mol` along `cut_list` and return extracted fragments + multi-port ownership."""
    if not cut_list:
        return [], {}
    bond_indices = [item[0] for item in cut_list]
    dummy_labels = [(item[1], item[1]) for item in cut_list]
    has_arom = any(item[3] for item in cut_list)

    with rdBase.BlockLogs():
        if has_arom:
            working = Chem.Mol(mol)
            for bond_idx, _, req_bt, is_arom in cut_list:
                if is_arom:
                    bond = working.GetBondWithIdx(bond_idx)
                    bond.SetBondType(_BOND_ENUM[req_bt])
                    bond.SetIsAromatic(False)
            try:
                Chem.Kekulize(working, clearAromaticFlags=True)
            except (Chem.AtomValenceException, Chem.KekulizeException, Chem.AtomKekulizeException):
                return None, None
            cut = Chem.FragmentOnBonds(working, bond_indices, dummyLabels=dummy_labels)
        else:
            cut = Chem.FragmentOnBonds(mol, bond_indices, dummyLabels=dummy_labels)
        frags_map = []
        pieces = Chem.GetMolFrags(cut, asMols=True, sanitizeFrags=False, fragsMolAtomMapping=frags_map)

    n_orig = mol.GetNumAtoms()
    atom_to_comp = {atom_idx: comp_id for comp_id, atoms in enumerate(comp_atoms) for atom_idx in atoms}
    comp_cut_bonds = defaultdict(set)
    for bond_idx, _, _, _ in cut_list:
        bond = mol.GetBondWithIdx(bond_idx)
        u, v = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        out_atom = v if u in matched else u
        comp_cut_bonds[atom_to_comp[out_atom]].add(bond_idx)

    terms = []
    ownership = {}
    for piece, atom_indices in zip(pieces, frags_map, strict=True):
        orig_atoms = [idx for idx in atom_indices if idx < n_orig]
        if not orig_atoms or matched.intersection(orig_atoms):
            continue
        for atom in piece.GetAtoms():
            if atom.GetAtomicNum() == 0:
                atom.SetAtomMapNum(atom.GetIsotope())
                atom.SetIsotope(0)
        with rdBase.BlockLogs():
            if Chem.SanitizeMol(piece, catchErrors=True):
                return None, None
        smiles = Chem.MolToSmiles(piece, isomericSmiles=True)
        comp_id = atom_to_comp[orig_atoms[0]]
        owner = comp_owner.get(comp_id)
        if owner is not None:
            terms.append(f"{owner}={smiles}")
            c_atoms = comp_atoms[comp_id]
            c_bonds = set(comp_cut_bonds[comp_id])
            for a_idx in c_atoms:
                for b in mol.GetAtomWithIdx(a_idx).GetBonds():
                    if b.GetOtherAtomIdx(a_idx) in c_atoms:
                        c_bonds.add(b.GetIdx())
            ownership[owner] = (c_atoms, frozenset(c_bonds))
        else:
            terms.append(smiles)
    return terms, ownership


def _partial_ordinary_fragments(mol, order, spec):
    """Recover unambiguous ordinary-site fragments when a multi-port site fails."""
    matched = set(order)
    mol_to_bare = {m_idx: b_idx for b_idx, m_idx in enumerate(order)}
    comp_of, comp_atoms = _exterior_components(mol, matched)

    comp_anchors = defaultdict(list)
    anchor_ext = defaultdict(list)
    for b_idx, m_idx in enumerate(order):
        for bond in mol.GetAtomWithIdx(m_idx).GetBonds():
            other = bond.GetOtherAtomIdx(m_idx)
            if other not in matched:
                comp_id = comp_of[other]
                info = (b_idx, bond.GetIdx(), str(bond.GetBondType()), bond.GetIsAromatic(), comp_id)
                comp_anchors[comp_id].append(info)
                anchor_ext[b_idx].append(info)

    linked_anchors = {a for ports in spec["linked_sites"].values() for a, _, _ in ports}
    recognized = []
    cut_list = []
    for b_idx, ports in spec["ordinary_by_anchor"].items():
        if b_idx in linked_anchors or len(ports) != 1:
            continue
        port, req_bt = ports[0]
        ext = anchor_ext.get(b_idx, [])
        if not ext:
            if req_bt == "SINGLE":
                recognized.append(f"[H][*:{port}]")
            continue
        if len(ext) != 1:
            continue
        _, bond_idx, mol_bt, is_arom, comp_id = ext[0]
        if len(comp_anchors[comp_id]) != 1 or not _bond_matches(mol_bt, is_arom, req_bt):
            continue
        cut_list.append((bond_idx, port, req_bt, is_arom))

    if cut_list:
        extracted, _ = _cut_and_extract(mol, matched, cut_list, {}, comp_atoms)
        if extracted:
            recognized.extend(extracted)
    return sorted(recognized)


def _solve_placement(mol, row_key, verify, order, spec, deadline, budget, *, search=None, key=None):
    """Enumerate verified port assignments for one scaffold placement."""
    matched = set(order)
    mol_to_bare = {m_idx: b_idx for b_idx, m_idx in enumerate(order)}

    internal_extra = []
    ext_bonds = []
    comp_of, comp_atoms = _exterior_components(mol, matched)

    for b_idx, m_idx in enumerate(order):
        for bond in mol.GetAtomWithIdx(m_idx).GetBonds():
            other = bond.GetOtherAtomIdx(m_idx)
            other_b = mol_to_bare.get(other)
            if other_b is not None:
                if other_b > b_idx:
                    pair = (b_idx, other_b)
                    if pair not in spec["bare_bonds"]:
                        if pair not in spec["direct_eligible"]:
                            return []
                        internal_extra.append((pair, bond.GetIdx(), str(bond.GetBondType()), bond.GetIsAromatic()))
            else:
                if b_idx not in spec["anchor_ports"]:
                    return []
                ext_bonds.append((b_idx, bond.GetIdx(), str(bond.GetBondType()), bond.GetIsAromatic(), comp_of[other]))

    # Index exterior bonds by (comp_id, bare_anchor) and internal extra bonds by anchor pair.
    ext_by_comp_anchor = defaultdict(list)
    for idx, (b_idx, _, _, _, comp_id) in enumerate(ext_bonds):
        ext_by_comp_anchor[comp_id, b_idx].append(idx)
    extra_by_pair = defaultdict(list)
    for idx, (pair, _, _, _) in enumerate(internal_extra):
        extra_by_pair[pair].append(idx)

    # Order standalone sites: sites with fewer options first.
    site_names = list(spec["linked_sites"])
    site_options = {}
    for site in site_names:
        ports = spec["linked_sites"][site]
        opts = []
        if site in spec["hydrogen_roots"] and mol.GetAtomWithIdx(order[ports[0][0]]).GetTotalNumHs():
            opts.append(("hydrogen", ports[0][1]))
        if len(ports) == 2 and ports[0][2] == "SINGLE" and ports[1][2] == "SINGLE":
            pair = _bond_key(ports[0][0], ports[1][0])
            for e_idx in extra_by_pair.get(pair, ()):
                _, bond_idx, mol_bt, is_arom = internal_extra[e_idx]
                if is_arom:
                    opts.append(("direct", e_idx, bond_idx, ("SINGLE", "DOUBLE"), ports[0][1], ports[1][1]))
                elif mol_bt in _DIRECT_SYMBOL:
                    opts.append(("direct", e_idx, bond_idx, (mol_bt,), ports[0][1], ports[1][1]))

        # Component options: all ports of this site must touch the same exterior component.
        for comp_id in range(len(comp_atoms)):
            per_port = []
            possible = True
            for b_idx, port_num, req_bt in ports:
                matching_bonds = [
                    eb_idx for eb_idx in ext_by_comp_anchor.get((comp_id, b_idx), ())
                    if _bond_matches(ext_bonds[eb_idx][2], ext_bonds[eb_idx][3], req_bt)
                ]
                if not matching_bonds:
                    possible = False
                    break
                per_port.append((port_num, req_bt, matching_bonds))
            if not possible:
                continue

            # Assign distinct exterior bonds for each port of this site in `comp_id`.
            chosen_bonds = []
            used_local = set()

            def pick_port(p_idx):
                budget[0] -= 1
                if budget[0] < 0 or time.monotonic() >= deadline:
                    raise _SearchLimited()
                if p_idx == len(per_port):
                    opts.append(("comp", comp_id, tuple(chosen_bonds)))
                    return
                port_num, req_bt, candidates = per_port[p_idx]
                for eb_idx in candidates:
                    if eb_idx in used_local:
                        continue
                    used_local.add(eb_idx)
                    chosen_bonds.append((eb_idx, port_num, req_bt))
                    pick_port(p_idx + 1)
                    chosen_bonds.pop()
                    used_local.remove(eb_idx)

            pick_port(0)
        if not opts:
            return []
        site_options[site] = opts

    if search_order.get() == "anchors":
        site_names.sort(key=lambda s: (-len(spec["linked_sites"][s]), len(site_options[s])))
    else:
        site_names.sort(key=lambda s: (len(site_options[s]), s))
    if focus := priority_sites.get():
        site_names.sort(key=lambda s: s not in focus)
    results = []
    used_extra = set()
    used_ext = set()
    used_comps = {}
    assigned_sites = {}

    def assign_ordinary_and_verify():
        # Every extra internal bond must be claimed by a divalent standalone site.
        if len(used_extra) != len(internal_extra):
            return
        rem_by_anchor = defaultdict(list)
        for eb_idx, (b_idx, bond_idx, mol_bt, is_arom, _) in enumerate(ext_bonds):
            if eb_idx not in used_ext:
                rem_by_anchor[b_idx].append((eb_idx, bond_idx, mol_bt, is_arom))

        for b_idx in rem_by_anchor:
            if b_idx not in spec["ordinary_by_anchor"]:
                return

        anchors = sorted(spec["ordinary_by_anchor"])
        anchor_choices = []
        for b_idx in anchors:
            ports = spec["ordinary_by_anchor"][b_idx]
            rem = rem_by_anchor.get(b_idx, ())
            if len(rem) > len(ports):
                return
            valid_here = []
            indices = permutations(range(len(ports)), len(rem))
            if search and len(ports) <= 4 and all(bt == "SINGLE" for _, bt in ports):
                labels = [p for p, _ in ports]
                options = search.reduce(key, mol, matched, order[b_idx], labels,
                                        [item[1] for item in rem], list(permutations(labels, len(rem))))
                indices = [tuple(labels.index(p) for p in option) for option in options]
            for idxs in indices:
                budget[0] -= 1
                if budget[0] < 0 or time.monotonic() >= deadline:
                    raise _SearchLimited()
                assigned_idx = set(idxs)
                ok = True
                cuts = []
                hydrogens = []
                for p_pos, (_, bond_idx, mol_bt, is_arom) in zip(idxs, rem, strict=True):
                    port_num, req_bt = ports[p_pos]
                    if not _bond_matches(mol_bt, is_arom, req_bt):
                        ok = False
                        break
                    cuts.append((bond_idx, port_num, req_bt, is_arom))
                if not ok:
                    continue
                for p_pos, (port_num, req_bt) in enumerate(ports):
                    if p_pos not in assigned_idx:
                        if req_bt != "SINGLE":
                            ok = False
                            break
                        hydrogens.append(f"[H][*:{port_num}]")
                if ok:
                    valid_here.append((cuts, hydrogens))
            if not valid_here:
                return
            anchor_choices.append(valid_here)

        # Collect linked cuts and direct-bond choices.
        linked_cuts = []
        direct_variants = [[]]
        direct_ownership = {}
        for site, opt in assigned_sites.items():
            if opt[0] == "comp":
                _, comp_id, bindings = opt
                for eb_idx, port_num, req_bt in bindings:
                    _, bond_idx, _, is_arom, _ = ext_bonds[eb_idx]
                    linked_cuts.append((bond_idx, port_num, req_bt, is_arom))
            elif opt[0] == "hydrogen":
                direct_ownership[site] = (frozenset(), frozenset())
                for variant in direct_variants:
                    variant.append(f"{site}=[H][*:{opt[1]}]")
            else:
                _, _, bond_idx, bt_options, p1, p2 = opt
                low, high = (p1, p2) if p1 < p2 else (p2, p1)
                direct_ownership[site] = (frozenset(), frozenset({bond_idx}))
                next_variants = []
                for prefix in direct_variants:
                    for bt in bt_options:
                        next_variants.append([*prefix, f"{site}=[*:{low}]{_DIRECT_SYMBOL[bt]}[*:{high}]"])
                direct_variants = next_variants

        def finalize_ordinary(a_idx, ord_cuts, ord_h):
            if a_idx == len(anchor_choices):
                budget[0] -= 1
                if budget[0] < 0 or time.monotonic() >= deadline:
                    raise _SearchLimited()
                all_cuts = [*linked_cuts, *ord_cuts]
                extracted, ownership = _cut_and_extract(mol, matched, all_cuts, used_comps, comp_atoms)
                if extracted is None:
                    return
                ownership.update(direct_ownership)
                for direct_terms in direct_variants:
                    candidate = sorted([*extracted, *ord_h, *direct_terms])
                    variants = spec["expand"](candidate) if spec["expand"] else (candidate,)
                    for parts in variants:
                        if spec["expand"]:
                            budget[0] -= 1
                            if budget[0] < 0 or time.monotonic() >= deadline:
                                raise _SearchLimited()
                        try:
                            if verify(parts, row_key) == row_key:
                                results.append((parts, ownership))
                        except ChemicalExclusion:
                            continue
                return
            for cuts, hydrogens in anchor_choices[a_idx]:
                finalize_ordinary(a_idx + 1, [*ord_cuts, *cuts], [*ord_h, *hydrogens])

        finalize_ordinary(0, [], [])

    def assign_sites(s_idx):
        if time.monotonic() >= deadline:
            raise _SearchLimited()
        if s_idx == len(site_names):
            assign_ordinary_and_verify()
            return
        site = site_names[s_idx]
        for opt in site_options[site]:
            if opt[0] == "hydrogen":
                assigned_sites[site] = opt
                assign_sites(s_idx + 1)
                del assigned_sites[site]
            elif opt[0] == "direct":
                e_idx = opt[1]
                if e_idx in used_extra:
                    continue
                used_extra.add(e_idx)
                assigned_sites[site] = opt
                assign_sites(s_idx + 1)
                del assigned_sites[site]
                used_extra.remove(e_idx)
            else:
                _, comp_id, bindings = opt
                if comp_id in used_comps:
                    continue
                if any(eb_idx in used_ext for eb_idx, _, _ in bindings):
                    continue
                used_comps[comp_id] = site
                for eb_idx, _, _ in bindings:
                    used_ext.add(eb_idx)
                assigned_sites[site] = opt
                assign_sites(s_idx + 1)
                del assigned_sites[site]
                for eb_idx, _, _ in bindings:
                    used_ext.remove(eb_idx)
                del used_comps[comp_id]

    assign_sites(0)
    return results


def decompose_standalone(records, core_text, name="系列", selected_ids=None, *, search=None):
    """Jointly solve all exterior components, then verify against the unmodified source."""
    core = draft_smiles_molecule(core_text, auto_number=True)
    if not core:
        raise ValueError("无法解析候选骨架 SMILES。请检查括号配对与键型，R 位可写作 [*:1]、[R1]、R1 或 *。")
    canonical = serialize_draft_mol(core)
    core = molecule(canonical)
    return decompose_on_scaffold(records, canonical, core, None, lambda parts, key: rebuild(canonical, parts, input_key=key),
                                   name=name, selected_ids=selected_ids, search=search)


class _Connected(Exception):
    """A placement admits at least one partition of its exterior networks."""


def _connected_placements(mol, placements, spec, deadline, budget):
    """Rule out impossible attachments before considering sibling permutations.

    This is only a necessary condition. The normal solver still checks every
    surviving cut and reconstructs it against the unmodified input.
    """
    def connected(*_):
        raise _Connected()

    result = []
    for order in placements:
        try:
            _solve_placement(mol, "", connected, order, spec, deadline, budget)
        except _Connected:
            result.append(order)
    return result


def _same_paths(canonical, candidate, target, mol, signatures):
    from markush.chem.equivalent_paths import path_search
    if not path_search.get() or len(signatures) != 2 or target.count("@") < 2:
        return False
    proof = {}
    try:
        if rebuild(canonical, candidate, input_key=target, evidence=proof) != target:
            return False
    except (ValueError, RuntimeError):
        return False
    path = proof.get("equivalent_path")
    if not path or not path["site"]:
        return False
    (first, a), (second, b) = signatures
    left, right = dict(a), dict(b)
    site = path["site"]
    if site not in left or site not in right:
        return False
    x, y = left.pop(site), right.pop(site)
    # Exactly these atoms must cross the boundary; no other port or cut may move.
    if left != right or x[0] != second - first or y[0] != first - second:
        return False
    if {x[0], y[0]} != {frozenset(arm) for arm in path["arms"]}:
        return False
    return all(bonds == {b.GetIdx() for i in atoms for b in mol.GetAtomWithIdx(i).GetBonds()}
               for atoms, bonds in (x, y))


def decompose_on_scaffold(records, canonical, core, layout, verify, *, name="系列", selected_ids=None, search=None):
    """Match a projected scaffold while verifying complete cuts on the original drawing."""
    spec = _prepare_core(core, layout)

    rows = [
        row for row in records
        if not row["problems"] and (selected_ids is None or row["id"] in selected_ids)
    ]
    if not rows:
        return {"groups": [], "pending": []}

    assignments = {}
    pending = []

    for row in rows:
        mol = molecule(row["key"])
        if mol is None or len(Chem.GetMolFrags(mol)) != 1:
            pending.append({
                "id": row["id"],
                "core": canonical,
                "reason": "输入结构包含多个不连续组分或无法解析，已保留原始结构。",
            })
            continue

        deadline = time.monotonic() + MAX_MOLECULE_SECONDS
        budget = [MAX_PORT_STATES * (4 if search_order.get() else 1)]
        search_limited = False
        placements = []
        solutions = {}
        ownerships = defaultdict(set)
        solution_orders = defaultdict(list)

        try:
            placements, search_limited = _find_placements(mol, spec, deadline)
            # Reversing a distant bridge can give several orders without
            # moving the scaffold atom set or any ordinary attachment.
            def fixed_ports():
                return len({(frozenset(p), tuple(p[i] for i in spec["ordinary_by_anchor"]))
                            for p in placements}) == 1

            if search and not search_limited and len(placements) > 1 and chain_length_sites(core) and not fixed_ports():
                placements = _connected_placements(mol, placements, spec, deadline, budget)
            fixed = search and fixed_ports()
            for order in placements:
                if time.monotonic() >= deadline:
                    raise _SearchLimited()
                found = _solve_placement(mol, row["key"], verify, order, spec, deadline, budget,
                                         search=search if fixed else None, key=row["id"])
                for candidate, ownership in found:
                    sol_key = combo_key(candidate)
                    solutions.setdefault(sol_key, candidate)
                    sig = (frozenset(order), tuple(sorted(ownership.items())))
                    ownerships[sol_key].add(sig)
                    if list(order) not in solution_orders[sol_key]:
                        solution_orders[sol_key].append(list(order))
        except (_SearchLimited, CandidateSearchLimit):
            search_limited = True
        except (ValueError, RuntimeError) as error:
            if search and search.trace:
                search.trace.error(row["id"], "decompose_on_scaffold", error, stage="candidates")
            pending.append({"id":row["id"], "code":"calculation_failed", "core":canonical,
                            "reason":"多端点候选核算发生异常，尚未核完本条归属。"})
            continue

        if not search_limited and len(solutions) == 1:
            sol_key, candidate = next(iter(solutions.items()))
            if len(ownerships[sol_key]) == 1 or _same_paths(
                    canonical, candidate, row["key"], mol, ownerships[sol_key]):
                assignments[row["id"]] = candidate
                continue
            pending.append({
                "id": row["id"],
                "core": canonical,
                "fragments": [],
                **_pending_candidates(solutions),
                "atoms": solution_orders[sol_key][:2],
                "reason": "同一骨架可产生不同的原子归属，已保留候选片段，请手动确认。",
            })
            continue

        if search_limited:
            entry = {
                "id": row["id"],
                "code": "search_limited",
                "core": canonical,
                "reason": "多端点变量匹配达到搜索上限，已保留原始结构。候选片段仍需核对。",
            }
            # Unsearched placements can invalidate even the intersection of observed candidates.
            entry.update(_pending_candidates(solutions))
            entry["candidates_truncated"] = True
            entry["fragments"] = []
            pending.append(entry)
            continue

        if len(solutions) > 1:
            common = sorted(set.intersection(*(set(sol) for sol in solutions.values())))
            all_orders = []
            for orders in solution_orders.values():
                for order in orders:
                    if order not in all_orders:
                        all_orders.append(order)
            entry = {
                "id": row["id"],
                "core": canonical,
                "reason": "多端点变量存在多种可回拼的划分或连接方向，已保留已识别片段，请手动确认。",
                **_pending_candidates(solutions),
                "fragments": common,
            }
            if len(all_orders) > 1:
                entry["atoms"] = all_orders[:2]
            pending.append(entry)
            continue

        # No verified full decomposition found: preserve any uniquely identified ordinary fragments.
        entry = {
            "id": row["id"],
            "core": canonical,
            "reason": "无法按指定骨架、连接端点及键型匹配多端点变量，已保留原始结构。",
        }
        if len(placements) == 1:
            partial = _partial_ordinary_fragments(mol, placements[0], spec)
            if partial:
                entry["fragments"] = partial
                entry["reason"] = "多端点变量未匹配成功，已保留原始结构及已识别的普通位点片段。"
        pending.append(entry)

    groups = [{"name": name, "core": canonical, "assignments": assignments, "combinations": None}] if assignments else []
    return {"groups": groups, "pending": pending}

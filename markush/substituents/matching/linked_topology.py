"""Orient linked R sites and enumerate bond and hydrogen cuts."""
from collections import defaultdict
from typing import NamedTuple
from rdkit import Chem, rdBase
from markush.chemistry import linked_r_layout


class SplitConnection(NamedTuple):
    near_site: str
    far_site: str
    anchor: int
    join: int
    bond_type: str


class LinkedRGraph(NamedTuple):
    edges: tuple[SplitConnection, ...]
    closures: tuple[SplitConnection, ...] = ()

    @property
    def closure(self):
        """First closure for callers displaying the original single-ring layout."""
        return self.closures[0] if self.closures else None


class LinkedRForest(NamedTuple):
    components: tuple[LinkedRGraph, ...]

    @property
    def edges(self):
        return tuple(edge for component in self.components for edge in component.edges)


class UnsupportedLinkedTopology(ValueError):
    """The layout can be drawn, but the automatic splitter cannot safely orient it."""


class VariableNetwork(NamedTuple):
    root: str
    sites: tuple[str, ...]
    graph: LinkedRGraph
    attachments: tuple[dict, ...]


def variable_networks(layout, *, reverse=False):
    """Keep singleton bridges and R-R networks in the same port namespace."""
    anchors = [(site, port) for site, ports in layout.items() for port in ports if port["atom_index"] is not None]
    if reverse:
        anchors.reverse()
    components, covered = [], set()
    for root, attachment in anchors:
        if root in covered:
            continue
        visited, edges, closures = orient_component(layout, root, attachment["port"])
        covered.update(visited)
        components.append(VariableNetwork(root, tuple(s for s in layout if s in visited),
                                          LinkedRGraph(tuple(edges), tuple(closures)),
                                          tuple(p for s, p in anchors if s in visited)))
    if len(covered) != len(layout):
        missing = "、".join(s for s in layout if s not in covered)
        raise UnsupportedLinkedTopology(f"{missing} 缺少与母核相接的端点，请检查其连接键。")
    return tuple(components)


def linked_r_components(core, *, strict=False):
    """Compatibility view for tools which edit only continuous chains."""
    try:
        networks = variable_networks(linked_r_layout(core) if core is not None else {})
    except UnsupportedLinkedTopology:
        if strict:
            raise
        return ()
    # Don't hand a partial graph or an empty edge list to a chain-only editor.
    if any(not n.graph.edges for n in networks):
        return ()
    return tuple((n.graph, len(n.attachments)) for n in networks)


def orient_component(layout, site, anchor):
    visited = {site}
    edges, closures = [], []
    seen_ports = set()
    queue = [(site, anchor)]
    for site, anchor in queue:
        for join in layout[site]:
            port = join["port"]
            if port in seen_ports or join["atom_index"] is not None:
                continue
            seen_ports.add(port)
            next_site = join["target"]
            connection = SplitConnection(site, next_site, anchor, port, join["bond_type"])
            if next_site in visited:
                closures.append(connection)
                continue
            edges.append(connection)
            visited.add(next_site)
            queue.append((next_site, port))
    return visited, edges, closures


def is_chain(graph, anchors):
    return (anchors == 1 and not graph.closures
            and len({edge.near_site for edge in graph.edges}) == len(graph.edges))


def linked_r_chain(core):
    components = linked_r_components(core)
    return components[0][0].edges if len(components) == 1 and is_chain(*components[0]) else ()


def linked_r_graph(core, *, strict=False):
    components = linked_r_components(core, strict=strict)
    if len(components) > 1:
        return LinkedRForest(tuple(graph for graph, _ in components))
    if components and not is_chain(*components[0]):
        return components[0][0]
    return None


def split_connection(core):
    if len(edges := linked_r_chain(core)) == 1:
        return edges[0]
    raise ValueError("批量拆分适用于从一个已有 R 位向外接一个新 R 位。")


def cut_bond_pair(source, bond_idx, connection):
    """Cut a single bond on `source` and return (near_smiles, far_smiles) or None."""
    with rdBase.BlockLogs():
        cut = Chem.FragmentOnBonds(source, [bond_idx], dummyLabels=[(0, 0)])
        for atom in list(cut.GetAtoms())[source.GetNumAtoms():]:
            atom.SetAtomMapNum(connection.join)
        pieces = Chem.GetMolFrags(cut, asMols=True, sanitizeFrags=False)
        if len(pieces) != 2 or any(Chem.SanitizeMol(piece, catchErrors=True) for piece in pieces):
            return None
        near, far = pieces
        if not any(not atom.GetAtomicNum() and atom.GetAtomMapNum() == connection.anchor for atom in near.GetAtoms()):
            near, far = far, near
        return Chem.MolToSmiles(Chem.RemoveHs(near)), Chem.MolToSmiles(Chem.RemoveHs(far))


def hydrogen_cut_pairs(fragment, connection, atom_indices):
    if not atom_indices or connection.bond_type != "SINGLE":
        return
    explicit = Chem.AddHs(fragment, onlyOnAtoms=list(atom_indices))
    for index in atom_indices:
        for bond in explicit.GetAtomWithIdx(index).GetBonds():
            if bond.GetOtherAtomIdx(index) >= fragment.GetNumAtoms():
                pair = cut_bond_pair(explicit, bond.GetIdx(), connection)
                if pair is not None:
                    yield pair


def isotope_hydrogen(atom):
    return atom.GetAtomicNum() == 1 and atom.GetIsotope() != 0


def split_fragments(fragment, connection, *, allow_hydrogen=True):
    anchors = [atom for atom in fragment.GetAtoms() if not atom.GetAtomicNum()
               and atom.GetAtomMapNum() == connection.anchor and atom.GetDegree() == 1]
    if len(anchors) != 1 or len(Chem.GetMolFrags(fragment)) != 1:
        return {}
    # Explicit isotope labels are part of the input. A bond to D or T is
    # an ordinary candidate, distinct from adding an implicit terminal H.
    eligible = {atom.GetIdx() for atom in fragment.GetAtoms()
                if atom.GetAtomicNum() > 1 or isotope_hydrogen(atom)}
    tagged = [(fragment, bond.GetIdx()) for bond in fragment.GetBonds()
              if not bond.IsInRing() and str(bond.GetBondType()) == connection.bond_type
              and bond.GetBeginAtomIdx() in eligible and bond.GetEndAtomIdx() in eligible]
    root = anchors[0].GetNeighbors()[0]
    if (not tagged and allow_hydrogen and fragment.GetNumHeavyAtoms() == 1
            and connection.bond_type == "SINGLE" and root.GetTotalNumHs()):
        # A one-atom substituent can keep that atom and place H at the new variable.
        explicit = Chem.AddHs(fragment, onlyOnAtoms=[root.GetIdx()])
        for bond in explicit.GetAtomWithIdx(root.GetIdx()).GetBonds():
            if bond.GetOtherAtomIdx(root.GetIdx()) >= fragment.GetNumAtoms():
                tagged.append((explicit, bond.GetIdx()))
                break

    options = defaultdict(set)
    for source, index in tagged:
        pair = cut_bond_pair(source, index, connection)
        if pair is None:
            continue
        near_smiles, far_smiles = pair
        options[near_smiles].add(far_smiles)
    return options


def internal_connections(core):
    """Index internal ports by the two named R sites and the joining bond."""
    return {(site, port["target"], port["bond_type"]): port["port"]
            for site, ports in linked_r_layout(core).items() for port in ports if port["atom_index"] is None}

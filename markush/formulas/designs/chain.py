"""Map explicitly selected single bonds to ordered, labelled fragments without breaking rings."""
from markush.errors import InvalidInput
from rdkit import Chem

from markush.chemistry import atom_variable_count, core_site_labels, molecule, validated_formula_smiles
from markush.substituents.matching.linked_topology import linked_r_components
from markush.linked_r_batch import chain_sites, LinkedRGraph
from markush.substituents.matching.linked_graph import graph_candidates


def rooted_edges(mol):
    components = linked_r_components(mol, strict=True)
    if len(components) != 1:
        return ()
    graph, anchors = components[0]
    return graph.edges if anchors == 1 and not graph.closures else ()


def propagate_tree(fragment, selected, edges):
    """Never resolve symmetric child permutations by traversal order."""
    sites = chain_sites(edges)
    starting = (Chem.MolToSmiles(fragment),) + ("",) * len(edges)
    candidates, reason = graph_candidates(starting, LinkedRGraph(tuple(edges)))
    if reason:
        raise InvalidInput(reason)
    parents = {e.near_site for e in edges}
    matches = [values for values in candidates if all(values[i] == selected[i]
               for i, site in enumerate(sites) if site in parents)]
    if len(matches) != 1:
        raise InvalidInput("分支有多种可还原的归属，请单独确认" if matches else "未找到相同的分支连接段")
    return matches[0]


def broad_cut(fragment, selected, edges):
    # A group-wide demonstration can also transfer to different proximal fragments,
    # but only if there is a single possible partition. No tie breaking by atom order.
    sites = chain_sites(edges)
    initial = (Chem.MolToSmiles(fragment),) + ("",) * len(edges)
    options, reason = graph_candidates(initial, LinkedRGraph(tuple(edges)))
    if reason:
        raise InvalidInput(reason)
    if len(options) == 1:
        return next(iter(options))
    parent_sites = {e.near_site for e in edges}
    matches = [parts for parts in options if all(parts[i] == selected[i] for i, site in enumerate(sites)
                                                if site in parent_sites)]
    if len(matches) != 1:
        raise InvalidInput("切分不唯一或与示范不符，保留原值")
    return matches[0]


def extend(core_text, group, parents):
    count = len(parents)
    core = Chem.RWMol(molecule(core_text))
    edges = rooted_edges(core)
    if not edges or len(edges) > count:
        raise InvalidInput("请为每对已有相连变量指定一个切口，不能直接删去已定义的变量。")
    sites = chain_sites(edges)
    if any(sites[parents[i]] != edge.near_site for i, edge in enumerate(edges)):
        raise InvalidInput("所选切口改变了已有变量间的连接关系，请先核对原通式。")
    for i in range(len(edges), count):
        tip = int(sites[parents[i]][1:])
        used = core_site_labels(core)
        number = next((n for n in range(1, 1000) if n not in used and f"R{n}" not in used.values()), None)
        if not number:
            raise InvalidInput("没有可用的变量编号。")
        anchor = next(a.GetIdx() for a in core.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == tip)
        atom = Chem.Atom(0)
        atom.SetAtomMapNum(number)
        core.AddBond(anchor, core.AddAtom(atom), Chem.BondType.SINGLE)
        sites.append(f"R{number}")
    Chem.SanitizeMol(core)
    result = validated_formula_smiles(core, x_sites=atom_variable_count(group))
    by_pair = {(e.near_site, e.far_site): e for e in rooted_edges(molecule(result))}
    links = [(sites[parent], sites[i+1]) for i, parent in enumerate(parents)]
    if len(by_pair) != count or set(links) != set(by_pair):
        raise InvalidInput("无法唯一定位分支变量与连接端。")
    return result, tuple(by_pair[pair] for pair in links)


def partition(fragment, bonds):
    if len(set(bonds)) != len(bonds) or not bonds:
        raise InvalidInput("切口重复或缺失。")
    root, = [a.GetIdx() for a in fragment.GetAtoms() if not a.GetAtomicNum()]
    graph = Chem.RWMol(fragment)
    adjacency = {}
    for index in bonds:
        if not 0 <= index < fragment.GetNumBonds():
            raise InvalidInput("切口编号无效。")
        bond = fragment.GetBondWithIdx(index)
        if (bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE or
                min(bond.GetBeginAtom().GetAtomicNum(), bond.GetEndAtom().GetAtomicNum()) <= 1):
            raise InvalidInput("仅能切开非环重原子单键。")
        a, b = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        graph.RemoveBond(a, b)
        adjacency[index] = (a, b)
    blocks = Chem.GetMolFrags(graph)
    owner = {i: n for n, block in enumerate(blocks) for i in block}
    queue = [owner[root]]
    ordered, atoms, parents = [], [blocks[queue[0]]], []
    for n, current in enumerate(queue):
        exits = sorted((index, owner[b] if owner[a] == current else owner[a])
                       for index, (a, b) in adjacency.items() if current in (owner[a], owner[b]))
        for index, child in exits:
            if child in queue:
                raise InvalidInput("切口形成闭环，需单独核对连接方向。")
            del adjacency[index]
            ordered.append(index)
            parents.append(n)
            atoms.append(blocks[child])
            queue.append(child)
    if adjacency or len(atoms) != len(blocks):
        raise InvalidInput("片段没有连续接回原母核。")
    return ordered, atoms, parents


def segments(fragment, ordered, atoms, edges):
    labels = [(edge.join, edge.join) for edge in edges]
    cut = Chem.FragmentOnBonds(fragment, ordered, dummyLabels=labels)
    for atom in list(cut.GetAtoms())[fragment.GetNumAtoms():]:
        atom.SetAtomMapNum(atom.GetIsotope())
        atom.SetIsotope(0)
    pieces = {}
    mapping = []
    for piece, members in zip(Chem.GetMolFrags(cut, asMols=True, sanitizeFrags=False,
                                               fragsMolAtomMapping=mapping), mapping, strict=True):
        if Chem.SanitizeMol(piece, catchErrors=True):
            raise InvalidInput("切口产生了无效价态。")
        pieces.update(dict.fromkeys(members, Chem.MolToSmiles(Chem.RemoveHs(piece))))
    return tuple(pieces[block[0]] for block in atoms), atoms

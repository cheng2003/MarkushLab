"""Preflight for hand drawings. Atom indices stay local to the normalized drawing."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar

from rdkit import Chem

from .chemistry import (atom_variable_count, chain_length_sites, core_site_labels, draft_attachment_atoms,
                        linked_r_layout, molecule)
from .linked_topology import UnsupportedLinkedTopology, variable_networks


# The order is local to one explicit, bounded trial, never a process-global preference.
search_order = ContextVar("network_search", default=None)
priority_sites = ContextVar("network_priority", default=())
STRATEGIES = {"anchors": "先约束多端连接", "rings": "从环的另一端核对"}


@contextmanager
def ordered_search(mode, group=None):
    if mode not in STRATEGIES:
        raise ValueError("未知的连接核对方式。")
    token = search_order.set(mode)
    priority = priority_sites.set(tuple((group or {}).get("sites", ())))
    try:
        yield
    finally:
        priority_sites.reset(priority)
        search_order.reset(token)


def inspect_network(formula):
    core = molecule(formula.get("core"))
    if not core or not any(not a.GetAtomicNum() and (a.GetDegree() > 1 or
            any(not n.GetAtomicNum() for n in a.GetNeighbors())) for a in core.GetAtoms()):
        return None
    names = core_site_labels(core)
    sites = {f"R{k}": a for k,a in draft_attachment_atoms(core).items()}
    groups = []

    def describe(keys, anchors, kind):
        atoms = [sites[k] for k in keys]
        ports = [dict(site=k, atom=a.GetIdx(), bond=b.GetIdx(), order=str(b.GetBondType()),
                      neighbor=b.GetOtherAtomIdx(a.GetIdx()), ring=b.IsInRing())
                 for k,a in zip(keys, atoms) for b in a.GetBonds()]
        in_ring = any(a.IsInRing() for a in atoms)
        aromatic = any(b.GetIsAromatic() for a in atoms for b in a.GetBonds())
        return dict(labels=[names[a.GetAtomMapNum()] for a in atoms], sites=list(keys), ports=ports,
                    atoms=[a.GetIdx() for a in atoms], anchors=anchors, kind=kind,
                    ring=in_ring, aromatic=aromatic, degrees=[a.GetDegree() for a in atoms])

    blocked = None
    detached = {index for part in Chem.GetMolFrags(core)
                if all(not core.GetAtomWithIdx(i).GetAtomicNum() for i in part) for index in part}
    try:
        if detached:
            raise UnsupportedLinkedTopology()
        layout = linked_r_layout(core)
        networks = variable_networks(layout)
    except UnsupportedLinkedTopology:
        groups.append(describe([k for k,a in sites.items() if a.GetIdx() in detached], 0, "detached"))
        blocked = "变量之间有连接，但整段没有接到骨架。请在画布上检查高亮变量与固定原子之间的连接键。"
    except ValueError as exc:
        groups.append(describe([k for k,a in sites.items() if a.IsInRing()] or list(sites), 0, "ring"))
        blocked = str(exc)
    else:
        for n in networks:
            groups.append(describe(n.sites, len(n.attachments), "chain" if n.graph.edges else "bridge"))
        lengths = {f"R{i}" for i in chain_length_sites(core)}
        if lengths and set(layout) - lengths:
            groups.sort(key=lambda g: not lengths.intersection(g["sites"]))
            blocked = "可变碳链与其他相连变量暂不能联合拆分。请核对链长范围和两端的连接，保留原图另行处理。"
        ordinary = [k for k in sites if k not in layout]
        if ordinary:
            groups.append(describe(ordinary, len(ordinary), "terminal"))
    count = atom_variable_count(formula)
    for a in core.GetAtoms():
        if a.GetAtomicNum() and 1 <= a.GetAtomMapNum() <= count:
            groups.append(dict(kind="atom", labels=[f"X{a.GetAtomMapNum()}"], atoms=[a.GetIdx()],
                               anchors=0, degrees=[a.GetDegree()], ring=a.IsInRing(), aromatic=a.GetIsAromatic()))
    return dict(groups=groups, count=len(sites), x_count=count, blocked=blocked)


def solve_checked(formula, active, check, strategy=None, focus=None, *, trace=None, search=None):
    from .stage1_candidates import solve_rows

    auto, pending = solve_rows(formula, active, trace=trace, search=search)
    if strategy and check:
        check["strategy"] = STRATEGIES[strategy]
        unresolved = [r for r in active if r["id"] in pending and not pending[r["id"]]["options"]]
        if unresolved:
            group = check["groups"][focus] if focus is not None and 0 <= focus < len(check["groups"]) else None
            with ordered_search(strategy, group):
                extra, review = solve_rows(formula, unresolved, trace=trace, search=search)
            for key, terms in extra.items():
                pending.pop(key)
                auto[key] = terms
            for key, item in review.items():
                if item.get("options"):
                    pending[key] = item
            check["added"] = len(extra)
    return auto, pending


def summarize(check, undecided):
    if not check:
        return
    check["failures"] = dict(Counter("ambiguous_assignment" if item.get("options") else
                                      item.get("code", "template_mismatch") for item in undecided.values()))

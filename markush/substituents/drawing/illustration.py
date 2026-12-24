"""On-demand views of verified variable assignments on the input molecule."""
from base64 import b64encode

from rdkit.Chem.Draw import rdMolDraw2D

from markush.substituents.review.assignment_trace import input_assignment_trace
from markush.chemistry import molecule
from markush.substituents.matching.linked_solver import chain_sites
from markush.substituents.matching.linked_topology import linked_r_components
from markush.revisions.changes import Stage1Conflict

_COLORS = ("#57cfa5", "#83adff", "#f8bf5e", "#c4a3f6", "#eb93bb", "#8dd4df", "#b2d764")


def _rgb(value):
    return tuple(int(value[i:i+2],16)/255 for i in (1,3,5))


def _picture(group, row, sites, labels):
    trace = input_assignment_trace(row,dict(groups=[group]))
    if trace["status"]!="rebuilt":
        return dict(warning="候选未能按原分子还原，请单独核对。")
    terms = {t["term"].partition("=")[0]:t for t in trace["assignments"][0]["terms"]}
    if any(s not in terms or terms[s].get("alignment")!="unique" for s in sites):
        return dict(warning="原图有等价位置或无法唯一定位，请在逐类核对中查看片段。")
    mol = molecule(row.get("raw") or row["key"])
    owners,legend,direct = {},[],set()
    for i,site in enumerate(sites):
        term = terms[site]
        atoms = term["atom_indices"]
        owners.update(dict.fromkeys(atoms,i))
        if term["kind"].endswith("_bond"):
            direct.update(term["bond_indices"])
            text = "直连"
        elif term["kind"]=="hydrogen":
            text = "氢"
        else:
            text = f"{len(atoms)} 个原子"
        legend.append(dict(label=labels[site],color=_COLORS[i%len(_COLORS)],text=text))
    colors = [_rgb(item["color"]) for item in legend]
    atoms = {a:colors[i] for a,i in owners.items()}
    bonds = {}
    for bond in mol.GetBonds():
        left = owners.get(bond.GetBeginAtomIdx())
        right = owners.get(bond.GetEndAtomIdx())
        if bond.GetIdx() in direct or (None not in (left,right) and left!=right):
            bonds[bond.GetIdx()] = _rgb("#e74b3f")
        elif left is not None and left==right:
            bonds[bond.GetIdx()] = colors[left]
    drawer = rdMolDraw2D.MolDraw2DCairo(800,380)
    drawer.drawOptions().useBWAtomPalette()
    drawer.drawOptions().highlightBondWidthMultiplier = 12
    drawer.DrawMolecule(mol,highlightAtoms=list(atoms),highlightBonds=list(bonds),
                        highlightAtomColors=atoms,highlightBondColors=bonds)
    drawer.FinishDrawing()
    return dict(image="data:image/png;base64,"+b64encode(drawer.GetDrawingText()).decode(),legend=legend)


def illustrate(trial, records, body):
    key = body.identifier
    options = {o["key"]:o["assignments"][key] for f in trial["families"] if key in f["ids"] for o in f["options"]}
    row = next((r for r in records if r["id"]==key),None)
    if not row or not trial.get("batch_cuts") or not set(body.options)<=options.keys():
        raise Stage1Conflict("请从本次预览中选择要核对的编号和切法。")
    sites = chain_sites(e for g,_ in linked_r_components(molecule(trial["core"])) for e in g.edges)
    result = {}
    for option in dict.fromkeys(body.options):
        group = {k:trial.get(k) for k in ("core","x_sites","atom_choices")}
        if trial.get("positions"):
            selected = next(o for f in trial["families"] if key in f["ids"]
                            for o in f["options"] if o["key"]==option)
            group["core"] = selected["landing_core"]
            if not sites:
                return {o["key"]:dict(core=o["landing_core"],title=o["scope_label"],x_sites=trial.get("x_sites"))
                        for f in trial["families"] if key in f["ids"]
                        for o in f["options"] if o["key"] in body.options}
        group.update(name="切法核对", assignments={key:options[option]})
        try:
            result[option] = _picture(group,row,sites,trial["site_labels"])
        except (ValueError, RuntimeError, IndexError):
            result[option] = dict(warning="原图定位失败，请逐类核对片段。")
    return result

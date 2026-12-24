"""Derive optional, observed joint clauses. Never expand a structural claim or infer absent values."""
from collections import defaultdict

from rdkit import Chem
from markush.chemistry import molecule
from markush.substituents.notation import short_substituent_name


def _countable(column, lines):
    by_line, identity, name = {}, None, None
    for value in column["values"]:
        if value["pending"] or len(value["sites"]) != 1 or value["direction"]:
            return
        if value["kind"] == "fragment":
            fragment = molecule(value["value"])
            if not fragment:
                return
            endpoints = [a for a in fragment.GetAtoms() if not a.GetAtomicNum()]
            if len(endpoints) != 1:
                return
            endpoints[0].SetAtomMapNum(1)
            key = Chem.MolToSmiles(fragment)
            if identity and key != identity:
                return
            identity, name = key, short_substituent_name(value["value"])
        elif value["kind"] != "hydrogen":
            return
        for line in value["lines"]:
            if line in by_line:
                return
            by_line[line] = value["kind"] == "fragment"
    if name and set(by_line) == lines and len(set(by_line.values())) == 2:
        return identity, name, by_line


def observed_relations(groups, columns, rows):
    for group in groups:
        name = group["name"]
        candidates = [c for c in columns if c["group"] == name and c["slot"].startswith("R")]
        if len(candidates) < 2:
            continue
        entries = [r for r in rows if name in r["groups"]]
        if not entries or any(r["status"]!="verified" or len(r["groups"])!=1 for r in entries):
            continue
        core = molecule(group["core"])
        atoms = {a.GetAtomMapNum():a for a in core.GetAtoms() if not a.GetAtomicNum()}
        # A connected fragment occupying two positions is one bridge, never two independent choices.
        by_label = {c["label"]: c for c in candidates}
        seen = set()
        for column in candidates:
            for value in column["values"]:
                labels = value["sites"]
                if (len(labels)!=2 or len(set(labels))!=2 or value["pending"] or value["kind"]!="fragment"
                        or not value["direction"] or len(value["order"])!=2 or (value["term"].startswith("R") and "=" in value["term"])
                        or not set(labels) <= by_label.keys()):
                    continue
                pair = [c for c in candidates if c["label"] in labels]
                slots = tuple(c["key"] for c in pair)
                if (slots in seen or len(pair)!=2 or not all(atoms[int(c["slot"][1:])].GetDegree()==1 for c in pair)
                        or {int(c["slot"][1:]) for c in pair} != set(value["order"])
                        or len(Chem.GetMolFrags(molecule(value["value"]))) != 1):
                    continue
                joint_lines = sorted({line for v in column["values"] if set(v["sites"])==set(labels)
                                      and v["kind"]=="fragment" and v["direction"] and not v["pending"]
                                      for line in v["lines"]})
                if not joint_lines:
                    continue
                seen.add(slots)
                text = f"在一些实施方案中，{labels[0]}与{labels[1]}共同构成一个双连接点片段，并与相连的母核原子形成环。"
                yield dict(keys=list(slots), labels=labels, text=text, joint=joint_lines)
        lines = {r["line"] for r in entries}
        buckets = defaultdict(list)
        for c in candidates:
            atom = atoms[int(c["slot"][1:])]
            if atom.GetDegree()!=1 or atom.GetNeighbors()[0].GetAtomicNum()!=6 or c.get("chain_degree"):
                continue
            anchor = atom.GetNeighbors()[0].GetIdx()
            rings = [tuple(sorted(r)) for r in core.GetRingInfo().AtomRings() if anchor in r]
            if len(rings) != 1:
                continue
            info = _countable(c, lines)
            if info:
                key, term, present = info
                buckets[rings[0],key,term].append((c, present, anchor))
        for (_, _, term), positions in buckets.items():
            if len(positions)<2 or len({i for _,_,i in positions})!=len(positions):
                continue
            counts = {k:sum(p[k] for _,p,_ in positions) for k in sorted(lines)}
            domain = sorted(set(counts.values()))
            if len(domain)<2:
                continue
            labels = [c["label"] for c,_,_ in positions]
            if any(c["label"] in {"R","m"} for c in candidates):
                continue
            allowed = "、".join(map(str,domain))
            text = (f"在一些实施方案中，{'、'.join(labels)}所示位置的取代基合并记作(R)ₘ，"
                    f"其中R为{term}，m为{allowed}，未取代的位置为氢。")
            yield dict(keys=[c["key"] for c,_,_ in positions], labels=labels, text=text, counts=counts)

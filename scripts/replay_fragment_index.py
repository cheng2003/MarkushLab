"""Reproduce the 400-source fragment acceptance check on synthetic inputs only."""
import argparse
import csv
import json
from pathlib import Path
import random
import sys
import time

from rdkit import Chem

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "tests")]
from markush.chemistry import import_csv, molecule, normalize_markush_smiles
from markush.drawing_scratch import job_payload
from markush.fragment_index import fragment_index, select
from markush.stage1_drawing import catalog
from tests.support.review_examples import PAIR, TAILS, series, table


def replay(count=400, *, shuffle=False, output=None):
    _, values = series("400")
    rows = import_csv(table(values[:count]).encode(), retain_unspecified=True)
    core = PAIR
    if shuffle:
        rng = random.Random(2404)
        rng.shuffle(rows)
        for i, row in enumerate(rows):
            mol = molecule(row["raw"])
            row.update(line=i+2, raw=Chem.MolToSmiles(mol, rootedAtAtom=mol.GetNumAtoms()-1, canonical=False))
        template = molecule(core)
        core = Chem.MolToSmiles(template, rootedAtAtom=template.GetNumAtoms()-1, canonical=False)
    data = job_payload(dict(core=normalize_markush_smiles(core)), None, False, "", rows,
                       dict(history={}, protected=[]))
    start = time.monotonic()
    trial = catalog(data)
    phase = time.monotonic()
    index = fragment_index(data, trial)
    done = time.monotonic()
    target, = select(index, site="R1")["groups"]
    assert target["sites"] == ["R1", "R2"] and not target["unresolved"]
    assert len(target["fragments"]) == min(len(TAILS), count)
    assert index["summary"]["molecules"] == count
    expected = {r["id"]: TAILS[(int(r["id"])-1) % 15] for r in rows}
    families = {k: f["key"] for f in trial["families"] for k in f["ids"]}
    sources = {r["id"]: r for r in rows}
    # Independent of the decomposition code. In this fixture R1-R2 is the
    # linear three-atom substituent on the fluorinated ring's third carbon.
    query = Chem.MolFromSmarts("Fc1cc(~*~*~*)ccc1~*")
    found, export = {}, []
    for f in target["fragments"]:
        assert f["count"] == len(f["sources"])
        assert f["states"] == {"split_pending": f["count"]}
        for occurrence in f["sources"]:
            k = occurrence["id"]
            assert k not in found and occurrence["choices"] == 2
            found[k] = f["id"]
            raw = molecule(sources[k]["raw"])
            assert f["structure"] == Chem.MolToSmiles(molecule("[*:1]" + expected[k]))
            anchor, = occurrence["ports"]
            atoms = set(occurrence["atom_map"]) - {None}
            assert any(anchor["anchor"] == m[3] and atoms == set(m[4:7])
                       for m in raw.GetSubstructMatches(query, uniquify=False))
            graph = molecule(f["structure"])
            bonds = occurrence["bond_map"]
            assert len(bonds) == graph.GetNumBonds() == 3 and len(set(bonds)) == 3
            for b in graph.GetBonds():
                i, j = [occurrence["atom_map"][a] for a in (b.GetBeginAtomIdx(), b.GetEndAtomIdx())]
                raw_bond = raw.GetBondBetweenAtoms(anchor["anchor"] if i is None else i,
                                                  anchor["anchor"] if j is None else j)
                assert raw_bond.GetIdx() == bonds[b.GetIdx()] and raw_bond.GetBondType() == b.GetBondType()
                if i is None or j is None:
                    assert raw_bond.GetIdx() == anchor["bond"]
            export.append([k, occurrence["line"], expected[k], families[k], f["id"], f["structure"],
                           f["count"], occurrence["choices"], occurrence["state"], anchor["anchor"],
                           ",".join(map(str, sorted(atoms))), ",".join(map(str, bonds))])
    assert set(found) == set(sources)
    assert len(set(found.values())) == len(set(expected.values()))
    if count >= 16:
        assert found["001"] == found["016"] != found["002"]
    metrics = dict(sources=len(found), distinct=len(set(found.values())), full_row_families=len(trial["families"]),
                   mixed_families=sum(len({expected[k] for k in f["ids"]}) > 1 for f in trial["families"]),
                   candidate_seconds=round(phase-start, 3), index_seconds=round(done-phase, 3))
    if output:
        output.mkdir(exist_ok=True, parents=True)
        name = "reordered" if shuffle else "original"
        with (output / (name + ".tsv")).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t")
            writer.writerow(["编号", "输入行号", "预期片段", "原批选组", "完整片段ID", "带端点结构", "频次", "可选拆法",
                             "状态", "母核原子", "来源原子", "来源键"])
            writer.writerows(sorted(export))
        (output / (name + ".json")).write_text(json.dumps(metrics, indent=2), encoding="utf8")
        (output / (name + "-query.json")).write_text(json.dumps(select(index, fragment=found["001"]),
                                                               ensure_ascii=False, indent=2), encoding="utf8")
    return found, metrics


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--output", type=Path)
    folder = args.parse_args().output
    ordinary, before = replay(output=folder)
    print(before, flush=True)
    reordered, after = replay(shuffle=True, output=folder)
    assert ordinary == reordered
    print(after, "all identities stable", flush=True)

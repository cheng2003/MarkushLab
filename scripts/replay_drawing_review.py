"""Record the synthetic review corpus using the application in the current working directory.

The historical counts are only checked with --check-original. A fixed matcher should
keep passing the ownership tests without having to reproduce any old defects.
"""
import argparse
from itertools import product
import json
import os
from pathlib import Path
import sys

os.environ["MARKUSH_LOCAL_ONLY"] = "1"
sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parents[1] / "tests")]

from markush.chemistry import import_csv, normalize_markush_smiles, rebuild
from markush.drawing_scratch import job_payload
from markush.stage1_drawing import catalog
from markush.storage import fingerprint
from rdkit import Chem
from tests.support.review_examples import PAIR, series, table


def corpus():
    for name in ("12", "400", "complex", "same", "adjacent", "nonadjacent", "remote", "bridge", "5", "6", "7"):
        yield name, *series(name)
    cases = [f"Fc1cc({tail})ccc1{other}" for tail, other in
             product(("CCO", "OCC", "CCN", "C[13CH2]O"), ("Br", "C(F)(F)F", "C#CC"))]
    yield "holdout", PAIR, cases
    yield "reordered", PAIR, [Chem.MolToSmiles(Chem.RenumberAtoms(mol, list(reversed(range(mol.GetNumAtoms())))),
                                             canonical=False) for mol in map(Chem.MolFromSmiles, cases[::-1])]


def record(name, core, values, output, trace):
    rows = import_csv(table(values).encode(), retain_unspecified=True)
    group = dict(core=normalize_markush_smiles(core), x_sites=None, atom_choices=None)
    payload = job_payload(group, None, False, "", rows, dict(history={}, protected=["012"] if name == "12" else []))
    if trace:
        from markush.drawing_diagnostics import DrawingTrace
        observer = DrawingTrace(payload)
        trial = catalog(payload, trace=observer)
        evidence = observer.finish(trial)
        (output / (name + ".json")).write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf8")
    else:
        trial = catalog(payload)
    actual = {key: [parts] for key, parts in trial["auto"].items()}
    for family in trial["families"]:
        for key in family["ids"]:
            actual[key] = [opt["assignments"][key] for opt in family["options"]]
    checks = 0
    for row in rows:
        for parts in actual.get(row["id"], []):
            assert rebuild(group["core"], parts, input_key=row["key"]) == row["key"]
            checks += 1
    counts = [len(actual.get(r["id"], [])) for r in rows]
    data = json.dumps(trial, sort_keys=True, ensure_ascii=False)
    (output / (name + ".csv")).write_text(table(values), encoding="utf-8-sig")
    return dict(core=core, rows=len(values), families=len(trial["families"]), rebuilt=checks, counts=counts,
                auto=trial["auto_ids"], pending={p["id"]:p["code"] for p in trial["pending"]},
                protected=trial["protected_ids"], digest=fingerprint(data))


def check_original(summary):
    assert summary["400"]["families"] == 159 and summary["400"]["rebuilt"] == 800
    assert summary["12"]["protected"] == ["012"] and summary["12"]["counts"] == [2] * 11 + [0]
    assert summary["remote"]["counts"] == [2, 3, 6, 6, 4, 2]
    assert summary["bridge"]["counts"] == [2, 2, 1, 1]
    assert summary["5"]["auto"] == ["001"] and summary["6"]["counts"] == [64]
    assert summary["7"]["pending"] == {"001": "search_limited"}
    assert len(summary["same"]["auto"]) == 4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--check-original", action="store_true")
    parser.add_argument("--compare", type=Path, help="Compare all catalog fields with a prior summary.json")
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    summary = {name: record(name, core, values, args.directory, args.trace) for name, core, values in corpus()}
    if args.check_original:
        check_original(summary)
    if args.compare:
        previous = json.loads(args.compare.read_text(encoding="utf8"))
        assert previous == summary, [key for key in previous.keys() | summary.keys() if previous.get(key) != summary.get(key)]
    (args.directory / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    print(sum(s["rows"] for s in summary.values()), "rows,", sum(s["rebuilt"] for s in summary.values()), "choices")


if __name__ == "__main__":
    main()

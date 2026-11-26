"""Measure Stage 1 on synthetic batches containing two series and distractors."""
import argparse
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
from time import monotonic

from rdkit import rdBase

from markush import chemistry


PANELS = {
    "development": {
        "benzothiazole": "c1({fixed})nc2cc({arm})ccc2s1",
        "indole": "c1({fixed})ccc2[nH]cc({arm})c2c1",
        "pyridine": "c1({fixed})ccnc({arm})c1",
        "quinoline": "c1({fixed})ccc2ncc({arm})cc2c1",
    },
    "holdout": {
        "benzoxazole": "c1({fixed})nc2cc({arm})ccc2o1",
        "quinazoline": "c1({fixed})ccc2nc({arm})ncc2c1",
        "indazole": "c1({fixed})ccc2c({arm})nn(C)c2c1",
        "dibenzofuran": "c1({fixed})ccc2oc3cc({arm})ccc3c2c1",
        "biaryl": "c1({fixed})cc(F)c(-c2nccc({arm})c2)cc1",
        "naphthalene": "c1({fixed})ccc2cc({arm})ccc2c1",
    },
}
TAILS = ("C[*:1]", "CC[*:1]", "C1CC1[*:1]", "C1CCC1[*:1]", "C1CCCCC1[*:1]", "O1CCN([*:1])CC1")


def panel(template, index, split):
    examples = []
    for label, fixed, arm in (("A", "C#N", "C(=O)N[*:1]"), ("B", "OC", "CC(=O)O[*:1]")):
        core = template.format(fixed=fixed, arm=arm)
        # Some cases have a second, correlated R position.
        if index % 2 == 1:
            core = template.format(fixed="C(F)(F)[*:2]" if label == "A" else "O[*:2]", arm=arm)
        for number, tail in enumerate(TAILS, 1):
            parts = [tail] if index % 2 == 0 else [tail, "C[*:2]" if number % 2 else "CC[*:2]"]
            examples.append((f"{label}{number:02}", chemistry.rebuild(core, parts)))
    controls = ("CNC(=O)C1CCCCC1", "CCc1nnc(C)s1") if split == "development" else (
        "CCN1CCOCC1", "O=C(O)C1CCC(F)(F)CC1")
    examples.extend((f"D{number:02}", smiles) for number, smiles in enumerate(controls, 1))
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(("id", "SMILES"))
    writer.writerows(examples)
    data = buffer.getvalue().encode()
    rows = chemistry.import_csv(data)
    assert not any(row["problems"] for row in rows)
    assert len({row["key"] for row in rows}) == len(rows)
    return data


def freeze(directory):
    directory.mkdir(parents=True, exist_ok=True)
    manifest = []
    for split, cases in PANELS.items():
        for index, (name, template) in enumerate(cases.items()):
            data = panel(template, index, split)
            path = directory / f"{split}-{name}.csv"
            with path.open("xb") as frozen:
                frozen.write(data)
            manifest.append({"split": split, "name": name, "file": path.name,
                             "r_sites": 1 + index % 2, "sha256": hashlib.sha256(data).hexdigest()})
    (directory / "panels.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def evaluate(directory, split, engine, output):
    manifest = json.loads((directory / "panels.json").read_text(encoding="utf-8"))
    results = []
    for spec in manifest:
        if split != "all" and spec["split"] != split:
            continue
        data = (directory / spec["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == spec["sha256"]
        rows = engine.import_csv(data)
        expected = {frozenset(row["id"] for row in rows if row["id"].startswith(label)) for label in ("A", "B")}
        start = monotonic()
        with rdBase.BlockLogs():
            groups = [group for proposal in engine.propose(rows) for group in proposal["groups"]]
        assigned = [frozenset(group["assignments"]) for group in groups]
        mixed = [sorted(ids) for ids in assigned
                 if len({number[0] if number[0] in "AB" else number for number in ids}) > 1]
        outcome = engine.coverage(rows, groups)
        result = {**spec, "rows": len(rows), "correct_series": sum(ids in assigned for ids in expected),
                  "mixed_groups": mixed, "verified": len(outcome["verified_ids"]),
                  "missing_ids": outcome["missing_ids"], "extras": len(outcome["extras"]),
                  "exact": outcome["exact"], "seconds": round(monotonic() - start, 3)}
        results.append(result)
        print(spec["name"], f"{result['correct_series']}/2 series", f"{len(mixed)} mixed",
              f"{result['verified']}/{len(rows)} rebuilt", f"{result['seconds']}s", flush=True)
    output.write_text(json.dumps(results, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--split", choices=("development", "holdout", "all"), default="all")
    parser.add_argument("--module", type=Path)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if options.freeze:
        freeze(options.directory)
    if options.output:
        engine = chemistry
        if options.module:
            spec = importlib.util.spec_from_file_location("baseline_chemistry", options.module)
            engine = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(engine)
        evaluate(options.directory, options.split, engine, options.output)


if __name__ == "__main__":
    main()

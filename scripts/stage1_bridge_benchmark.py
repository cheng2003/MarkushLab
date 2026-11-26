"""Freeze and score synthetic linker and ring-path variation cases."""
import argparse
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
from time import monotonic

from rdkit import Chem, rdBase

from markush import chemistry


PANELS = {
    "development": [
        ("phenyl-pyridine", "Fc1ccc([*:1])cc1.N#Cc1cc([*:2])ncc1", "chain"),
        ("phenyl-thiazole", "COc1cc([*:1])ccc1F.Cc1nc([*:2])cs1", "hetero"),
        ("benzene-fused", "Fc1cc([*:1])c([*:2])cc1Cl", "ether_ring"),
        ("pyridine-fused", "N#Cc1nc([*:1])c([*:2])cc1", "saturated_ring"),
    ],
    "holdout": [
        ("quinoline-isoxazole", "Fc1ccc2ncc([*:1])cc2c1.Cc1noc([*:2])c1", "chain"),
        ("indole-phenyl", "Brc1cc2[nH]cc([*:1])c2cc1.NC(=O)c1ccc([*:2])cc1", "hetero"),
        ("benzothiazole-pyridine", "COc1ccc2sc([*:1])nc2c1.FC(F)(F)c1cnc([*:2])cc1", "cyclic_linker"),
        ("quinazoline-thiophene", "Clc1ccc2nc([*:1])ncc2c1.Cc1cc([*:2])cs1", "chain"),
        ("naphthalene-fused", "COc1ccc2cc([*:1])c([*:2])cc2c1F", "ether_ring"),
        ("quinoline-fused", "Clc1ccc2ncc([*:1])c([*:2])c2c1", "saturated_ring"),
        ("benzothiazole-fused", "Cc1nc2c([*:1])c([*:2])cc(F)c2s1", "mixed_ring"),
        ("indazole-fused", "Fc1cc([*:1])c([*:2])c2n(C)ncc12", "ether_ring"),
    ],
}
LINKERS = {
    "chain": ("C", "CC", "CCC", "CCCC", "CC(C)(C)CC"),
    "hetero": ("O", "N", "CO", "NC(=O)C", "OC(C)(C)C"),
    "cyclic_linker": ("O", "C", "NCCN", "N1CCN([*:2])CC1", "N1CCCN([*:2])CC1"),
    "ether_ring": ("OCO", "OCCO", "OCCCO", "OC(C)(C)CO", "OCCCCO"),
    "saturated_ring": ("CCC", "CCCC", "CCCCC", "CCC(C)(C)C", "CCCCCC"),
    "mixed_ring": ("OCC", "COCC", "CCOCC", "CCN(C)CC", "CCCCC"),
}


def source_case(core, scenario, split):
    template = chemistry.molecule(core)
    examples = []
    for number, variable in enumerate(LINKERS[scenario], 1):
        fragment = "[*:1]" + variable
        if "[*:2]" not in fragment:
            fragment += "[*:2]"
        linker = chemistry.molecule(fragment)
        assert linker is not None
        molecule = Chem.molzip(Chem.CombineMols(template, linker))
        Chem.SanitizeMol(molecule)
        examples.append((f"A{number:02}", chemistry.identity(molecule)))
    controls = ("CC(=O)N1CCOCC1", "O=C(O)C1CCC(F)(F)CC1") if split == "development" else (
        "CS(=O)(=O)NCC1CC1", "CN1CCC(=O)CC1")
    examples.extend((f"D{number:02}", smiles) for number, smiles in enumerate(controls, 1))
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(("id", "SMILES"))
    writer.writerows(examples)
    data = buffer.getvalue().encode()
    rows = chemistry.import_csv(data)
    assert not any(row["problems"] for row in rows), [(row["id"], row["problems"]) for row in rows if row["problems"]]
    assert len({row["key"] for row in rows}) == len(rows)
    return data


def freeze(directory):
    directory.mkdir(parents=True, exist_ok=True)
    manifest = []
    for split, panels in PANELS.items():
        for name, core, scenario in panels:
            data = source_case(core, scenario, split)
            path = directory / f"{split}-{name}.csv"
            with path.open("xb") as file:
                file.write(data)
            manifest.append({"name": name, "file": path.name, "split": split, "expected_core": core,
                             "scenario": scenario, "sha256": hashlib.sha256(data).hexdigest()})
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
        expected = {row["id"] for row in rows if row["id"].startswith("A")}
        reference = Chem.DeleteSubstructs(engine.molecule(spec["expected_core"]), Chem.MolFromSmarts("[#0]"))
        Chem.SanitizeMol(reference)
        start = monotonic()
        with rdBase.BlockLogs():
            groups = [g for p in engine.propose(rows) for g in p["groups"]]
        outcome = engine.coverage(rows, groups)
        mixed = [g for g in groups
                 if len({"A" if number in expected else number for number in g["assignments"]}) > 1]
        found = False
        for group in groups:
            if set(group["assignments"]) != expected:
                continue
            core = engine.molecule(group["core"])
            if len(Chem.GetMolFrags(core)) != len(Chem.GetMolFrags(reference)):
                continue
            if core.HasSubstructMatch(reference) and all(
                    any(len(engine.labels(engine.molecule(part))) == 2
                        for part in parts if engine.molecule(part))
                    for parts in group["assignments"].values()):
                found = True
        result = {**spec, "rows": len(rows), "complete_bridge": found, "mixed_groups": len(mixed),
                  "verified": len(outcome["verified_ids"]), "missing": outcome["missing_ids"],
                  "extras": len(outcome["extras"]), "exact": outcome["exact"],
                  "seconds": round(monotonic() - start, 3)}
        results.append(result)
        print(spec["name"], "bridge", found, f"{result['verified']}/{len(rows)}",
              "mixed", len(mixed), "seconds", result["seconds"], flush=True)
    output.write_text(json.dumps(results, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--split", choices=("all", "development", "holdout"), default="all")
    parser.add_argument("--module", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.freeze:
        freeze(args.directory)
    if args.output:
        engine = chemistry
        if args.module:
            spec = importlib.util.spec_from_file_location("baseline_chemistry", args.module)
            engine = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(engine)
        evaluate(args.directory, args.split, engine, args.output)


if __name__ == "__main__":
    main()

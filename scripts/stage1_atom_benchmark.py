"""Synthetic benchmark for ring-atom variables. It uses no project data."""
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


# Each case is a separate input batch. Validation uses different ring systems
# and attachment environments from the cases used to develop the search.
CASES = {
    "development": [
        ("amide", "NC(=O)c1[cH:1]c([*:3])c(Cl)[cH:2]c1[*:4]", "joint"),
        ("thiazole", "c1([*:3])[cH:1]c(F)[cH:2]c2sc([*:4])nc12", "staggered"),
        ("biaryl", "c1([*:3])[cH:1]c(OC)c([*:4])[cH:2]c1-c1ccccc1", "single"),
        ("quinoline", "c1([*:3])[cH:1]c(F)[cH:2]c2ncc([*:4])cc12", "joint"),
    ],
    "holdout": [
        ("sulfone", "CS(=O)(=O)c1c([*:3])[cH:1]c(N)[cH:2]c1[*:4]", "staggered"),
        ("oxazole", "c1([*:3])c(Cl)[cH:1][cH:2]c2oc([*:4])nc12", "joint"),
        ("indole", "c1([*:3])[cH:1]c(OC)[cH:2]c2[nH]cc([*:4])c12", "joint"),
        ("cinnoline", "c1([*:3])[cH:1]c(F)[cH:2]c2nnc([*:4])cc12", "joint"),
        ("dibenzofuran", "c1([*:3])[cH:1]c(F)[cH:2]c2oc3ccc([*:4])cc3c12", "staggered"),
        ("naphthyl-ether", "c1([*:3])[cH:1]c(OCC)[cH:2]c2ccc([*:4])cc12", "single"),
        ("n-methylindazole", "c1([*:3])[cH:1]c(F)[cH:2]c2c([*:4])nn(C)c12", "joint"),
        ("arylpiperidine", "CN1CCC(c2[cH:1]c([*:3])c(F)[cH:2]c2[*:4])CC1", "staggered"),
    ],
}
ATOM_PATTERNS = {
    "single": ((6, 6), (7, 6)),
    "joint": ((6, 6), (7, 7)),
    "staggered": ((6, 6), (6, 7), (7, 7)),
}
R_GROUPS = (
    ("F[*:3]", "C[*:4]"),
    ("Br[*:3]", "CC[*:4]"),
    ("Cl[*:3]", "C1CC1CCO[*:4]"),
    ("CO[*:3]", "OCC[*:4]"),
    ("N#C[*:3]", "CC(C)[*:4]"),
    ("O[*:3]", "Cc1ccc([*:4])cc1"),
    ("CC[*:3]", "CO[*:4]"),
    ("CCO[*:3]", "N(C)C[*:4]"),
    ("C[*:3]", "CC(=O)NCC[*:4]"),
)
# Separate saturated, acyclic, and heteroaromatic structures. These contribute
# negative cases as well as checks that every original row survives a trial.
CONTROLS = {
    "development": ("CS(=O)(=O)N1CCOCC1", "CC(=O)NCC(=O)OC"),
    "holdout": ("O=C(O)C1CCCCC1", "CCOc1nnc(C)s1"),
}


def panel(template, scenario, controls):
    samples = []
    for index, pattern in enumerate(ATOM_PATTERNS[scenario]):
        for fragment_index in range(6):
            mol = chemistry.molecule(template)
            for atom in mol.GetAtoms():
                if atom.GetAtomicNum() and atom.GetAtomMapNum() in (1, 2):
                    atom.SetAtomicNum(pattern[atom.GetAtomMapNum() - 1])
                    atom.SetNumExplicitHs(0)
                    atom.SetNoImplicit(False)
                    atom.SetAtomMapNum(0)
            fragments = R_GROUPS[(fragment_index + 2 * index) % len(R_GROUPS)]
            key = chemistry.rebuild(Chem.MolToSmiles(mol), fragments)
            samples.append((f"A{len(samples) + 1:02}", key))
    samples.extend((f"N{index}", key) for index, key in enumerate(controls, 1))
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("id", "SMILES"))
    writer.writerows(samples)
    data = output.getvalue().encode()
    rows = chemistry.import_csv(data)
    assert not any(row["problems"] for row in rows)
    assert len({row["key"] for row in rows}) == len(rows)
    return data


def freeze(root):
    root.mkdir(parents=True, exist_ok=True)
    manifest = []
    for split, cases in CASES.items():
        for name, template, scenario in cases:
            data = panel(template, scenario, CONTROLS[split])
            path = root / f"{split}-{name}.csv"
            with path.open("xb") as frozen:
                frozen.write(data)
            manifest.append({"name": name, "split": split, "scenario": scenario, "file": path.name,
                             "sha256": hashlib.sha256(data).hexdigest()})
    (root / "panels.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def measure(root, split, module, report):
    manifest = json.loads((root / "panels.json").read_text(encoding="utf-8"))
    results = []
    for panel_info in manifest:
        if split != "all" and panel_info["split"] != split:
            continue
        data = (root / panel_info["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == panel_info["sha256"]
        rows = module.import_csv(data)
        series_ids = {row["id"] for row in rows if row["id"].startswith("A")}
        s = monotonic()
        with rdBase.BlockLogs():
            groups = [g for proposal in module.propose(rows) for g in proposal["groups"]]
        outcome = module.coverage(rows, groups)
        formula_groups = [g for g in groups if g.get("x1") or g.get("x_sites") or
                          module.labels(module.molecule(g["core"]))]
        target_sites = 1 if panel_info["scenario"] == "single" else 2
        hits = [g for g in formula_groups if set(g["assignments"]) == series_ids and
                (g.get("x_sites") or int(g.get("x1", False))) == target_sites]
        foreign_controls = {number for g in formula_groups if series_ids.intersection(g["assignments"])
                            for number in g["assignments"] if number not in series_ids}
        result = {**panel_info, "rows": len(rows), "series_rows": len(series_ids), "complete_series": bool(hits),
                  "formula_count": len(formula_groups), "fixed_count": len(groups) - len(formula_groups),
                  "false_merges": sorted(foreign_controls), "exact": outcome["exact"],
                  "verified": len(outcome["verified_ids"]), "missing": outcome["missing_ids"],
                  "extras": len(outcome["extras"]), "seconds": round(monotonic() - s, 3)}
        results.append(result)
        print(panel_info["name"], f"{result['verified']}/{len(rows)}", "target", bool(hits),
              "fixed", result["fixed_count"], "false merges", len(foreign_controls),
              "seconds", result["seconds"], flush=True)
    report.write_text(json.dumps(results, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--freeze", action="store_true", help="Create the frozen input CSVs")
    parser.add_argument("--split", choices=("development", "holdout", "all"), default="all")
    parser.add_argument("--module", type=Path, help="Measure a previous copy of chemistry.py")
    parser.add_argument("--output", type=Path, help="Write the measurement JSON here")
    options = parser.parse_args()
    if options.freeze:
        freeze(options.directory)
    if options.output:
        module = chemistry
        if options.module:
            spec = importlib.util.spec_from_file_location("baseline_chemistry", options.module)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        measure(options.directory, options.split, module, options.output)


if __name__ == "__main__":
    main()

"""Compare reviewed A/B rules for one case against IP gold data using identical chemistry checks."""
import argparse
import json
from pathlib import Path

from rdkit import Chem

from markush.chemistry import coverage, import_csv, molecule


def mapped_core(groups):
    by_id = {}
    for group in groups:
        mol = molecule(group["core"])
        if mol is None:
            continue
        for atom in mol.GetAtoms():
            atom.SetAtomMapNum(0)
        key = Chem.MolToSmiles(mol, isomericSmiles=True)
        for identifier in group["assignments"]:
            by_id[identifier] = key
    return by_id


def evaluate(records, reference, trial):
    groups = trial["groups"]
    reference_sites, trial_sites = mapped_core(reference), mapped_core(groups)
    result = coverage(records, groups)
    verified = set(result["verified_ids"])
    identifiers = list(reference_sites)
    matched = [identifier for identifier in identifiers
               if trial_sites.get(identifier) == reference_sites[identifier] and identifier in verified]
    return {
        "gold_compounds": len(identifiers), "matching_skeleton_and_sites": len(matched),
        "requires_correction": len(identifiers) - len(matched),
        "review_seconds": trial["review_seconds"], "exact": result["exact"],
        "missing_ids": result["missing_ids"], "extra_structures": len(result["extras"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("gold", type=Path, help="JSON object with the manually confirmed groups.")
    parser.add_argument("a", type=Path, help="JSON object with groups and review_seconds, pure RDKit.")
    parser.add_argument("b", type=Path, help="Same format, AI-assisted.")
    args = parser.parse_args()

    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    records = import_csv(args.csv.read_bytes())
    reference = read(args.gold)["groups"]
    if not coverage(records, reference)["exact"]:
        parser.error("人工对照规则需先通过基础精确覆盖。")
    print(json.dumps({"rdkit": evaluate(records, reference, read(args.a)),
                      "ai_assisted": evaluate(records, reference, read(args.b))},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()


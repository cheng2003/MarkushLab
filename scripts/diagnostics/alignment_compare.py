"""Compare two versions of Stage 1 on frozen local inputs."""
import argparse
import importlib.util
import json
import os
import platform
from pathlib import Path

from rdkit import rdBase

from markush import chemistry
from scripts.benchmarks import ablation as ablation


def evaluate(batch, module):
    previous = ablation.chemistry
    try:
        ablation.chemistry = module
        return ablation.evaluate(batch, module.PROPOSAL_PASSES)
    finally:
        ablation.chemistry = previous


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", default=Path("instance"), type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--original-66", required=True, type=Path)
    parser.add_argument("--new-panels", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists.")
    spec = importlib.util.spec_from_file_location("baseline_chemistry", args.baseline)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    example = args.instance / "stage1-x1-acceptance" / "colleague-input.csv"
    manifest = json.loads((args.new_panels / "panels.json").read_text(encoding="utf-8"))
    batches = list(ablation.batches(args.instance, args.original_66, example))
    batches.extend(ablation.load_batch(
        "atom_new", case["split"], case["name"], args.new_panels / case["file"], manifest=case,
        references={"A": {"x_sites": 1 if case["scenario"] == "single" else 2}},
    ) for case in manifest)
    report = {
        "python": platform.python_version(),
        "rdkit": rdBase.rdkitVersion,
        "pythonhashseed": os.environ.get("PYTHONHASHSEED"),
        "baseline_sha256": ablation.sha(args.baseline.read_bytes()),
        "current_sha256": ablation.sha(Path(chemistry.__file__).read_bytes()),
        "current_modules_sha256": ablation.chemistry_module_hashes(),
        "results": [],
    }
    for batch in batches:
        before = evaluate(batch, baseline)
        after = evaluate(batch, chemistry)
        report["results"].append({
            **{key: batch[key] for key in ("suite", "split", "name", "file", "sha256", "stereo")},
            "baseline": before,
            "current": after,
        })
        print(batch["suite"], batch["name"],
              f"{before['formulas']}+{before['fixed']} -> {after['formulas']}+{after['fixed']}",
              f"{after['verified']}/{after['valid']}", flush=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()

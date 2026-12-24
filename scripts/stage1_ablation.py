"""Measure the contribution of Stage 1 refinements using only frozen local inputs."""
import argparse
import hashlib
import json
import platform
import os
from collections import Counter
from datetime import datetime
from itertools import combinations
from pathlib import Path
from time import perf_counter

from rdkit import Chem, rdBase

from markush import chemistry


def sha(data):
    return hashlib.sha256(data).hexdigest()


def chemistry_module_hashes():
    """Record the extracted implementations alongside the original public-module digest."""
    root = Path(chemistry.__file__).parent
    sources = [root / name for name in ("chemistry.py", "formulas/shared_layout.py")]
    sources.extend((root / "chem").glob("*.py"))
    sources.append(root / "linked_r_batch.py")
    sources.extend((root / "substituents/matching").glob("linked_*.py"))
    return {source.relative_to(root).as_posix(): sha(source.read_bytes()) for source in sorted(sources)}


def load_batch(suite, split, name, path, *, manifest=None, keep_stereo=False, references=None):
    raw = path.read_bytes()
    digest = sha(raw)
    if manifest and digest != manifest["sha256"]:
        raise ValueError(f"Frozen input checksum does not match: {path.name}")
    rows = chemistry.import_csv(raw)
    if keep_stereo:
        for row in rows:
            if row["problems"] == ["unspecified_stereo"]:
                row["warnings"], row["problems"] = row["problems"], []
    return {"suite": suite, "split": split, "name": name, "file": path.name, "sha256": digest,
            "stereo": "as_supplied" if keep_stereo else "pending_if_unspecified", "rows": rows,
            "references": references or {}}


def batches(root, original, example):
    yield load_batch("local", "regression", "original-66", original, keep_stereo=True)
    yield load_batch("local", "regression", "example-1", example, references={"*": {"x_sites": 1}})
    for suite in ("mixed", "atom", "bridge"):
        directory = root / f"stage1-{suite}-benchmark"
        manifest = json.loads((directory / "panels.json").read_text(encoding="utf-8"))
        for case in manifest:
            if suite == "mixed":
                refs = {"A": {}, "B": {}}
            elif suite == "atom":
                refs = {"A": {"x_sites": 1 if case["scenario"] == "single" else 2}}
            else:
                core = Chem.DeleteSubstructs(chemistry.molecule(case["expected_core"]), Chem.MolFromSmarts("[#0]"))
                Chem.SanitizeMol(core)
                refs = {"A": {"bridge_core": core}}
            yield load_batch(suite, case["split"], case["name"], directory / case["file"],
                             manifest=case, references=refs)
    directory = root / "stage1-public-benchmark"
    for source in sorted(directory.glob("*-sources.json")):
        name = source.name.removesuffix("-sources.json")
        manifest = json.loads(source.read_text(encoding="utf-8"))
        refs = {label: {"motif": Chem.MolFromSmarts(value["smarts"])} for label, value in manifest["expected"].items()}
        yield load_batch("public", "development" if name == "development" else "historical_holdout", name,
                         directory / f"{name}.csv", manifest=manifest, keep_stereo=True, references=refs)


def geometry_matches(group, reference):
    if "x_sites" in reference:
        return chemistry.atom_variable_count(group) == reference["x_sites"]
    core = chemistry.molecule(group["core"])
    if "motif" in reference:
        return core.HasSubstructMatch(reference["motif"])
    if "bridge_core" in reference:
        expected = reference["bridge_core"]
        return (len(Chem.GetMolFrags(core)) == len(Chem.GetMolFrags(expected)) and
                core.HasSubstructMatch(expected) and all(
                    any(len(chemistry.labels(fragment)) == 2 for part in parts if (fragment := chemistry.molecule(part)))
                    for parts in group["assignments"].values()))
    return True


def score_series(rows, groups, references):
    expected = {label: {row["id"] for row in rows if not row["problems"] and
                        (label == "*" or row["id"].startswith(label))} for label in references}
    members = {number: ("series", label) for label, numbers in expected.items() for number in numbers}
    observed = [(group, set(group["assignments"])) for group in groups]
    merged = [sorted(ids) for _, ids in observed if len({members.get(number, ("control", number)) for number in ids}) > 1]
    series = {}
    for label, ids in expected.items():
        touched = [(group, actual) for group, actual in observed if actual & ids]
        series[label] = {"members": len(ids), "groups_touched": len(touched), "split": len(touched) > 1,
                         "intact": any(actual == ids for _, actual in touched),
                         "reference_match": any(actual == ids and geometry_matches(group, references[label])
                                                for group, actual in touched)}
    return {"series": series, "false_merges": merged}


def group_signature(group):
    data = {key: value for key, value in group.items() if key != "name"}
    return sha(json.dumps(data, sort_keys=True, ensure_ascii=False).encode())


def evaluate(batch, passes):
    rows = batch["rows"]
    previous = {}
    trace = []
    last = perf_counter()

    def record(stage, candidates):
        nonlocal previous, last
        now = perf_counter()
        present = {group_signature(group): {"ids": sorted(group["assignments"]), "method": candidate["method"]}
                   for candidate in candidates for group in candidate["groups"]}
        trace.append({"stage": stage, "seconds": round(now - last, 4),
                      "added": [present[key] for key in sorted(present.keys() - previous.keys())] if trace else [],
                      "removed": [previous[key] for key in sorted(previous.keys() - present.keys())]})
        previous = present
        last = perf_counter()

    start = perf_counter()
    with rdBase.BlockLogs():
        candidates = chemistry.propose(rows, passes=passes, trace=record)
    propose_seconds = perf_counter() - start
    groups = [group for item in candidates for group in item["groups"]]
    start = perf_counter()
    outcome = chemistry.coverage(rows, groups)
    coverage_seconds = perf_counter() - start
    keys = {row["id"]: row["key"] for row in rows}
    counts = []
    for item in candidates:
        for group in item["groups"]:
            ids = sorted(group["assignments"])
            counts.append({"ids": ids, "structures": len({keys[number] for number in ids}),
                           "r_sites": len(chemistry.labels(chemistry.molecule(group["core"]))),
                           "x_sites": chemistry.atom_variable_count(group), "method": item["method"],
                           "signature": group_signature(group)})
    formulas = sum(bool(count["r_sites"] or count["x_sites"]) for count in counts)
    scores = score_series(rows, groups, batch["references"]) if batch["references"] else None
    return {"formulas": formulas, "fixed": len(groups) - formulas, "groups": counts,
            "methods": dict(Counter(item["method"] for item in candidates)),
            "verified": len(outcome["verified_ids"]), "valid": sum(not row["problems"] for row in rows),
            "missing_ids": outcome["missing_ids"], "extra_count": len(outcome["extras"]),
            "issue_count": len(outcome["issues"]), "pending_ids": [item["id"] for item in outcome["pending"]],
            "stereo_warnings": len(outcome["unspecified_stereo_ids"]), "coverage_truncated": outcome["truncated"],
            "propose_seconds": round(propose_seconds, 4), "coverage_seconds": round(coverage_seconds, 4),
            "validation_fallback": next((item["validation_fallback"] for item in candidates if "validation_fallback" in item), None),
            "reference": scores, "trace": trace}


def configurations(full_factorial):
    stages = chemistry.PROPOSAL_PASSES
    yield "all_on", stages
    for stage in stages:
        yield f"without_{stage}", tuple(item for item in stages if item != stage)
    if full_factorial:
        for size in range(2, len(chemistry.ABLATION_PASSES) + 1):
            for excluded in combinations(chemistry.ABLATION_PASSES, size):
                yield "without_" + "+".join(excluded), tuple(item for item in stages if item not in excluded)


def original_timings(batch, passes, initial, repeats):
    results = [initial, *(evaluate(batch, passes) for _ in range(repeats))]
    return [{**{key: result[key] for key in ("propose_seconds", "coverage_seconds", "formulas", "fixed")},
             "matches_first_grouping": result["groups"] == initial["groups"]} for result in results]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original-66", type=Path, required=True)
    parser.add_argument("--instance", type=Path, default=Path("instance"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--all-combinations", action="store_true", help="Test all sixteen combinations of the four refinements")
    parser.add_argument("--timing-repeats", type=int, default=0, help="Extra runs of the original 66-record batch in each configuration")
    options = parser.parse_args()
    if options.output.exists():
        parser.error("Output already exists.")
    if options.timing_repeats < 0:
        parser.error("Timing repeats must be nonnegative.")
    example = options.instance / "stage1-x1-acceptance" / "colleague-input.csv"
    inputs = list(batches(options.instance, options.original_66, example))
    if len(inputs[0]["rows"]) != 66 or len(inputs[1]["rows"]) != 43:
        parser.error("Incorrect local regression files. Expected the 66- and 43-record batches.")
    included = [{**{k: v for k, v in batch.items() if k not in ("rows", "references")}, "rows": len(batch["rows"])}
                for batch in inputs]
    report = {"started": datetime.now().astimezone().isoformat(), "python": platform.python_version(),
              "rdkit": rdBase.rdkitVersion, "pythonhashseed": os.environ.get("PYTHONHASHSEED"),
              "chemistry_sha256": sha(Path(chemistry.__file__).read_bytes()), "script_sha256": sha(Path(__file__).read_bytes()),
              "chemistry_modules_sha256": chemistry_module_hashes(),
              "inputs": included, "configurations": {}}
    for name, enabled in configurations(options.all_combinations):
        results = [evaluate(batch, enabled) for batch in inputs]
        report["configurations"][name] = {"passes": enabled, "results": results,
                                         "original_66_timings": original_timings(inputs[0], enabled, results[0], options.timing_repeats)}
        matched = sum(sum(item["reference_match"] for item in result["reference"]["series"].values())
                      for result in results if result["reference"])
        print(f"{name}: {matched} reference matches, {results[0]['formulas']} formulas and "
              f"{results[0]['fixed']} fixed for original-66 in {results[0]['propose_seconds']:.2f}s", flush=True)
    with options.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()

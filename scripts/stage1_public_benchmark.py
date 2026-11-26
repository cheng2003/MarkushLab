"""Compare finite structure grouping on compounds retrieved from PubChem by name."""
import argparse
import csv
import hashlib
import importlib.util
import io
import json
import urllib.parse
import urllib.request
from pathlib import Path
from time import monotonic, sleep

from rdkit import Chem, rdBase

from markush import chemistry


PUG = "https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name"
PANELS = {
    "development": [
        ("sulfonamides", "Nc1ccc(S(=O)(=O)N)cc1",
         ("sulfadiazine", "sulfamerazine", "sulfamethazine", "sulfamethizole", "sulfamethoxazole")),
        ("benzodiazepinones", "O=C1CN=C(c2ccccc2)c2cc(Cl)ccc2N1",
         ("diazepam", "nordazepam", "oxazepam", "lorazepam", "temazepam", "prazepam")),
    ],
    "holdout": [
        ("aryloxypropanolamines", "[c]-OCC(O)CN",
         ("atenolol", "acebutolol", "bisoprolol", "metoprolol", "propranolol", "pindolol")),
        ("barbiturates", "O=C1NC(=O)NC(=O)C1",
         ("barbital", "phenobarbital", "pentobarbital", "amobarbital", "secobarbital")),
    ],
    "blind-a": [
        ("fluoroquinolones", "O=C(O)c1cnc2ccc(F)cc2c1=O",
         ("ciprofloxacin", "norfloxacin", "pefloxacin", "enrofloxacin", "lomefloxacin")),
        ("phenothiazines", "c1ccc2Sc3ccccc3Nc2c1",
         ("promazine", "chlorpromazine", "triflupromazine", "prochlorperazine", "perphenazine", "trifluoperazine")),
    ],
    "blind-b": [
        ("xanthines", "O=c1nc(=O)c2ncnc2n1",
         ("caffeine", "theophylline", "theobromine", "paraxanthine", "pentoxifylline", "doxofylline")),
        ("anilinoquinazolines", "c1ccc(Nc2ncnc3ccccc23)cc1",
         ("gefitinib", "erlotinib", "afatinib", "vandetanib", "lapatinib")),
    ],
    "blind-c": [
        ("benzimidazole-sulfoxides", "c1ccc2nc(S(=O)Cc3ccccn3)nc2c1",
         ("omeprazole", "lansoprazole", "pantoprazole", "rabeprazole", "ilaprazole")),
        ("steroidal-estrogens", "Oc1ccc2c(c1)CCC1CCCCC21",
         ("estradiol", "alpha-estradiol", "estrone", "estriol", "ethinylestradiol")),
    ],
    "blind-d": [
        ("aryloxycarboxylates", "O=C(O)C(Oc1ccccc1)(C)C",
         ("clofibrate", "clofibric acid", "fenofibrate", "fenofibric acid", "ciprofibrate")),
        ("thiazolidinediones", "O=C1NC(=O)SC1Cc1ccccc1",
         ("rosiglitazone", "pioglitazone", "troglitazone", "ciglitazone", "lobeglitazone")),
    ],
    "blind-e": [
        ("catecholphenethylamines", "NCCc1ccc(O)c(O)c1",
         ("dopamine", "norepinephrine", "epinephrine", "isoproterenol", "dobutamine")),
        ("dihydropyridines", "O=CC1=C(C)NC(C)=C(C=O)C1",
         ("nifedipine", "nisoldipine", "nitrendipine", "nicardipine", "felodipine", "nimodipine")),
    ],
    "blind-f": [
        ("triptan-indoles", "c1ccc2[nH]ccc2c1",
         ("sumatriptan", "zolmitriptan", "rizatriptan", "almotriptan", "eletriptan")),
        ("benzimidazole-carbamates", "COC(=O)Nc1nc2ccccc2[nH]1",
         ("albendazole", "fenbendazole", "oxfendazole", "mebendazole", "flubendazole")),
    ],
}
CONTROLS = {
    "development": ("gabapentin", "caffeine"),
    "holdout": ("acetaminophen", "nicotinamide"),
    "blind-a": ("acetazolamide", "carbamazepine"),
    "blind-b": ("allopurinol", "benzamide"),
    "blind-c": ("ranitidine", "testosterone"),
    "blind-d": ("gemfibrozil", "tolbutamide"),
    "blind-e": ("phenylephrine", "nicotinamide"),
    "blind-f": ("indole-3-acetic acid", "thiabendazole"),
}


def fetch(name):
    url = f"{PUG}/{urllib.parse.quote(name)}/property/Title,SMILES/JSON"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=12) as response:
                properties = json.load(response)["PropertyTable"]["Properties"]
            row, = properties
            return {"name": name, "cid": row["CID"], "title": row["Title"], "smiles": row["SMILES"], "url": url}
        except (TimeoutError, OSError):
            if attempt >= 2:
                raise
            sleep(1 + attempt)


def freeze(root, requested_split, cached):
    root.mkdir(parents=True, exist_ok=True)
    for split, panels in PANELS.items():
        if requested_split and split != requested_split:
            continue
        metadata = {"records": [], "expected": {}}
        def record_for(name):
            if name.casefold() not in cached:
                row = fetch(name)
                sleep(.25)
                return row
            row = cached[name.casefold()]
            return {"name": name, "cid": row["CID"], "title": row["Title"], "smiles": row["SMILES"],
                    "url": f"https://pubchem.ncbi.nlm.nih.gov/compound/{row['CID']}"}

        for label, (family, smarts, names) in zip("AB", panels, strict=True):
            query = Chem.MolFromSmarts(smarts)
            assert query is not None
            metadata["expected"][label] = {"family": family, "smarts": smarts}
            for name in names:
                record = record_for(name)
                assert chemistry.molecule(record["smiles"]).HasSubstructMatch(query), name
                metadata["records"].append({"id": f"{label}-{name}", **record})
        for name in CONTROLS[split]:
            metadata["records"].append({"id": f"D-{name}", **record_for(name)})

        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(("id", "SMILES"))
        writer.writerows((record["id"], record["smiles"]) for record in metadata["records"])
        data = buffer.getvalue().encode()
        rows = chemistry.import_csv(data)
        assert all(not row["problems"] or row["problems"] == ["unspecified_stereo"] for row in rows)
        assert len({row["key"] for row in rows}) == len(rows)
        metadata["sha256"] = hashlib.sha256(data).hexdigest()
        with (root / f"{split}.csv").open("xb") as file:
            file.write(data)
        (root / f"{split}-sources.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        print("Frozen", split, len(rows), "public records", flush=True)


def evaluate(root, split, engine, output):
    metadata = json.loads((root / f"{split}-sources.json").read_text(encoding="utf-8"))
    data = (root / f"{split}.csv").read_bytes()
    assert hashlib.sha256(data).hexdigest() == metadata["sha256"]
    rows = engine.import_csv(data)
    # Evaluate the published structure representations as supplied.
    for row in rows:
        if row["problems"] == ["unspecified_stereo"]:
            row["warnings"], row["problems"] = row["problems"], []
    start = monotonic()
    with rdBase.BlockLogs():
        groups = [group for candidate in engine.propose(rows) for group in candidate["groups"]]
    whole = engine.coverage(rows, groups)
    mixed = [sorted(group["assignments"]) for group in groups
             if len({number[0] if number[0] in "AB" else number for number in group["assignments"]}) > 1]
    cases = {}
    for label, reference in metadata["expected"].items():
        ids = {row["id"] for row in rows if row["id"][0] == label}
        motif = Chem.MolFromSmarts(reference["smarts"])
        candidate_groups = [group for group in groups if ids.intersection(group["assignments"])]
        cases[reference["family"]] = {
            "rows": len(ids), "groups": [sorted(group["assignments"]) for group in candidate_groups],
            "series_intact": any(ids == set(group["assignments"]) for group in candidate_groups),
            "complete": any(ids == set(group["assignments"]) and
                            engine.molecule(group["core"]).HasSubstructMatch(motif) for group in candidate_groups),
        }
    result = {"split": split, "rows": len(rows), "cases": cases, "mixed_groups": mixed, "exact": whole["exact"],
              "verified": len(whole["verified_ids"]), "missing": whole["missing_ids"], "extras": len(whole["extras"]),
              "unspecified_stereo": whole["unspecified_stereo_ids"], "seconds": round(monotonic() - start, 3)}
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(split, "correct series", sum(case["complete"] for case in cases.values()), "/", len(cases),
          "verified", result["verified"], "of", len(rows), "mixed", len(mixed), "seconds", result["seconds"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--split", choices=PANELS)
    parser.add_argument("--module", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--properties", type=Path, help="Reuse a PubChem PUG REST property-table JSON")
    args = parser.parse_args()
    if args.freeze:
        properties = json.loads(args.properties.read_text(encoding="utf-8"))["PropertyTable"]["Properties"] if args.properties else []
        freeze(args.directory, args.split, {row["Title"].casefold(): row for row in properties if row.get("Title")})
    if args.output:
        engine = chemistry
        if args.module:
            spec = importlib.util.spec_from_file_location("baseline_chemistry", args.module)
            engine = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(engine)
        evaluate(args.directory, args.split or "development", engine, args.output)


if __name__ == "__main__":
    main()

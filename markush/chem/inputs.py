"""Read molecule batches and preserve identifiers, duplicates and input errors."""
from markush.errors import InvalidInput
import csv
import io
from collections import Counter
from rdkit import Chem, rdBase


MAX_ROWS = 1000
MOLECULE_ID_HEADERS = ("no.", "id", "编号", "no", "分子编号")


def molecule(smiles):
    params = Chem.SmilesParserParams()
    params.parseName = False
    with rdBase.BlockLogs():
        return Chem.MolFromSmiles(smiles, params) if smiles else None


def identity(mol):
    mol = Chem.Mol(mol)
    for atom in mol.GetAtoms():
        atom.SetAtomMapNum(0)
    mol = Chem.RemoveHs(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)


def import_csv(data, *, retain_unspecified=False):
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), strict=True)
        headers = [(key, key.strip().casefold()) for key in (reader.fieldnames or [])]
        id_columns = [key for key, normalized in headers if normalized in MOLECULE_ID_HEADERS]
        smiles_columns = [key for key, normalized in headers if normalized == "smiles"]
        for name, columns in (("编号", id_columns), ("SMILES", smiles_columns)):
            if len(columns) > 1:
                raise InvalidInput(f"CSV 表头有重复的{name}列，请保留一列。")
        if not id_columns or not smiles_columns:
            raise InvalidInput("CSV 表头需包含 no.（或 id / 编号）和 SMILES。")
        id_key, = id_columns
        smiles_key, = smiles_columns
        def rows():
            for row in reader:
                if None in row:
                    raise InvalidInput(f"第 {reader.line_num} 行存在多余列，请检查引号和分隔符。")
                yield reader.line_num, row.get(id_key) or "", row.get(smiles_key) or ""

        return validate_molecule_rows(rows(), source="CSV", retain_unspecified=retain_unspecified)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise InvalidInput("请使用 UTF-8 编码的标准 CSV。") from exc


def validate_molecule_rows(rows, *, source, retain_unspecified):
    records = []
    for line, number, raw in rows:
        if len(records) >= MAX_ROWS:
            raise InvalidInput(f"单批最多 {MAX_ROWS} 行。")
        number, raw = number.strip(), raw.strip()
        if len(number) > 100 or len(raw) > 4000:
            raise InvalidInput(f"第 {line} 行编号或结构超长。")
        mol = molecule(raw)
        problems = []
        if not number:
            problems.append("missing_id")
        if not raw:
            problems.append("blank_smiles")
        elif not mol or not mol.GetNumAtoms():
            problems.append("invalid_smiles")
        else:
            if len(Chem.GetMolFrags(mol)) > 1:
                problems.append("multiple_components")
            if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
                problems.append("query_atom_in_input")
            if mol.GetStereoGroups():
                problems.append("enhanced_stereo")
            if any(s.specified == Chem.StereoSpecified.Unspecified for s in Chem.FindPotentialStereo(mol)):
                problems.append("unspecified_stereo")
        records.append({"id": number, "line": line, "raw": raw,
                        "key": identity(mol) if mol else None, "problems": problems})
    if not records:
        raise InvalidInput(f"{source} 中没有分子。")
    counts = Counter(row["id"] for row in records)
    for row in records:
        if counts[row["id"]] > 1:
            row["problems"].append("duplicate_id")
        if retain_unspecified and "unspecified_stereo" in row["problems"]:
            row["problems"].remove("unspecified_stereo")
            row["warnings"] = ["unspecified_stereo"]
    return records

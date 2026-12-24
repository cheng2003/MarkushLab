"""Prepare the explicitly authorized, de-identified input to a scaffold refinement."""
import re
from unicodedata import normalize

from rdkit import DataStructs
from rdkit.Chem import rdFingerprintGenerator

from markush.chemistry import identity, molecule


MAX_SAMPLES = 24
MAX_INSTRUCTION = 300


def check_instruction(instruction, identifiers):
    """Catch common accidental pastes. Free text is explicitly shared, never assumed anonymous."""
    if not isinstance(instruction, str) or len(instruction) > MAX_INSTRUCTION:
        raise ValueError(f"通式调整要求限 {MAX_INSTRUCTION} 字。")
    text = instruction.strip()
    if not text:
        return ""
    normalized = normalize("NFKC", text).casefold()
    if (re.search(r"://|[a-z]:[/\\]|\\\\|(?:^|[\s:=])(?:\.{1,2}|~)?[/\\]|[\w.+-]+@[\w.-]+|"
                  r"\.(?:csv|xlsx?|docx?|pdf|sdf|mol|cdx|smi|png)(?![a-z])|"
                  r"项目名|项目代号|编号\s*[:=]|文件名|密码|api[ _-]?key", normalized)
            or any(len(k) > 2 and not re.fullmatch(r"[RXL]\d+", k, re.I)
                   and normalize("NFKC", k).casefold() in normalized for k in identifiers)):
        raise ValueError("只填写结构调整要求，请移除编号、路径、项目名称和联系方式。")
    return text


def representative_smiles(records, compact):
    """Choose actual distinct structures, with deterministic size/ring extremes and diversity.

    The complete list stays in the local validator. Every string for the model
    must match an imported canonical structure, never an original CSV field.
    """
    keys = [row.get("key") for row in records]
    ids = {row.get("id") for row in records}
    if (not records or len(ids) != len(records) or not all(isinstance(k, str) and k for k in ids)
            or any(r.get("problems") for r in records) or not all(isinstance(k, str) and k for k in keys)):
        raise ValueError("请先处理本批输入异常，再请求骨架建议。")
    unique = sorted(set(keys))
    if len(unique) < 2:
        raise ValueError("当前批次只有一种结构，无需请求骨架建议。")
    sample = compact and len(unique) > MAX_SAMPLES
    generator = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048, includeChirality=True)
    sizes, rings, fingerprints = [], [], []
    for key in unique:
        mol = molecule(key)
        if mol is None or identity(mol) != key:
            raise ValueError("结构记录与标准结构不一致，请先重新核验。")
        if sample:
            sizes.append(mol.GetNumHeavyAtoms())
            rings.append(max(map(len, mol.GetRingInfo().AtomRings()), default=0))
            fingerprints.append(generator.GetFingerprint(mol))
    if not sample:
        return (unique if compact else keys), len(unique)

    # Keep rare size/closure variations even where local circular environments are identical.
    order = sorted(range(len(unique)), key=sizes.__getitem__)
    selected = list(dict.fromkeys([
        order[len(order) // 2], order[0], order[-1],
        min(order, key=rings.__getitem__), max(order, key=rings.__getitem__),
    ]))
    nearest = [0.0] * len(unique)
    size_gap = [float("inf")] * len(unique)
    for i in range(MAX_SAMPLES - 1):
        scores = DataStructs.BulkTanimotoSimilarity(fingerprints[selected[i]], fingerprints)
        nearest = list(map(max, nearest, scores))
        size_gap = [min(gap, abs(size - sizes[selected[i]])) for gap, size in zip(size_gap, sizes)]
        if i + 1 == len(selected):
            selected.append(min((j for j in order if j not in selected), key=lambda j: (nearest[j], -size_gap[j])))
    return [unique[i] for i in selected], len(unique)

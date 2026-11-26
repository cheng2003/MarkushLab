"""On-demand Stage 1 scaffolds from CodeBuddy and local attachment verification."""
import csv
import io
import json
import os
import re
import shutil
import subprocess
import time
from collections import Counter
from pathlib import Path

from pydantic import Field, ValidationError
from rdkit import Chem, rdBase

from .chemistry import (
    ELEMENT_VALUES, atom_variable_positions, labels, molecule, rebuild, validate_core_components,
)
from .contracts import Strict
from .total_formula import (
    MAX_MATCHES, MAX_SITES, checked_total_candidate, cut_fragments, find_placements,
)


JOB_KIND = "total_formula_assisted"
MODEL = "deepseek-v4.1-flash"
RUNNER = Path(__file__).resolve().parents[1] / "integrations" / "codebuddy-stage1" / "query.mjs"
PROMPT = """这些是分子的 CSV。找一个具有实质共同结构、能覆盖所有分子的 Markush 骨架。只交骨架和连接位，片段与组合由本地程序提取。优先保留各分子共同的环系，并保留立体信息。
只输出一个 JSON 对象，包含 core（带 [*:1]、[*:2] 等 R 连接端编号的标准 SMILES）。若两个固定部分通过可变桥链连接，core 可以用点号分开，R 标签标明连接方向。
若芳香环内的原子在 CH 与 N 之间变化，用 [cH:1] 标记，并加 "x_sites":1 和 "atom_choices":{"X1":["CH","N"]}。R 位与 X 位分别编号。环外原子不能写成小写芳香原子；[cH:1] 必须在芳香环的闭合路径上。输出前检查骨架本身是有效的 SMILES。
只输出这个 JSON，不输出取代基、组合、分子清单或解释，也不调用工具。如果无法给出合适的整批通式，输出 {}。
"""


class CandidateLayout(Strict):
    core: str = Field(min_length=1, max_length=4000)
    x_sites: int = Field(0, ge=0, le=12)
    atom_choices: dict[str, list[str]] | None = None


class LayoutError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def rejected(code, message, **details):
    return {"status": "no_candidate", "message": message, "diagnostic": {"code": code, **details}}


def invalid_core_error(core_text):
    with rdBase.BlockLogs():
        raw = Chem.MolFromSmiles(core_text, sanitize=False)
        if raw is None:
            return LayoutError("core_syntax", "模型返回的骨架 SMILES 存在语法错误。")
        Chem.GetSymmSSSR(raw)
        for atom in raw.GetAtoms():
            if atom.GetIsAromatic() and not atom.IsInRing():
                position = f"X{atom.GetAtomMapNum()}" if atom.GetAtomMapNum() else f"第 {atom.GetIdx() + 1} 个原子"
                return LayoutError("core_aromaticity",
                                   f"模型把环外的 {position} 标成了芳香原子，骨架无效。")
        try:
            Chem.SanitizeMol(raw)
        except Chem.AtomValenceException:
            return LayoutError("core_valence", "模型骨架中有原子的化合价不合法。")
        except (Chem.KekulizeException, Chem.AtomKekulizeException):
            return LayoutError("core_aromaticity", "模型骨架的芳香环无法通过价键校验。")
        except (ValueError, RuntimeError):
            pass
    return LayoutError("invalid_core", "模型返回的骨架 SMILES 未通过化学结构校验。")


def available():
    return (bool(os.environ.get("WORKBUDDY_API_KEY", "").strip()) and bool(shutil.which("node"))
            and (RUNNER.parent / "node_modules" / "@tencent-ai" / "agent-sdk" / "package.json").is_file())


def request_layout(records):
    node = shutil.which("node")
    key = os.environ.get("WORKBUDDY_API_KEY", "").strip()
    if not node or not key or not available():
        raise ValueError("WorkBuddy 模型依赖或访问密钥尚未配置。")
    buffer = io.StringIO()
    rows = csv.writer(buffer, lineterminator="\n")
    rows.writerow(("id", "SMILES"))
    rows.writerows((i, row["key"]) for i, row in enumerate(records, 1))
    # The shell and the process command line never contain credentials or structures.
    env = {name: value for name, value in os.environ.items()
           if not name.upper().startswith(("WORKBUDDY_", "CODEBUDDY_", "DEEPSEEK_", "ANTHROPIC_", "OPENAI_"))}
    env["MARKUSH_STAGE1_SDK_KEY"] = key
    reply = subprocess.run(
        [node, str(RUNNER)], input=json.dumps({"prompt": PROMPT + "\n" + buffer.getvalue()}, ensure_ascii=False),
        cwd=RUNNER.parent, env=env, text=True, encoding="utf-8", errors="replace",
        capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
    )
    if reply.returncode != 0:
        raise ValueError("WorkBuddy 未能完成模型调用，请检查服务和额度后再试。")
    try:
        payload = json.loads(reply.stdout)
        if payload.get("model") != MODEL:
            raise ValueError
        output = payload["output"].strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", output, flags=re.I)
        proposal = json.loads(text)
        candidate = CandidateLayout.model_validate(proposal) if proposal != {} else None
    except (AttributeError, KeyError, TypeError, ValueError, ValidationError):
        raise ValueError("WorkBuddy 未返回可读取的骨架 JSON。") from None
    return candidate, {key: payload[key] for key in ("model", "seconds", "usage") if key in payload}


def prepare_layout(candidate):
    core = molecule(candidate.core)
    if core is None:
        raise invalid_core_error(candidate.core)
    try:
        validate_core_components(core)
    except ValueError as exc:
        raise LayoutError("core_components", str(exc)) from None
    r_labels = labels(core, core=True)
    if not r_labels or any(count != 1 for count in r_labels.values()):
        raise LayoutError("r_labels", "模型骨架缺少 R 位，或同一个 R 位编号出现多次。")
    if len(r_labels) > MAX_SITES:
        raise LayoutError("r_site_limit", f"模型给了 {len(r_labels)} 个 R 位，超过本地核对上限 {MAX_SITES}。")
    if bool(candidate.atom_choices) != bool(candidate.x_sites):
        raise LayoutError("x_options", "模型未明确给出所有 X 位的元素取值。")
    try:
        x_atoms = atom_variable_positions(core, candidate.x_sites, atom_choices=candidate.atom_choices)
    except ValueError as exc:
        raise LayoutError("x_options", str(exc)) from None
    tagged = {a.GetIdx() for a in core.GetAtoms() if a.GetAtomicNum() and a.GetAtomMapNum()}
    if tagged != {a.GetIdx() for a in x_atoms.values()}:
        raise LayoutError("x_labels", "模型骨架存在未定义的 X 位编号。")

    bare = Chem.RWMol(core)
    fixed_indexes = {atom.GetIdx(): index for index, atom in enumerate(a for a in core.GetAtoms() if a.GetAtomicNum())}
    site_labels, site_counts = {}, Counter()
    for atom in core.GetAtoms():
        if atom.GetAtomicNum():
            continue
        if (not atom.GetAtomMapNum() or atom.GetDegree() != 1
                or not atom.GetNeighbors()[0].GetAtomicNum()):
            raise LayoutError("r_attachment", "每个 R 位都需要编号，并且只连接一个骨架原子。")
        index = fixed_indexes[atom.GetNeighbors()[0].GetIdx()]
        key = (index, str(atom.GetBonds()[0].GetBondType()))
        site_labels[(*key, site_counts[key])] = atom.GetAtomMapNum()
        site_counts[key] += 1
    for atom in reversed(list(core.GetAtoms())):
        if not atom.GetAtomicNum():
            bare.RemoveAtom(atom.GetIdx())
    # This graph is a substructure query, not an isolated compound. Removing an
    # R port can leave neutral aromatic N with an open valence in the query.
    bare.UpdatePropertyCache(strict=False)
    Chem.GetSymmSSSR(bare)

    values = {}
    for site, atom in x_atoms.items():
        index = fixed_indexes[atom.GetIdx()]
        choices = {ELEMENT_VALUES[value]: value for value in candidate.atom_choices[f"X{site}"]}
        values[site] = (index, choices)
        pattern = ",".join(f"#{number}" for number in sorted(choices))
        aromatic = "a" if atom.GetIsAromatic() else "A"
        bare.ReplaceAtom(index, Chem.AtomFromSmarts(f"[{pattern};{aromatic}]"))
    return bare, site_labels, values


def verify_layout(records, proposed):
    template, site_labels, values = prepare_layout(proposed)
    group = {"name": "模型辅助唯一通式", **proposed.model_dump(exclude_none=True),
             "assignments": {}, "combinations": None}
    if not proposed.x_sites:
        group.pop("x_sites")
    until = time.monotonic() + 40
    for row in records:
        if time.monotonic() >= until:
            return {"status": "search_limited", "message": "本地核对达到搜索上限。",
                    "diagnostic": {"code": "search_limited", "input_id": row["id"]}}
        original = molecule(row["key"])
        try:
            kekule = Chem.Mol(original)
            Chem.Kekulize(kekule, clearAromaticFlags=True)
        except (TypeError, ValueError, RuntimeError):
            return rejected("input_aromaticity", f"本地程序在处理编号 {row['id']} 的芳香键时出错。",
                            input_id=row["id"])
        placements = find_placements(original, kekule, template, until, MAX_MATCHES * 4, allow_empty=True)
        solutions = set()
        split_failed = False
        for pattern, matches in placements.items():
            absent_sites = site_labels.keys() - pattern
            if not pattern <= site_labels.keys() or any(key[1] != "SINGLE" for key in absent_sites):
                continue
            for order, cuts in matches:
                x_values = [f"X{site}={options[original.GetAtomWithIdx(order[index]).GetAtomicNum()]}"
                            for site, (index, options) in values.items()]
                absent = set()
                if proposed.atom_choices:
                    for key in absent_sites:
                        anchor = original.GetAtomWithIdx(order[key[0]])
                        if anchor.GetIsAromatic() and anchor.GetAtomicNum() == 7 and anchor.GetDegree() == 2 and not anchor.GetTotalNumHs():
                            absent.add(key)
                try:
                    fragments = cut_fragments(kekule, order, cuts, site_labels, absent) + x_values
                except (ValueError, RuntimeError, KeyError):
                    split_failed = True
                    continue
                try:
                    same = rebuild(proposed.core, fragments, x_sites=proposed.x_sites,
                                   atom_choices=proposed.atom_choices) == row["key"]
                except ValueError:
                    continue
                if same:
                    solutions.add(tuple(sorted(fragments)))
        if len(solutions) != 1:
            if solutions:
                code, problem = "ambiguous_attachment", "存在多个可回拼的连接位分配"
            elif split_failed:
                code, problem = "fragment_split", "按模型连接位切分片段时出错"
            else:
                code, problem = "attachment_mismatch", "按模型声明的连接位无法精确回拼"
            return rejected(code, f"输入编号 {row['id']} {problem}。", input_id=row["id"])
        group["assignments"][row["id"]] = list(solutions.pop())
    alignment = {"status": "consistent", "message": "全部分子按模型声明的连接位逐条精确回拼，每条分子只得到一组取值。"}
    return checked_total_candidate(records, group, alignment) or rejected(
        "coverage_mismatch", "候选未通过整批结构集合的核对。",
    )


def suggest(records, progress):
    progress("正在等待 WorkBuddy 返回骨架", completed=0, total=2)
    candidate, details = request_layout(records)
    progress("按模型连接位提取组合并回拼", completed=1, total=2)
    if not candidate:
        return {"status": "no_candidate", "message": "模型未找到适合整批分子的唯一通式。", "model_call": details}
    try:
        with rdBase.BlockLogs():
            result = verify_layout(records, candidate)
    except LayoutError as exc:
        result = rejected(exc.code, str(exc))
    except (ValueError, RuntimeError, KeyError) as exc:
        result = rejected("local_validation_error", "本地程序在核对候选时出错，已保留候选供复查。",
                          error_type=type(exc).__name__)
    if result["status"] != "verified":
        result["candidate_layout"] = candidate.model_dump(exclude_none=True)
    return {**result, "model_call": details}

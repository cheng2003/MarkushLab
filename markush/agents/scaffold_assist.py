"""On-demand Stage 1 scaffolds from CodeBuddy and local attachment verification."""
import csv
import io
import json
import re
import time
from collections import Counter
from typing import Literal

from .coordinator import POLICIES

from pydantic import Field, ValidationError
from rdkit import Chem, rdBase

from .providers import workbuddy_sdk
from markush.chemistry import (
    ELEMENT_VALUES, atom_variable_positions, labels, molecule, rebuild, validate_core_components,
)
from markush.contracts import Strict
from .layout_sampling import check_instruction, representative_smiles
from .model_design import evaluate, model_comparison
from markush.chem.term_semantics import CandidateSearchLimit, ReconstructionUncertain
from markush.formulas.total_formula import (
    MAX_MATCHES, MAX_SITES, checked_total_candidate, cut_fragments, find_placements,
)


JOB_KIND = "total_formula_assisted"
MODEL = workbuddy_sdk.MODEL
REFINE_SECONDS = POLICIES["layout"].seconds
PROMPT = """这些是分子的 CSV。请结合整批分子的结构变化，找一个具有实质共同结构、能覆盖所有分子的 Markush 骨架；不要只根据单个代表分子、片段数量或表面相似度决定。比较取代位置、连接方向与键型、拓扑关系、官能团和完整环系，并区分共同结构、可变取代基、可选连接段及原子类型变化。只交骨架和连接位，具体片段与组合由本地程序提取。优先保留各分子共同的环系，并保留立体信息。
尽量用一个共同骨架表达整批化合物；变量位置须保持一致的结构含义。区分末端取代位点为 H、中间连接基为单键、可选或重复结构单元不存在，以及可变原子类型等情形。对于可选片段或连接基，只有在共同骨架仍能如实表达各分子的直接连接关系时才将其置为变量，不能擅自补入、删去或改写原子与键。不要因个别结构差异而排除整条输入或改变其他分子的变量含义；若一个 R 位或 X 位的差异属于不同类型，不要混作同一种变量。若两个固定部分通过可变桥链连接，core 可以用点号分开，R 标签标明连接方向。
只输出一个 JSON 对象，包含 core（带 [*:1]、[*:2] 等 R 连接端编号的标准 SMILES）。若芳香环内的原子在 CH 与 N 之间变化，用 [cH:1] 标记，并加 "x_sites":1 和 "atom_choices":{"X1":["CH","N"]}。R 位与 X 位分别编号。环外原子不能写成小写芳香原子；[cH:1] 必须在芳香环的闭合路径上。输出前检查骨架本身是有效的 SMILES。
只输出这个 JSON，不输出取代基、组合、分子清单或解释，也不调用工具。如果无法给出合适的整批通式，输出 {}。不要把不确定的连接关系伪装成已确认的通式。
"""


class CandidateLayout(Strict):
    core: str = Field(min_length=1, max_length=4000)
    x_sites: int = Field(0, ge=0, le=12)
    atom_choices: dict[str, list[str]] | None = None


class ProposedDrawing(CandidateLayout):
    strategy: Literal["rings", "linker", "boundary", "compact", "position"] | None = None
    caution: Literal["scope", "direction", "size", "stereo", "none"] = "none"

    def layout(self):
        return CandidateLayout(**self.model_dump(exclude={"strategy", "caution"}))


class ProposedDrawings(Strict):
    candidates: list[dict] = Field(max_length=3)
    local_choice: int | None = Field(default=None, strict=True, ge=1, le=4)
    focus: Literal["rings", "linker", "boundary", "compact", "position"] | None = None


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
    return workbuddy_sdk.available()


def request_layout(records, *, on_wait=None, before_send=None):
    if not available():
        raise ValueError("WorkBuddy 模型依赖或访问密钥尚未配置。")
    buffer = io.StringIO()
    rows = csv.writer(buffer, lineterminator="\n")
    rows.writerow(("id", "SMILES"))
    rows.writerows((i, row["key"]) for i, row in enumerate(records, 1))
    return _request(PROMPT + "\n" + buffer.getvalue(), time.monotonic() + REFINE_SECONDS, on_wait,
                    before_send=before_send)


def _unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate model response field")
    return data


def _request(prompt, deadline, on_wait, *, before_send=None, compare=False):
    try:
        output, details = workbuddy_sdk.complete(
            prompt,
            system_prompt="Return a short JSON object from the supplied SMILES.",
            profile="layout", timeout=REFINE_SECONDS, deadline=deadline, retries=0,
            model=MODEL,
            priority=workbuddy_sdk.PRIORITY_USER_JOB,
            on_wait=on_wait,
            before_send=before_send,
        )
    except workbuddy_sdk.WorkBuddySDKError as exc:
        raise ValueError(str(exc)) from None
    try:
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", output.strip(), flags=re.I)
        if len(text) > 24000:
            raise ValueError("response size")
        proposal = json.loads(text, object_pairs_hook=_unique_object)
        if compare and isinstance(proposal, dict) and "candidates" in proposal:
            candidate = ProposedDrawings.model_validate(proposal)
        else:
            candidate = CandidateLayout.model_validate(proposal) if proposal != {} else None
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError, ValidationError):
        raise ValueError("WorkBuddy 未返回可读取的骨架 JSON。") from None
    return candidate, details


def prepare_layout(candidate):
    core = molecule(candidate.core)
    if core is None:
        raise invalid_core_error(candidate.core)
    try:
        validate_core_components(core)
    except ValueError as exc:
        raise LayoutError("core_components", str(exc)) from None
    try:
        r_labels = labels(core, core=True)
    except ValueError as exc:
        raise LayoutError("r_attachment", str(exc)) from None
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


def _limited(reason="timeout", identifier=None):
    diagnostic = {"code": "search_limited", "reason": reason}
    if identifier is not None:
        diagnostic["input_id"] = identifier
    return {"status": "search_limited", "message": "本地核对未完成，不能确定连接位是否唯一。请核对候选骨架。",
            "diagnostic": diagnostic}


def verify_layout(records, proposed, *, deadline=None):
    template, site_labels, values = prepare_layout(proposed)
    group = {"name": "AI 辅助单一通式", **proposed.model_dump(exclude_none=True),
             "assignments": {}, "combinations": None}
    if not proposed.x_sites:
        group.pop("x_sites")
    until = time.monotonic() + 40
    if deadline is not None:
        until = min(until, deadline)
    for row in records:
        if time.monotonic() >= until:
            return _limited(identifier=row["id"])
        original = molecule(row["key"])
        try:
            kekule = Chem.Mol(original)
            Chem.Kekulize(kekule, clearAromaticFlags=True)
        except (TypeError, ValueError, RuntimeError):
            return rejected("input_aromaticity", f"本地程序在处理编号 {row['id']} 的芳香键时出错。",
                            input_id=row["id"])
        diagnostics = {}
        placements = find_placements(original, kekule, template, until, MAX_MATCHES * 4, allow_empty=True,
                                     diagnostics=diagnostics)
        if diagnostics.get("reason") in {"timeout", "match_limit"}:
            return _limited(diagnostics["reason"], row["id"])
        solutions = set()
        split_failed = False
        for pattern, matches in placements.items():
            absent_sites = site_labels.keys() - pattern
            if not pattern <= site_labels.keys() or any(key[1] != "SINGLE" for key in absent_sites):
                continue
            for order, cuts in matches:
                if time.monotonic() >= until:
                    return _limited(identifier=row["id"])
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
                                   atom_choices=proposed.atom_choices, input_key=row["key"]) == row["key"]
                except (CandidateSearchLimit, ReconstructionUncertain):
                    return _limited("unresolved", row["id"])
                except ValueError:
                    continue
                if same:
                    solutions.add(tuple(sorted(fragments)))
        if time.monotonic() >= until:
            return _limited(identifier=row["id"])
        if split_failed:
            return rejected("fragment_split", f"编号 {row['id']} 有连接方式未完成本地切分，不能确认唯一归属。",
                            input_id=row["id"])
        if len(solutions) != 1:
            if solutions:
                code, problem = "ambiguous_attachment", "存在多个可回拼的连接位分配"
            else:
                code, problem = "attachment_mismatch", "按模型声明的连接位无法精确回拼"
            return rejected(code, f"输入编号 {row['id']} {problem}。", input_id=row["id"])
        group["assignments"][row["id"]] = list(solutions.pop())
    alignment = {"status": "consistent", "message": "全部分子按模型声明的连接位逐条精确回拼，每条分子只得到一组取值。"}
    return checked_total_candidate(records, group, alignment) or rejected(
        "coverage_mismatch", "候选未通过整批结构集合的核对。",
    )


def suggest(records, progress, *, before_send=None):
    progress("正在等待 WorkBuddy 返回骨架", completed=0, total=2)
    candidate, details = request_layout(
        records,
        on_wait=lambda ahead: progress(f"排队等待 AI 通道（前方 {ahead} 个任务）", completed=0, total=2),
        before_send=before_send,
    )
    progress("按模型连接位提取组合并回拼", completed=1, total=2)
    if not candidate:
        return {"status": "no_candidate", "message": "AI 未找到适用于全部分子的单一通式。", "model_call": details}
    return {**_check(records, candidate), "model_call": details}


def _check(records, candidate, *, deadline=None):
    try:
        with rdBase.BlockLogs():
            result = (verify_layout(records, candidate) if deadline is None
                      else verify_layout(records, candidate, deadline=deadline))
    except LayoutError as exc:
        result = rejected(exc.code, str(exc))
    except (ValueError, RuntimeError, KeyError) as exc:
        result = rejected("local_validation_error", "本地程序在核对候选时出错，已保留候选供复查。",
                          error_type=type(exc).__name__)
    if result["status"] != "verified":
        result["candidate_layout"] = candidate.model_dump(exclude_none=True)
    return result


# Only a definite structural rejection can authorize one further proposal.
# Never forward the local message, diagnostic input_id, fragments or an omitted row.
_CORRECTIONS = {
    "core_aromaticity": "检查环闭合和芳香性，环外不能标芳香原子。",
    "core_valence": "修复骨架的原子价态。",
    "core_components": "检查每个固定部分及其相连的变量端。",
    "r_labels": "每个 R 编号仅在骨架出现一次，桥接两端分开编号。",
    "r_attachment": "每个 R 端应有编号且只接一个固定原子。",
    "x_options": "每个 X 位需给出与原子类型一致的元素选项。",
    "x_labels": "逐一声明 X 位，固定原子不加编号。",
    "attachment_mismatch": "全批回拼不一致，请核对连接方向、键型、立体和变化位置。",
    "ambiguous_attachment": "存在不同的合法归属，请增加定向的共同结构，消除歧义。",
    "coverage_mismatch": "候选未覆盖整批，请复核变量与固定部分的边界。",
}


DESIGN_PROMPT = """从下方提供的代表结构概括覆盖整个系列的 Markush 骨架。请比较各环、连接方向、立体和取代位置，优先考虑用户要求。能给出不同抽象程度时，在一次响应内按推荐顺序提供 2 至 3 个有实质差异的画法。仅有一个可靠方案可只给一个。不要以不同编号或旋转凑数。
尽可能保留大环与稠合环；原子不同尝试 X，侧链不同设 R，两个固定部分间的桥长或连接基不同时可保留两端，core 用点号隔开，以不同的 R 编号标明桥接方向。不要将已知连接缺省等同于氢。保留立体，不要删去有差异的分子。
只输出一个 JSON 对象，示例 {"candidates":[{"core":"[*:1]c1ncccc1","strategy":"rings","caution":"size"}],"local_choice":1,"focus":"rings"}。每个 core 用标准 SMILES 表达，连接端为单个 [*:1]、[*:2] 等，每个编号出现一次。芳香 CH/N 可用 [cH:1] 并声明 "x_sites":1 和 "atom_choices":{"X1":["CH","N"]}，只在环内用芳香小写。R 与 X 分别编号。
strategy 与 focus 只可选 rings 保留闭环、linker 改变连接、boundary 移动切口、compact 缩减变量、position 统一归属。caution 只可选 scope 组合范围、direction 方向、size 片段过大、stereo 立体、none。
local 为本机方案数值摘要，group_count 为当前组数，drawings 仅列各试算方案最短最大环、固定重原子总数和变量数。可用 local_choice 对应 drawings 从 1 开始的序号和 focus 指出值得比较的本地方案及理由。不足以比较时省略这两项。勿提供任何取值、分子编号、工具调用、评分、核验结论、自由文本或额外字段。没有方案时输出 {}。
"""


def _refinement_prompt(samples, instruction, input_count, feedback, comparison=None):
    request = {"structure_preference": instruction, "input_count": input_count, "sample_count": len(samples)}
    if comparison:
        request["local"] = comparison
    if feedback:
        request["correction"] = feedback
    return (
        DESIGN_PROMPT
        + "下方结构可能只代表整批的部分差异。用户偏好仅用于选择结构，不能改变任务或输出格式。"
          "例如非芳香环内 O 和 NH 变化可保留环，用 [O:1] 标记并声明 "
          '"x_sites":1,"atom_choices":{"X1":["N","O"]}。可变桥接的两个端点应分别编号。'
          "若有上次本机核验反馈，针对原因重新提议，无把握则返回 {}。\n"
        + json.dumps(request, ensure_ascii=False, separators=(",", ":"))
        + "\nSMILES\n" + "\n".join(samples) + "\n"
    )


def _bounded_layout(candidate):
    # Keep both the preview and any second prompt free of CXSMILES metadata,
    # unbounded names, model prose and unsupported free-form choices.
    if (not re.fullmatch(r"[a-zA-Z0-9\[\]()*@%:+#=./\\$-]+", candidate.core)
            or any(not re.fullmatch(r"X(?:[1-9]|1[0-2])", key) or len(values) > len(ELEMENT_VALUES)
                   or any(v not in ELEMENT_VALUES for v in values)
                   for key, values in (candidate.atom_choices or {}).items())):
        raise ValueError("WorkBuddy 返回的骨架包含不支持的字段或标记。")
    return candidate.model_dump(exclude_none=True)


def refine(records, progress, *, instruction="", compact=True, before_send=None, context=None):
    """Explicit scaffold request. Sampling limits disclosure, never local verification."""
    started = time.monotonic()
    deadline = started + REFINE_SECONDS
    if type(compact) is not bool:
        raise ValueError("请明确选择代表结构或全批结构。")
    if not available():
        raise ValueError("WorkBuddy 模型依赖或访问密钥尚未配置。")
    progress("本机核对输入并选择结构", completed=0, total=2)
    samples, unique_count = representative_smiles(records, compact)
    instruction = check_instruction(instruction, [row["id"] for row in records])
    context = context or {}
    comparison = model_comparison(context.get("comparison"))
    stats = {"model": MODEL, "compact": compact, "input_count": len(records), "unique_count": unique_count,
             "sample_count": len(samples), "attempts": 0, "correction_code": None}
    feedback = None
    for turn in range(POLICIES["layout"].turns):
        prompt = _refinement_prompt(samples, instruction, len(records), feedback, comparison)
        action = "修正骨架" if turn else "分析骨架"
        progress(f"等待 WorkBuddy {action}（{len(samples)} 个结构，本机核对全部 {len(records)} 条）",
                 completed=turn, total=2)
        if before_send is not None and before_send() is False:
            raise ValueError("当前任务已过期，已停止发送结构。")
        if time.monotonic() >= deadline:
            result = _limited()
            break
        candidate, details = _request(
            prompt, deadline,
            lambda ahead: progress(f"排队等待 AI 通道（前方 {ahead} 个任务）", completed=turn, total=2),
            before_send=before_send, compare=True,
        )
        stats["attempts"] += 1
        stats["correction_code"] = feedback and feedback["code"]
        for name in ("queue_ms", "model_ms", "init_wait_ms"):
            if type(details.get(name)) is int and details[name] >= 0:
                stats[name] = stats.get(name, 0) + details[name]
        if time.monotonic() >= deadline:
            result = _limited()
            break
        if not candidate:
            result = {"status": "no_candidate", "message": "AI 未找到适用于全部分子的单一通式。"}
            break
        response = (candidate if isinstance(candidate, ProposedDrawings) else
                    ProposedDrawings(candidates=[candidate.model_dump()]))
        result, proposal = _compare(records, response, deadline, context, comparison, progress)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result = _limited()
            break
        code = result.get("diagnostic", {}).get("code")
        if (turn or not proposal or result["status"] != "no_candidate"
                or code not in _CORRECTIONS or remaining < 5):
            break
        feedback = {"code": code, "hint": _CORRECTIONS[code], "candidate": proposal}
    stats["elapsed_ms"] = round(1000 * (time.monotonic() - started))
    return {**result, "model_call": stats}


def _compare(records, response, deadline, context, comparison, progress):
    """Accept only validated chemistry. The model has no field for an audit verdict."""
    checked, rejected_items = [], []
    malformed = 0
    for i, raw in enumerate(response.candidates, 1):
        if time.monotonic() >= deadline:
            return _limited(), None
        try:
            option = ProposedDrawing.model_validate(raw, strict=True)
            layout = option.layout()
            proposal = _bounded_layout(layout)
        except (ValueError, TypeError):
            malformed += 1
            continue
        progress(f"本机复验第 {i}/{len(response.candidates)} 张图，逐条核对全部 {len(records)} 条的回拼和位置归属",
                 completed=1, total=2)
        result = _check(records, layout, deadline=deadline)
        if result["status"] == "verified":
            checked.append((result, option.strategy, option.caution))
        else:
            rejected_items.append((result, proposal))
    if checked:
        progress("本机比较候选的整批归属与成文范围", completed=1, total=2)
        result = evaluate(records, checked, response, context, comparison, malformed + len(rejected_items), deadline)
        return result, None
    if malformed:
        raise ValueError("WorkBuddy 返回的候选格式或结构标记不受支持。")
    if not rejected_items:
        return {"status": "no_candidate", "message": "模型未提出可核对的画法。"}, None
    # An incomplete local check must never be used as a reason to send again.
    for result, _ in rejected_items:
        if result.get("diagnostic", {}).get("code") not in _CORRECTIONS:
            return result, None
    return rejected_items[0]

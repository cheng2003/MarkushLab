"""A model may request a bounded local tool run. Only aggregate network counts leave the process."""
import re
from time import monotonic

from .providers import workbuddy_sdk
from markush.formulas.network_check import STRATEGIES, ordered_search
from markush.substituents.matching.candidates import solve_rows
from markush.storage import encode
from markush.workspace_advice import can_advise


def _local_reason(text, groups):
    def label(match):
        i = int(match.group(1)) - 1
        return "、".join(groups[i]["labels"]) if 0 <= i < len(groups) else "该组"

    text = re.sub(r"G([0-9]+)", label, text.strip())
    for term, name in {"bridge":"独立连接基", "chain":"连续变量", "detached":"断开变量",
                       "terminal":"末端取代基", "inspect":"连接检查", **STRATEGIES}.items():
        text = re.sub(r"(?<![a-z])"+term+r"(?![a-z])", name, text, flags=re.I)
    return text


def probe_sample(trial, records):
    """Represent different local failure modes before repeating a common one."""
    excluded = set().union(*(trial.get(k, ()) for k in ("protected_ids","excluded_ids","undoable_ids")))
    causes = {p["id"]:p["code"] for p in trial["pending"] if p["code"] != "invalid_input"}
    if not causes:
        causes = {key:f["key"] for f in trial["families"] for key in f["ids"]}
    if not causes:
        causes = dict.fromkeys(trial["auto_ids"], "auto")
    seen, first, rest = set(), [], []
    for row in records:
        key = row["id"]
        if key in excluded or key not in causes or row["problems"]:
            continue
        cause = causes[key]
        (rest if cause in seen else first).append(row)
        seen.add(cause)
        if len(first) == 4:
            break
    return (first + rest)[:4]


def advise_network(trial, records, current):
    check = trial.get("network")
    if not check or trial.get("positions") or not can_advise("assignments"):
        return {"warning": "当前通式未启用外部分析，请查看本机连接检查。"}
    groups = check["groups"]
    if not groups or len(groups) > 64:
        return {"warning": "诊断摘要过长，已保留本机结果。"}
    allowed = {}
    for i, group in enumerate(groups):
        if check["blocked"] and i:
            break
        features = {k: group[k] for k in ("kind", "anchors", "ring", "aromatic", "degrees")}
        features["bonds"] = sorted({p["order"] for p in group.get("ports", [])})
        allowed[f"G{i+1}"] = features
    counts = {"matched":len(trial["auto_ids"]), "uncertain":sum(len(g["ids"]) for g in trial["families"]),
              "unresolved":sum(p["code"] != "invalid_input" for p in trial["pending"])}
    pending = {p["id"] for p in trial["pending"] if p["code"] != "invalid_input"}
    sample = probe_sample(trial, records)
    actions = ["inspect"] if check["blocked"] or not sample else ["anchors", "rings"]
    prompt = ("你是化学结构诊断助手。bridge 是独立多端变量，chain 是连续变量，detached 是与骨架断开的变量。"
              "根据给出的组和汇总，优先选择 bridge 或 chain 组和下一步本机工具。anchors 按多端约束优先匹配，"
              "rings 反向遍历连接端复核环与连续切口，inspect 仅提示检查连接。不要推断具体原子或判定匹配成功。"
              '只返回 JSON {"group":"G1","tool":"anchors","reason":"用简短中文说明优先核对原因，不超过80字"}。'
              "理由里避免使用英文、工具名和组号。若上一步无解请解释下一步需要检查的连接条件。"
              + encode(dict(groups=allowed, totals=counts, failures=check["failures"])))
    trace = []
    deadline = monotonic()+70
    for turn in range(2):
        if not current() or not can_advise("assignments"):
            return {"warning": "分析依据或授权已变化，请重新预览。"}
        try:
            reply, _ = workbuddy_sdk.complete(prompt + " 本轮只能选 " + encode(actions),
                timeout=32, retries=0, before_send=current, deadline=deadline)
            data = workbuddy_sdk.parse_json(reply)
        except (workbuddy_sdk.WorkBuddySDKError, ValueError, TimeoutError):
            if not trace:
                break
            data = None
        if not current() or not can_advise("assignments"):
            return {"warning":"通式已更新，请重新预览。"}
        if (not isinstance(data, dict) or not isinstance(data.get("group"), str)
                or data["group"] not in allowed or data.get("tool") not in actions
                or set(data) != {"group", "tool", "reason"}
                or not isinstance(data.get("reason"), str) or not 1 <= len(data["reason"].strip()) <= 120):
            if not trace:
                prompt += "上次返回的组号、工具或理由无效，请按格式重新选择。"
                continue
            # There is only one other approved ordering. Never execute an invalid model response.
            action, = actions
            item = dict(group=trace[-1]["group"], tool=action, title=STRATEGIES[action], local=True,
                        reason="AI 第二轮未返回有效建议，本机补查另一种连接顺序。")
        else:
            action = data["tool"]
            item = dict(group=list(allowed).index(data["group"]), tool=action,
                        reason=_local_reason(data["reason"], groups), title=STRATEGIES.get(action, "核对骨架连接"))
        trace.append(item)
        if action == "inspect":
            break
        try:
            with ordered_search(action, groups[item["group"]]):
                auto, waiting = solve_rows(trial, sample)
        except (RuntimeError, ValueError):
            item["unavailable"] = True
            break
        added = len(set(auto) & pending)
        choices = sum(bool(v.get("options")) for v in waiting.values())
        item.update(tested=len(sample), verified=len(auto), ambiguous=choices, added=added)
        gain = added + sum(k in pending and bool(v.get("options")) for k,v in waiting.items())
        if gain:
            item["retry"] = True
        if not pending or gain or monotonic() >= deadline:
            break
        actions.remove(action)
        prompt += " 上轮试算未找到新增解，请根据结果调整策略。" + encode(
            dict(tool=action, checked=len(sample), verified=len(auto), ambiguous=choices))
    if not trace:
        return {"warning":"AI 未返回可验证的分析，已保留本机结果。"}
    if not current() or not can_advise("assignments"):
        return {"warning": "分析依据或授权已变化，请重新预览。"}
    return dict(steps=trace, unresolved=bool(pending))

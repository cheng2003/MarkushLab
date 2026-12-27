"""Bind anonymized model suggestions to the IDs and moves of one verified trial."""

from collections.abc import Sequence
from time import monotonic

from markush.formulas.designs.advice_types import Advice, BeforeSend, RankingCandidate, Recommendation
from markush.infrastructure.serialization import encode
from .coordinator import Task
from .model_policy import deadline_scope
from .providers import workbuddy_sdk


def bounded_ranking(rank, before_send, *, rounds, clock=monotonic):
    """All optional turns and their format corrections share one request lifetime."""
    task = Task("representatives", before_send, clock=clock)
    stopped = "当前建议已停止，已保留本机试算。"

    def choose(options):
        if task.attempts >= rounds or not task.start():
            return {"warning": stopped}
        with deadline_scope(task.deadline):
            result = rank(options, task.current)
        if not task.current():
            return {"warning": stopped}
        return result

    return choose


def rank_proposals(
    options: Sequence[RankingCandidate], before_send: BeforeSend, *, available, send
) -> Advice:
    """Send neither molecule strings nor sample IDs. Never interpret free model text as graph edits."""
    if not available("representatives"):
        return {"warning": "外部模型未启用。已保留本机试算。"}
    # The aliases exist for this request only. Resolve them against the
    # immutable trial results, never against a browser-supplied edit.
    eligible = [o for o in options if o["matched"] and not o["lost"] and not o.get("lost_baseline")]
    if not eligible:
        return {"warning": "没有保留基准及上一步全部已还原编号的候选，已保留原图。"}
    catalog = {f"A{i}": option for i, option in enumerate(eligible, 1)}
    facts = [
        dict(
            action=alias,
            operation=o["operation"],
            atoms=o["atoms"],
            unique=len(o["matched"]),
            uncertain=len(o["ambiguous"]),
            gained=len(o["gained"]),
            lost=len(o["lost"]),
            fixed=o["fixed"],
            sites=len(o["labels"]),
            cut_bonds=o.get("boundary", []),
            x_atoms=o.get("x_atoms", []),
            remaining=len(o.get("unresolved", [])),
            next=o.get("next_moves", []),
        )
        for alias, o in catalog.items()
    ]
    prompt = (
        "你是化学通式设计助手。从已通过选区约束的候选中选一个优先核对的操作。兼顾原骨架、"
        "覆盖、歧义和变量复杂度。unique 是唯一还原数，uncertain 是待确认数，gained 和 lost 相对于各自上一步。"
        "fixed 是固定重原子数，sites 为变量数。cut_bonds 为切口的原子编号对，x_atoms 为允许变化的原子编号。"
        "若有未覆盖编号，可以从所选候选的 next 再提议一个动作。X 指对齐后有元素差异的位置，R 指保留侧到末端的键。"
        "不得给出未列的动作。候选数据 "
        + encode(facts)
        + '。严格只返回一个 JSON 对象，格式为 {"action":"候选编号","reason":"中文简述"}。'
        '如需继续试算，可增加一个键 "next"，值必须为所选方案 next 列表中一个动作的 id。'
        "action 的值必须从候选编号中原样选取。"
        "reason 的内容用 100 字以内的中文说明，避免字段名，不推测未知结构或给出法律结论。"
    )
    if len(prompt) > 20000:
        return {"warning": "试算候选信息过多，请缩小选区。未发送模型请求。"}

    def validate(payload) -> Recommendation | None:
        if (
            isinstance(payload, dict)
            and set(payload) in ({"action", "reason"}, {"action", "reason", "next"})
            and isinstance(payload["action"], str)
            and payload["action"] in catalog
            and (
                "next" not in payload
                or any(m["id"] == payload["next"] for m in catalog[payload["action"]].get("next_moves", []))
            )
            and isinstance(payload["reason"], str)
            and 0 < len(payload["reason"].strip()) <= 400
        ):
            return {
                "action": catalog[payload["action"]]["id"],
                "reason": payload["reason"].strip(),
                "model": workbuddy_sdk.MODEL,
                "next": payload.get("next"),
            }

    return send(
        prompt,
        before_send,
        validate,
        correction=" 上次结果无法核验。仅输出上述 JSON 对象，合法编号为 " + "、".join(catalog) + "。",
        unavailable="未能完成模型调用。整批试算已保留，可以稍后重试。",
        invalid="两次回复的格式或候选编号均未通过核对。已保留整批试算，请自行选择。",
        stale="试算依据已变，请刷新后重新比较。",
    )

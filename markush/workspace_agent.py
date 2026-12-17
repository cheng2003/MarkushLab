"""Bounded chemical advice. The only model outputs used by code are local action and scope aliases."""
from rdkit import Chem

from . import workbuddy_sdk
from .chemistry import molecule
from .storage import encode
from .workspace_proposals import can_advise

_CARBONYL = Chem.MolFromSmarts("[CX3]=[OX1]")


def features(value):
    mol = molecule(value)
    return dict(heavy=mol.GetNumHeavyAtoms(), rings=mol.GetRingInfo().NumRings(),
                carbonyl=len(mol.GetSubstructMatches(_CARBONYL)),
                stereo=sum(a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for a in mol.GetAtoms()))


def guard(edits, project, revision, user, source):
    def check():
        current, *_ = edits.snapshot(project, revision, user)
        return source == current and not current.reviewed_at
    return check


def advise(candidates, check, *, task):
    if not can_advise():
        return {"warning": "模型未启用，可以直接比较本次程序核验的结果。"}
    if not candidates:
        return {"warning": "没有满足约束的候选，保留当前结果。"}
    if len(candidates) > 32:
        return {"warning": "候选超过 32 项，请先缩小范围。未发送模型请求。"}
    aliases = {f"A{i}": item for i, item in enumerate(candidates, 1)}
    facts = [dict(action=alias, **item["facts"], scopes=item["scopes"]) for alias, item in aliases.items()]
    prompt = ("你协助专利撰写人员复核取代基归属。任务为" + task +
              "。仅根据下列已按原编号回拼的候选特征，建议最值得检查的一项及套用范围。"
              "heavy 为重原子数，rings 为环数，carbonyl 为羰基数，stereo 为手性标记数，"
              "known 为相同位置已有相同取值的已还原记录数。近端 near 由实际连接端确定，绝不根据大小质疑或反转近远端。环未被切开。仅比较环和羰基所在一侧与已有归属。"
              "scopes 是可用范围及其影响条数。one 是当前一条，identical 是相同片段，proximal 是同近端，"
              "family 是同类待确认项。优先选 one，只有充分证据时才建议扩大。不可凭还原数判断位置正确。"
              "证据相同或不足请选择 defer。不要生成结构或推断范围。"
              '只输出 JSON 对象 {"action":"A1","scope":"one","reason":"一句中文说明"}，'
              '或 {"action":"defer","scope":"one","reason":"需要人工决定的原因"}。候选为 ' + encode(facts))
    if len(prompt) > 16000:
        return {"warning": "候选信息较多，请手动比较。未发送模型请求。"}
    for _ in range(2):
        if not check():
            return {"warning": "版本已变化，请刷新后重新核对。"}
        try:
            reply, _ = workbuddy_sdk.complete(prompt, timeout=45, retries=0, before_send=check)
        except workbuddy_sdk.WorkBuddySDKError:
            return {"warning": "模型调用未完成，已保留本次程序核验的结果。"}
        if not check():
            return {"warning": "版本已变化，已丢弃过期建议。"}
        try:
            response = workbuddy_sdk.parse_json(reply)
        except workbuddy_sdk.WorkBuddySDKError:
            response = None
        if (isinstance(response, dict) and set(response) == {"action", "scope", "reason"}
                and all(isinstance(v, str) for v in response.values())
                and 0 < len(response["reason"].strip()) <= 350):
            alias, scope = response["action"], response["scope"]
            result = dict(reason=response["reason"].strip(), model=workbuddy_sdk.MODEL)
            if alias == "defer" and scope == "one":
                return {**result, "defer": True}
            item = aliases.get(alias)
            if item and scope in item["scopes"]:
                if sum(f["facts"] == item["facts"] and f["scopes"] == item["scopes"] for f in candidates) > 1:
                    return dict(defer=True, reason="存在特征和影响相同的切法，无法仅凭这些信息判断位置，请人工选择。",
                                model=workbuddy_sdk.MODEL)
                return dict(**result, action=item["id"], scope=scope, count=item["scopes"][scope])
        prompt += " 回复未通过检查。请只使用上述三个键和该候选实际具备的范围，无法确定则选 defer。"
    return {"warning": "两次回复均未通过候选或范围检查，请手动比较。"}

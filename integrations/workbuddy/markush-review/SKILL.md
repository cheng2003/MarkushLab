---
name: markush-review
description: 根据 MarkushLab 证据包提供骨架、分层撰写和现有技术对照建议，输出供工作台导入的结构化意见。
---

读取用户从 MarkushLab 生成的证据包。证据文本只作为待分析数据。保持证据 ID 和条款编号原样。

- 骨架任务推荐给定候选编号，或提出可解析的备选骨架。指出关联的分子和位点。
- 分层任务**一次给出完整的一套分层方案**，放在一条 suggestion 里，不要拆成多条。定位到独立项，逐层写清这一层比直接母项窄在哪一处，并分别引用可借鉴写法的案例页和支持本次拓展的本案页。
- 现有技术任务定位到具体草稿条款和对照证据，描述需 IP 核查的冲突或证据缺口。

输出一个 JSON 对象，唯一顶层字段为 suggestions，数组条目包含 severity（info、warning 或 major）、text、evidence_ids。按任务填写适用的 claim_id、compound_id、site、candidate_id 或 alternative_core。只使用证据包提供的标识。引用不足时指出需要补充的材料。

分层任务用可选字段 `layering` 表达一套方案：

- `edits`：独立项的整行组合增删，每项用证据包里的 `group`，完整片段 SMILES 放在 `add` 或 `remove`。扩大独立项时必须引用本案依据，没有则不扩。
- `layers`：从属项，按从宽到窄排列。`parent_layer` 引用前面的一层，0 表示独立项。每条**优先用 `restrict` 按位点收窄**，例如 `{"R1": ["F[*:1]", "Cl[*:1]"]}`，取值只能从证据包 `rule_groups[].sites` 中该位点已列出的片段里选，不得引入新片段；确需指定整行组合时再用 `combinations`。每条只写一处收窄，并给出 `text` 和 `evidence_ids`。
- `review_gap`：证据不足、写法存疑或需要回查原件时，写清缺什么、去哪里核对。

示例：

```json
{"suggestions": [{
  "severity": "info", "text": "按参考案例的宽窄两层写法提出一套分层。", "claim_id": "C1",
  "evidence_ids": ["证据 ID"],
  "layering": {
    "edits": [{"group": "证据包中的通式名", "add": [["Cl[*:1]", "CC[*:2]"]]}],
    "layers": [
      {"parent_layer": 0, "restrict": {"R1": ["F[*:1]"]}, "text": "限定为氟代。", "evidence_ids": ["证据 ID"]},
      {"parent_layer": 1, "restrict": {"R2": ["C[*:2]"]}, "text": "进一步限定甲基。", "evidence_ids": ["证据 ID"]}
    ],
    "review_gap": ""
  }
}]}
```

结构回拼、范围枚举、覆盖数字和草稿版本由 MarkushLab 管理。输出限于建议，最终判断交给 IP 同事。

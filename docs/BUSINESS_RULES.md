# 业务规则与反例

限时搜索的首选可能随机器负载变化。对照历史稿必须固定通式、位号、允许的变量值和有序输入。即使原子分区一致且全部能回拼，C 与限定一个普通氢的 CH 也不能认定为同一取值范围。自动设计另查候选来源、可用预算、首选与未决项，不能将搜索中止当成范围穷尽。

[架构](ARCHITECTURE.md) · [运行测试](DEVELOPMENT.md) · [产品入口](../README.md)

以下是判断改动是否改变业务的依据。每项可用合成反例检查。样本未覆盖的化学结构、业务解释、真实桌面编辑行为分别保留待核。需求文字和历史运行结果冲突时，记录两者及触发条件，另行评估行为变更。

## 输入与设计

| 场景 | 应保留的结果 | 必须防止的错误 | 测试 |
| --- | --- | --- | --- |
| 输入 | CSV 和 Excel 保留来源行、前导零编号和结构问题。有效数、原始行数、预览任务数分别统计 | 同结构多编号时丢行、无效行被计为成功、检查输入就创建稿件 | [导入](../tests/projects/test_workspace_v2.py)、[构型](../tests/chemistry/test_input_chirality.py) |
| 入口 | 已有通式、代表分子、自动设计可分别保存、重开和继续，保留项目工具与历史稿 | 切换模式时覆盖另一份暂存，旧项目的迟到响应改写当前画布 | [暂存](../tests/substituents/test_drawing_scratch.py)、[预览隔离](../tests/projects/test_preview_isolation.py) |
| 编辑中取消 | 从关闭确认返回时，保留未成功暂存的画布，允许重新识别图片 | 迟到的转换覆盖新画法、沿用过时选区、提交已被替换的预览 | [识别与暂存](../frontend/tests/workspace-provided.spec.js)、[选区变动](../frontend/tests/stage1-canvas-selection.spec.js)、[无效预览](../frontend/tests/stage1-include.spec.js) |
| 通式 | 点位按实际连接关系、键级和定义识别。改名保留绑定。限定可变连接位置时逐个检查是否合法 | 仅看 R、X 名称猜角色；将环上所有原子无条件设为可用；选择后未复核 | [变量](../tests/formulas/test_variable_attachment.py)、[名字](../tests/formulas/test_site_label_roundtrip.py) |
| 范围 | 同时比较原集合、生成集合、逐号还原及搜索是否完成。保留组合限制 | 生成数相等就宣称完全覆盖，或用已遍历的子集证明全范围 | [三进三出反例](../tests/chemistry/test_chemistry.py)、[搜索边界](../tests/claims/test_scope_progress_adversarial.py) |

## 拆分、归属与核对

1. 每个输入有去向。每个变量有记录。每个真实片段能回到来源编号、原子、连接端和当前稿件。母核或完整边界还不明确时，与已提取但未决定内部切口分开。任务去重不能删除分子。查看 [片段索引](../tests/substituents/test_fragment_index.py)。
2. 完整片段按通式、变量组、带端点结构、立体信息和适用条件归并。绘图方向或原子编号改变时验证等价。反转非对称端点、异构体、不同约束和不同环边界不能靠外观归并。候选排序不能成为自动确认的依据。查看 [方向](../tests/substituents/test_directed_regions.py)、[等价](../tests/substituents/test_local_port_equivalence.py)。
3. 同原子独立基团只有在允许互换且证据等价时才能归并。共同成环时保留完整环及关联位点，不能复制成两份独立基团。相邻成环、跨位桥、闭环、多端连接、环上构型和多个同时可交换位点分别验证。查看 [相邻环](../tests/substituents/test_adjacent_rings.py)、[多环](../tests/substituents/test_multicycle_connections.py)。
4. 端位由氢封端且允许时可记 H。允许零长度且两端确实相连时可记直接键。条件分支未出现须保留不适用条件。证据不足保持待核对。不能用空字符串统一替代，不能把未知项一律补 H。查看 [缺失位点](../tests/substituents/test_missing_site.py)、[可选连接基](../tests/substituents/test_optional_linker_batch.py)。
5. 结构图来自当前匹配的子图，保留连接方向、键、环、端序和立体信息。切换切口时对照整体和各变量。短片段也需能核实来源。绘图、映射或重建失败应显式处理，不能以固定示例图或一个文本标签证明结构。查看 [绘图](../tests/substituents/test_fragment_diagrams.py)。
6. 按位置批选与按完整片段批选有不同含义。每个决定都要套回原分子逐条验证。12 条中 012 已人工锁定时，整组操作最多处理其余 11 条。撤销、单条重选、保存重开和历史恢复不得顺带覆盖人工例外。查看 [批选](../tests/substituents/test_fragment_choices.py)、[锁定](../tests/revisions/test_structure_locks.py)。
   若 012 是未锁定的旧选择，本轮单独改选或暂缓后，批选仍应跳过它。影响明细与来源列表要显示本轮决定。无法唯一定位新切口时，原图只标片段范围，不用旧切口代替。查看 [重开后的单独调整](../frontend/tests/workspace-fragment-choices.spec.js)。
   “来源”“当前去向”“片段进度”各自保留独立状态。切换文案不改变筛选、统计或批选资格。同一行同时有排除记录和撤回示例时，先显示撤回。取消撤回后应恢复原排除状态。查看 [状态用例](../frontend/unit/previewTasks.test.js)。
7. 对无效输入、明确未决定、排除或撤回、搜索不完整、无法匹配、还原失败、带警告和已验证分别给出原因。构型跳过只适用于相应的未指明情况。即使整行回拼一致，来源不唯一或片段映射缺失仍要待核。已跳过的构型不能证明归属正确。查看 [核对](../tests/substituents/test_workspace_review.py)、[化学证据](../tests/chemistry/test_stage1_chemical_proof.py)。

## 保存、任务和访问

- 试算不更新当前稿。相同请求重放返回原结果。旧头版本提交、不同操作者冒用预览或撤权后写入都要拒绝。事务末端失败不能留下新稿、孤立任务或虚假回执。查看 [事务](../tests/projects/test_stage1_transactions.py)、[并发](../tests/projects/test_concurrency.py)。
- 恢复历史会另建版本。切换通式后重新验证旧决定和条件，不能凭同名变量直接继承。保护原始记录、人工锁、来源和审核历史。查看 [恢复](../tests/substituents/test_review_recovery.py)、[决定复用](../tests/revisions/test_stage1_decision_reuse.py)。
- 按角色和项目校验读写、审核、下载、删除与管理权限。对照当前项目、对象和操作者。取消、超时、重启和旧任务迟到都不能覆盖已更新的稿件。查看 [工作流](../tests/projects/test_workflow.py)、[任务生命周期](../tests/agents/test_workbuddy_lifecycle.py)。

## 撰写与交付

概括取代基时，先判断固定基团、方向和环系，内置规则未命中时才尝试自定义规则。普通氢与氘分别判断。若移除普通氢后连接点孤立，即使另一片段有碳，也必须标为无效并留待核对。见 [分类反例](../tests/claims/test_fragment_classification.py)。

| 情形 | 正例与拒绝条件 | 测试 |
| --- | --- | --- |
| 正文 | 以所选版本为准，保留手改、组合限制、引用、变量改名和待核原因。不能以旧摘要导出新内容 | [撰写](../tests/claims/test_workspace_manuscript.py)、[子定义回读](../tests/delivery/test_subdefinition_readback.py) |
| 正文与图形来源 | 同一稿的预览、范围核验和 Word 输出须沿用相同的方向、组合限制、片段来源和编号。旧调用入口临时替换的内容也须接受回读检查 | [正文与旧入口](../tests/claims/test_claim_body.py)、[子定义](../tests/delivery/test_subdefinition_readback.py) |
| 分层 | 先确认基础稿，再根据本案结构和获准的案例页提出分层建议。子变量保留已观察组合，另列扩出的范围。案例写法不能证明本案支持 | [分层](../tests/claims/test_stage_02.py)、[上位](../tests/claims/test_upper_layering.py) |
| 指定现有技术 | 仅对选定材料和可追溯结构做对照，保留原件页、公开信息、证据和待核原因。无明确命中不能推导出新颖性结论 | [指定原件](../tests/claims/test_stage_03.py) |
| Word | 检查段落、编号、端序、实际切口、图和可编辑 CDX。调换来源、漏图、换结构或丢失构型必须被发现。允许的普通渲染回退不得绕过化学完整性错误 | [嵌入对象](../tests/delivery/test_word_embedded_readback.py)、[片段](../tests/delivery/test_fragment_word.py)、[完整性](../tests/delivery/test_chemdraw_integrity.py) |

## 模型和人工判断

本地禁用优先。启用能力、配置可用和允许本次材料外发是不同条件。遵守各入口的数据范围、授权和撤回条件。推荐只能用于允许的候选或受限建议，编号、结构、约束、原件和引用仍由应用核对。自动任务沿用原有开关和新稿保护。离线测试用受控替身检查无凭据、不允许、过期、非法返回和重试，见 [授权](../tests/projects/test_workspace_consent.py) 和 [模型策略](../tests/agents/test_model_policy.py)。

同事的例子可以确定预期输入输出。遇到相互矛盾的需求、不能证明等价的切口或真实范围取舍，先保护已有版本并保留待核原因。业务确认、专利判断和真实发布分别记录，自动通过不代为签字。

## 独立核对的依据

业务评审须对照具体编号和预期行为。例如锁定 012 后，批选应保留其原决定，保存重开仍要逐号核对。只报告 12 条全部回拼成功，无法证明 012 没被改写。授权评审另核对撤权后的读取、提交与外发。合成测试、独立代码复核和使用者确认分别留证，互不代替。

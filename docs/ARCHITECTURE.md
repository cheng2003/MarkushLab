# 架构

[首页](../README.md) · [判定规则](BUSINESS_RULES.md) · [测试方法](DEVELOPMENT.md) · [运行环境](DEPLOYMENT.md)

## 运行模型

一个应用实例装配 HTTP 路由、SQLite 存储和后台任务。React 工作台通过 HTTP 读取项目与版本。长期状态进入数据目录，前端构建、模型配置和临时试算各有独立生命周期。应用创建时注册一组路由和共享对象。同一个预览要能由另一个请求取回，不能按页面或按路由另造一份临时缓存。

| 职责 | 阅读入口 | 约束 |
| --- | --- | --- |
| 启动和接线 | [命令行](../markush/__main__.py)、[应用工厂](../markush/app.py)、[路由装配](../markush/routes.py) | 本机演示和账号服务分开。只有受信任的启动配置决定入口与能力 |
| 协议与权限 | [请求模型](../markush/contracts.py)、项目访问控制 | 每个项目、原件、任务和稿件按当前访问权重新检查。错误码和请求默认值也是接口 |
| 结构与匹配 | [稳定化学接口](../markush/chemistry.py) | 传结构、连接端、约束和证据。计算层不创建请求、不写数据库、不启动模型 |
| 版本与任务 | [存储](../markush/storage.py)、[任务执行](../markush/work.py) | 调用者拥有事务。耗时计算完成后再检查版本、权限和结果是否仍适用 |
| 文本与交付 | [Word 入口](../markush/export.py) | 保留版本、变量与原件的对应关系。交付前读取实际写出的对象 |
| 外部能力 | [工作台建议](../markush/workspace_advice.py)、[案例检索](../markush/case_retrieval.py) | 先缩小证据范围。建议仍需经过本地结构与权限校验 |

## 从预览到保存

```mermaid
sequenceDiagram
    participant UI as 画布
    participant API as 路由
    participant CPU as 匹配与核验
    participant DB as 版本库
    UI->>API: drawing/preview（批次、选择、当前版本）
    API->>CPU: 检查结构、约束与逐号回拼
    CPU-->>API: 候选、归属、例外和范围差异
    API-->>UI: 预览凭证，不更新当前稿
    UI->>API: drawing/apply（预览凭证与确认）
    API->>DB: 复核访问权、当前稿、重放记录
    alt 同一有效请求重发
        DB-->>UI: 已保存的结果
    else 条件有效
        DB-->>UI: 新版本与回执
    else 版本过期或凭证无效
        DB-->>UI: 拒绝写入，重新获取状态
    end
```

试算结果与实际写入必须对应相同的输入。工作区暂存按项目、批次、模式和操作者隔离，不能用迟到的请求覆盖刚打开的项目。历史恢复创建新稿。用户看到的旧稿、来源和审计依然可追溯。应用内恢复与停服回退的区别见 [部署说明](DEPLOYMENT.md)。

## 协作身份与后台写入

同一页可供历史追溯，写入新版本则要求它仍然可用。[版本保存](../markush/revisions/service.py)在写事务中逐条核查继承和直接选取的[案例与支持页](../markush/revisions/citations.py)，范围包括单一通式和自动建稿。现有技术试算凭据同时关联当前项目、账号、计划与原件，另存前后端分别核对试算状态和本人资格。

当前批次尚无稿件且旧首稿委托仍在排队或运行时，工作台只提供任务标识、目标批次、种类与状态供刷新。任务结束后重新核对接手条件。手绘片段、诊断、个人暂存与预览依据在同一读事务中核对成员和内容。人工段落影响计算完成后，登记预览前再次核对成员资格。

标签页显示的登录账号可能落后于浏览器共享的会话。工作台可随请求携带 `X-Markush-Actor` 指明页面所见的账号 ID。[应用入口](../markush/app.py)先解析本次会话，再核对该值。不一致时返回 409，刷新后重新核对。这个可选字段既不能创建会话，也不能选择代签人。版本详情、仅预览和逐条追溯用同一读快照读取资格和内容，结束时再次核对成员资格。

[项目访问](../markush/projects/access.py)把项目成员资格、管理权和功能开关分开核对。旧成员表和邀请请求保留原来的角色值以兼容已有客户端。界面根据服务端返回的 `can_manage` 展示管理操作，写入仍由服务端核对。[版本操作](../markush/api/delivery.py)在写事务中核对目标、当前稿和批次。确认记录绑定版本。历史稿作为恢复来源，保存前看到的当前稿作为新版本的父稿。

整稿恢复、方案撤销和重做均绑定预期的当前稿 ID。保存时 `revision.restore` 记录新稿，`revision.restore_source` 另记来源、实际父稿、批次及适用的文字或对照依据。页面在恢复前复读当前稿的确认状态和正文序号。服务端的 `expected_head` 只约束版本 ID，不能单独证明同版正文在此期间未变。

[匹配任务](../markush/jobs/structures.py)可先完成计算，提交结果时再判定个人委托是否仍可写入。需要接手时，工作台提供任务来源和本批候选。[首次采用](../markush/projects/navigation.py)按任务号、批次和操作者核对，保存后记录来源。普通工作台试算仍按原先的预览条件采用。

[首稿委托](../markush/jobs/drafts.py)以原导入、任务、输入和发起人为依据。应用写连接在当前事务内观察成员和管理员资格变化，真正失权才记录中止。角色字段变动不等同于失权。连接上的临时触发器随连接关闭而释放，已提交的记录留在审计中。重新邀请不会抹掉已记录的中断。恢复备份另记委托停止原因。项目启动、领取、重试和发布结果仍要核对当前资格。其他程序直接改库且全程没有记录或观察到的短暂变化无法从最终状态还原。

## 已有通式的匹配诊断

普通画布新任务把 `match_review` 纳入缓存键。仅在既有分配完成后，由 [匹配诊断](../markush/substituents/drawing/match_review.py) 复核适用的未匹配编号。固定片段来自必要子图检查。碳链原因要求所有枚举到的完整切法在同一位点失败。检查遇限时保留未决，不输出部分对应。

[手性对应](../markush/substituents/drawing/stereo_paths.py) 按原输入顺序定位，验证同一切法的不同手性映射能否各自完整还原。试算图另验原位点标签、已有构型和独立回拼。结果只附在 `pending[].diagnosis`，不注册为可选切法。片段索引可保留无歧义的外围来源。预览试算沿用已有的整批重算和保存校验。

核对当前手绘预览的示范或分析请求时，`preview_guard` 在 `stable_read` 的同一读事务里读取会话、权限、基础稿和拆分任务，事务结束后复核数据版本。等待提交的写入可能阻止第二个读连接进入，该路径不得在读事务内再打开连接。

## 归属证据与竞争位置

[归属计算](../markush/substituents/drawing/ownership.py) 按编号定位原稿取值，与目标组的命名分开。候选和保存影响使用同一份原子投影，原子索引来自该行原始输入。位置匹配和整理共用[竞争项分类](../markush/substituents/matching/uncertainty.py)。未决原因随绘图摘要或整理预案的待分配记录进入当前版本，核对表分别读取有旧归属和无归属的情况。[待核记录](../markush/substituents/review/deferred.py) 在同批原始行上比较通式与逐号取值。恢复按所选历史版本取证，不用当前稿替代恢复来源。

### 片段与搜索证据

[片段拆分](../markush/substituents/fragments/split.py)、子定义回读和[正文来源](../markush/claims/fragment_sources.py)共用[带端口的规范键](../markush/revisions/mutations.py)。按通式和完整组合核对来源。历史定义按母片段和有序子位取值识别等价写法，读回时不改旧稿。编辑先逐级检查祖先的同一子位，再同步本式的赋值、组合和条款限定。迁移额外检查来源编号有无重复或缺失。核对表中的已确认总数包含已跳过构型的行，显示无待核事项时按各行所属通式扣除跳过数。保存预览中的原始构型提醒独立于拆分错误，避免产生虚假的切分冲突。

[自动设计](../markush/formulas/design.py)把拓扑计算失败汇入顶层失败数及搜索未完成标志。桥接位置未核清时，[分组合并](../markush/formulas/shared_layout.py)保留原候选，在受影响候选的 alignment_review 中记录状态和编号，不把已有归属改成未分配。

工作台单图预览可用[共同环系](../markush/formulas/conserved_rings.py)提出保留原子的集合。先比较完整环系的大小、芳香原子数和距主环系的距离，再补齐中间路径及多重键。集合仅用于[拓扑试算](../markush/formulas/topology_candidates.py)，需独立逐号拆分、回拼并检查位置。已有稿件的分层和深搜仍沿用各自的搜索路径。

拓扑试算在同一输入分子、同一模式中复用侧链解析。搜索时间用完后，不再开始新的拓扑假设。已开始的一次逐号核对可以从模板搜索中借用至多六秒。工作台预览仅对已经解出首批编号的当前核对补偿线程等待，计算用时仍从拓扑试算开始累计，包含失败假设。经过时间额外最多使用一个核对窗口且不超过 12 秒，记入本次耗时。超限退出，未核完的图不交付。

[候选比较](../markush/formulas/designs/comparison.py)将备选片段的统计量与已定片段分开。到达软时限后，对已经逐号验证且保留更多固定原子的方案，至多再独立反查一张图。继续标记搜索受限。

## 任务发布与材料切换

组合分层的预览返回 `preview_token`。采纳请求通过 `X-Markush-Preview` 带回它。服务端核对项目、账号、批次、基础稿、意见、核算和引用，在写事务中再次比对。令牌只用于检测依据变化，操作资格仍由当前会话和项目权限决定。

后台上位分层在事务外准备建议，发布时由任务执行器在一次写事务内检查任务执行标识、批次、稿件和证据，再提交证据包、意见、审计和成功结果。重新确认可沿用任务编号，每次入队保存独立的执行标识，防止迟到执行写入新任务。

材料页按请求地址、解析状态和本轮选择关联条款读取结果。补录表单按项目、文档和打开实例关联保存状态。旧响应只刷新它自己的文档，不能替换后来打开的表单。

演示骨架计算失败后手动重试，任务只保留用于耗时估算的 `demo_timing` 标志。执行器不会用它请求模型或恢复个人委托。

## 画布暂存顺序

[个人画布暂存](../markush/projects/navigation.py) 在写事务内为每个项目、批次和操作者分配修改顺序，列表与按模式淘汰共用这个顺序。旧画布首次修改前仍按原时间和插入次序排序。显示时间与会话内的序号保留各自含义，归档与恢复归档继续核对这两个值。

## 从已保存稿到 Word

上位意见生成回执、[意见列表](../markush/api/projects.py)与[上位预览](../markush/claims/layering.py)使用同一份 `opinion_token`。已保存概括结果或局部规则时，令牌由意见正文计算。两者均缺失的旧稿从同一数据库快照取得[生效规则和摘要](../markush/claims/generalization_rules.py)，将摘要与正文一并绑定，渲染沿用该快照。下载或重新概括前检查页面令牌，交付或保存前在写事务中复查。缺少令牌时只兼容已有概括结果且未经重新概括的意见。权限、版本和引用仍分别核验。

[文档回读](../markush/exports/manuscript_audit.py)与[嵌入核验](../markush/exports/word_objects.py)共用隐藏标记检查。正文、表格与可编辑对象封装后的段落均应保持可见。

[正文组装](../markush/claims/body.py)按当前条款取得继承后的组合，使用同一套限定句生成和独立回读规则。[上位定义](../markush/claims/upper_layering.py)在生成附图前预留母位及手动子变量的显示名。[现有技术试算](../markush/claims/prior_art.py)在回拼后另查整体结构、各项范围、命中和原始编号，保存时重做试算。

[正文图核对](../markush/exports/claim_readback.py)在排版前按正文块固定通式、片段和固定结构的顺序、式号及原分子。分层、对照和上位稿仅对重复的通式图去重。[绘图](../markush/exports/figures.py)从输入分子的副本产生参照图，对照实际绘图入口返回的 PNG 和坐标，两路共用 RDKit。[可编辑图](../markush/exports/chemdraw.py)在编码前检查立体标注和可见切口，再逐层比对 CDX 属性、嵌入对象和预览。来源表从已保存的 Word 读回编号，对照填表前的取值清单。

```mermaid
flowchart TD
    A[已保存版本与对应批次] --> B[重建来源和原子映射]
    B --> C[变量表 · 状态 · 摘要]
    B --> D[正文与引用]
    C --> E{提交的摘要仍匹配}
    E -->|否| F[拒绝旧请求并重新读取]
    E -->|是| G[指定变量的结构和明细]
    D --> H[正文与系统稿输出]
    H --> I[回读段落与嵌入对象]
    G --> I
```

重新加载按版本取证。确认状态不能替代缺失的映射。未解决的记录必须能从编号追到原因。Word 使用当前版本的变量键、方向和来源。回读遇到完整性错误应向上传递，禁止当成一般排版失败静默降级。

[普通稿](../markush/api/delivery.py)和[上位稿](../markush/claims/layering.py)在写事务外生成 Word 并准备响应。随后在同一个短写事务内[重新读取操作者并检查访问权](../markush/projects/access.py)，核对项目、所选版本、上位意见的归属和可见引用，再写导出审计。[人工正文](../markush/claims/manuscript.py)在同一事务中用最新身份复查当前稿、正文序号与构型设置。事务提交成功才返回响应。这个提交是服务端的交付决定，无法证明客户端已收到全部字节。

[上位稿排版](../markush/exports/drafts.py)记录实际写入的引用，包含指导、定义、母从项和文末列出的参考页。回退到图片版时，以最终生成的文档为准。交付时只复查这些引用，查完数据库后再检查分层功能开关。

### 写入回执与重复读取

正文保存时在同一事务读取序号、历史、概括规则和核对依据，事务结束后只用这份快照生成回执。画布预览与取消使用当前工作台配置的会话 Cookie。不同登录入口分别管理任务。建稿回执保存本次刷新错误，后台作业的错误单独处理，旧任务不能覆盖提交提示。

[旧稿归属](../markush/substituents/drawing/ownership.py)在本轮合法解中恢复可逆相邻环的端向。按编号核对带标记的通式、原始输入、分子身份和原组合，在两次投影中核对有序端点、片段原子与键。旧方向只用于选择等价代表，不新增解，也不写成示范。[共同成环投影](../markush/substituents/review/joint_values.py)另行核对同锚点双端路径。可变锚点还要求单碳取值域、逐号 X 赋值和同一输入原子的证据。核对表和 Word 共用逐号端点，绘图合列保留底层双位记录。

[相邻环定位](../markush/substituents/matching/ring_positions.py)核对整个分子在环反射下的原子和键。归属追踪在去重前按每次匹配配对片段、两端和连接键。只有一处取值的来源改变且环外各原子固定时，才允许两套等价记录。核对表按原始输入复算两套记录，完整片段索引分别断键并比较带标号的结构。展示层切换高亮时不写入拆分决定。

取代基核对页与随后发起的具体取代基 Word 导出可复用同一应用实例最近一次已保存的结构投影。键包含索引格式版本、用户、项目、修订、完整通式和有序输入记录。只保留一份不超过 4 MiB 的序列化投影，每次命中独立解码。换应用实例或输入改变时重新计算。每次请求仍要读取权限、当前稿、锁定、来源和构型偏好，重新绑定逐号证据并核验成品。匹配候选、未保存修改和导出文件不参与复用。

## 演进原则

从入口跟到具体业务，再到独立计算。历史上兼有路由和业务的模块先按行为分层，新增纯计算不导入 HTTP、模型或持久化。移动公开函数要检验旧导入是否仍指向同一个实现，特别是运行时替换和模块缓存。路径调整不得改变 URL、数据库、JSON、命令参数、资源定位或请求模型标识。前端按页面和功能归属拆分，跨页共享控件不依赖具体业务页面。

## 业务目录

主入口保持稳定。旧 Python 模块名由 `markush/_compat` 里的轻量转发按需解析，与新调用共享模块对象。只在已确认外部脚本、历史工具和安装入口都完成迁移后撤除。

[兼容诊断](../scripts/diagnostics/compatibility.py) 检查旧名一跳到达实现、两种导入顺序共享模块对象，并分别列出生产代码、脚本和测试的引用。新实现直接导入正式模块。测试可保留旧入口以验证导入、替换与恢复。清单中的历史文件摘要供升级校验，不能拿当前转发文件的摘要覆盖。动态导入和外部脚本可能没有出现在报告里。

- [chem](../markush/chem/__init__.py) 负责化学输入、位点、分解和逐号覆盖。
- [formulas](../markush/formulas/__init__.py) 负责通式、母核、拓扑与变量命名。
- [formulas/designs](../markush/formulas/designs/__init__.py) 负责设计起点、候选试算和方案比较。
  [代表分子计算](../markush/formulas/designs/representatives.py) 共享选样、带图和无图对齐。后台比较构建内部输入，不构造 HTTP 请求。[接口适配](../markush/api/design_comparison.py) 继承相同输入约束，保留原请求字段、模式名和访问检查。
- [substituents/matching](../markush/substituents/matching/__init__.py) 负责匹配、对称、成环与切口约束。
  链式切口通过 [原回拼入口](../markush/linked_r_batch.py) 在计算时读取回拼函数。模型和 HTTP 客户端延迟至确需请求时载入。替换回拼函数并注入异常时，剩余切法不能自动获准，见 [双向导入测试](../tests/engineering/test_linked_trial_isolation.py)。
- [substituents/fragments](../markush/substituents/fragments/__init__.py) 负责完整片段提取、分组、投影与批选。
  [模板计算](../markush/substituents/fragments/templates.py) 提供回拼和子位点归属查询，[候选分组](../markush/substituents/matching/choice_families.py) 只整理已有解。[通式等价判断](../markush/formulas/formula_identity.py) 处理有限组合与编号变化，搜索预算和失败处理仍由各自的调用方掌握。
- [substituents/drawing](../markush/substituents/drawing/__init__.py) 负责手绘匹配、示教、诊断与暂存。
- [substituents/review](../markush/substituents/review/__init__.py) 负责已保存版本的核对、证据、切口和恢复。
- [projects](../markush/projects/__init__.py) 负责项目、导入、成员、导航和反馈。
- [api](../markush/api/__init__.py) 负责跨模块的 HTTP 接口和通式相关请求。
- [revisions](../markush/revisions/__init__.py) 负责版本校验、决策复用和写入边界。
- [jobs](../markush/jobs/__init__.py) 负责后台任务、进度与授权。
- [infrastructure](../markush/infrastructure/__init__.py) 负责数据归档和恢复。
- [documents](../markush/documents/__init__.py) 负责材料、PDF、OCR 和页图。
  [PDF 任务](../markush/jobs/documents.py)在首次解析落库的同一事务内[核对并消费上传授权](../markush/jobs/consent.py)。只有仍在首次导入、任务许可与领取时一致的原件，才能把许可交给本次 OCR 或行内图精读。旧案例重排时清除主任务许可，终止该原件旧索引的待处理子任务。直接重建若遇到正在运行的子任务，保留旧记录并释放去重键，新任务用新的编号，防止迟到的旧结果覆盖新索引。
  扫描页与行内图交付前，在同一查询中检查任务、项目、成员及原件状态。[复核期间有并发提交](../markush/projects/access.py)时重新读取，权限失效或连续读取仍不稳定时停止交付。
- [claims](../markush/claims/__init__.py) 负责正文、分层、组合限制与指定原件对照。
  [分层服务](../markush/claims/upper_service.py) 让立即执行和后台任务共享基础稿、权限与保存检查。[输入与意见](../markush/claims/review_opinions.py) 和 [分层规则](../markush/claims/review_policy.py) 独立于 [模型调用](../markush/agents/layering.py)。[材料与授权](../markush/claims/dispatch.py)按本次读取的批次、稿件、引用和对应原件建立摘要。后台上位任务在排队时记录服务商、选定的模型和材料摘要，含出图页清单、概括规则及核算依据。执行时复核，保存意见时在写事务内再次校验。历史引用仍走原有读取规则。HTTP 冲突响应保留在 [请求入口](../markush/claims/layer_review.py)。
  [概括规则](../markush/claims/generalization_rules.py)、[片段分类](../markush/claims/fragment_classification.py) 和 [用语生成](../markush/claims/generalization.py) 分开检查。SQLite 的 `generalization_rule_state` 保存生效规则、内容令牌及对应审计编号。全局发布在同一写事务里检查令牌、写审计和切换规则，备份从同一数据库快照取得两项记录。分层和嵌套剥离共用 [支链操作](../markush/chem/branches.py)，不通过文案模块取得化学函数。
- [agents](../markush/agents/__init__.py) 负责模型策略、受限建议和服务商适配。
  [DeepSeek 分层许可](../markush/agents/providers/deepseek_layering.py)在读取前后核对文件标识、大小和修改时间，只返回当前批次有效的文件摘要。上位服务在选页前比较许可与能力检查所读的范围，缺失或不一致就停止。普通分层的[自动选页与手选校验](../markush/claims/review_packets.py)也受首次许可限制。已选材料在交付和保存时仍逐件复核，文件变化不会触发更换材料。
  [单次适配器](../integrations/codebuddy-stage1/query.mjs)和[会话适配器](../integrations/codebuddy-stage1/chain-session.mjs)按每次请求统计模型与终态。消费完该轮可见事件才交付结果。复用会话时下次发送另计。

  分层、自动证据包和交互拆分用[请求作用域](../markush/agents/model_policy.py)绑定复核函数。SDK 出队、每轮写入管道或交给子进程、托管会话发送提示、直接请求与重试均重新读取当前授权。写管道的线程继承本次上下文，预热进程不保存权限。[复核读取](../markush/projects/access.py)在同一连接上比较只读事务前后的 SQLite 数据版本。并发提交时重读原对象，连续三次仍不稳定时提示重试。文件和进程开关的变化不会推进数据库版本，完整读取材料后再核对许可、概括规则、所用原件和功能开关。检查结束后释放连接，模型调用期间不持有数据库写锁。
  [代表分子试算](../markush/formulas/designs/trials.py) 接收本地核验与可选的建议函数。手绘与代表分子共用[归属规则](../markush/substituents/drawing/ownership.py)。[模型适配](../markush/agents/representative_advice.py) 只接受候选编号和允许的下一步，试算层继续检查覆盖与锁定；本地试算不初始化供应商。
- [exports](../markush/exports/__init__.py) 负责 Word 排版、CDX 与成品回读。正文、范围审计和版本校验可在未加载 Word 库的进程运行。
  可编辑图形从 [CDX 编解码](../markush/exports/cdx_codec.py) 进入 [OLE 容器](../markush/exports/chemdraw_ole.py)，再由 [Word 对象处理](../markush/exports/word_objects.py) 负责嵌入与读回。[导出入口](../markush/exports/chemdraw.py) 统一处理渲染与完整性错误。

## 修改前先找哪一层

| 改动 | 从这里读 | 保持的约束 |
| --- | --- | --- |
| 手选、批选、片段撤销和恢复 | [选择状态](../frontend/src/features/substituents/drawing/drawingDecisions.js) → [连接预览和暂存](../frontend/src/features/substituents/drawing/useDrawingDecisions.js) | 状态转换不发请求。整组建议先验证全部编号，再排除本轮手选。暂存保留片段重做记录，不携带锁定开关、授权或提交凭据 |
| 同名检查、直接保存和主动预览 | [统一保存入口](../frontend/src/features/substituents/drawing/useDrawingSave.js) | 对同一份选择生成请求。修改选择后旧预览失效。保存已成功而刷新失败时，不得重新提交 |
| 切换项目与历史批次 | [工作台](../frontend/src/app/Workbench.jsx) → [历史加载](../frontend/src/features/formulas/useHistoricalBatch.js) | 迟到的读取不能改写当前选择，三个入口的暂存分开 |
| 画布 | [结构编辑器](../frontend/src/features/structure-editor/StructureEditor.jsx) → [选择](../frontend/src/features/structure-editor/useCanvasSelection.js)、[暂存](../frontend/src/features/structure-editor/useCanvasDraft.js)、[别名](../frontend/src/features/structure-editor/useCanvasAliases.js) | 监听随画布释放，撤回与重做保留位点语义。编辑器按需加载 |
| 画布载入及预览 | [结构载入](../frontend/src/features/structure-editor/useCanvasLoader.js) → [预览生命周期](../frontend/src/features/revisions/RevisionSave.jsx) | 识别和转换共享取消信号，原生编辑器写入期间暂缓关闭。选区在导出和回包后均校验。已展示的凭据随最后一个视图释放，拒收的凭据立即回收 |
| 某个编号为何待核 | [核对表](../frontend/src/features/substituents/review/VariableReview.jsx) → [投影](../markush/substituents/review/matrix.py) → [行状态](../markush/substituents/review/status.py) → [来源校验](../markush/substituents/review/proof.py) | 先核验，再考虑真实映射。两个阶段的摘要、列计数和正文待核数共用规则 |
| 写入失败 | [保存服务](../markush/revisions/service.py) → [存储](../markush/storage.py) | 沿用调用方连接，写稿、更新当前版本、任务和审计不单独提交。最终回执失败时一起撤销 |
| 正文或范围不符 | [方向和命名](../markush/substituents/notation.py) → [定义段落](../markush/claims/definitions.py) → [正文](../markush/claims/body.py) | 先检查变量定义、组合限制、取值与来源。生成正文无需创建文档 |
| 导出显示错误 | [片段来源](../markush/claims/fragment_sources.py) → [图形](../markush/exports/figures.py) → [装配](../markush/exports/drafts.py) | 图文分别读回。[旧入口](../markush/export.py) 将对渲染和正文函数的临时替换及恢复转交给实现模块 |

前端从 app 组织页面，features 按业务归属，components 放共享组件，services 放请求适配，styles 只放跨功能样式。后端的计算与存储共享稳定的 [序列化约定](../markush/infrastructure/serialization.py)。核对表投影可在未启动服务、模型和 Word 的进程内独立导入。完整片段和历史验证路径仍会间接加载部分交付依赖。

## 开发检查的隔离边界

`scripts.workflow` 从 Git 读取变更并在临时目录导出受审提交和基线，排除 datasets、instance 与旧构建。测试不借用运行中的服务。开发依赖目录由工作树提供，浏览器使用本地测试服务。检查器和证据只服务于[开发验收](DEVELOPMENT.md)，应用启动、业务计算和数据写入不依赖它们。

验收对照 Git 计划、独立评审、原始日志、测试执行报告和冻结件。交付工具在仓库外用同一基线和候选分别构建，从候选归档启动只读 PowerShell 预检和包内 Python 更新器，并独立核对临时安装的文件内容。程序回退逐文件对照，项目数据恢复另测。

骨架证据包另存仅供服务端核对的摘要，绑定准备时的批次、当前稿和完整候选任务。手工粘贴和自动意见都在写事务内复查。变量导出在布局取图前固定每项的来源结构和标记，逐项核对送绘分子及顺序，包括切口附录。编号和次数另从成品读取。

PDF 解析只读摘要与上传记录一致的字节。本地识别和原页精读使用这些字节的临时副本。交付前复核原件，流式分波和最后写事务内复查原件及精读许可。已成功提交的波次保留，失效波次不替换旧摘录。

重复上传核对既存文件摘要。跨项目复用先保留本次上传，核对临时硬链接实际指向的字节，再替换新文件。无法建立链接时保留新文件并核对索引来源。原件下载从校验过摘要的临时副本返回，发送前复查查看权，完整及分段响应结束后清理副本。

拆分预览、比较、教学和暂存请求通过可选的 `manual_ids` 区分主动手选与批填。暂存另用 `suspended_manual_ids` 记录被排除或撤回暂时遮住的手选。两者均不授权示范。暂存回读逐项核对，恢复时清空示范勾选。[保存历史](../markush/substituents/drawing/catalog.py)在实际提交时记下人工确认的修订、是否同值和原归属修订。同值重选保留原批选来源。普通确认和批填不作为旧示范自动传播。恢复拆分时即使没有手选也发送空的 `manual_ids`。未注明来源且与该图旧归属不符的选择须再确认。旧客户端省略字段时维持原协议。核对页逐号处理和交换记录确认，随同调整的行另记批量来源。

对只有切口和来源修订的旧记录，读取时按同项目、同批次的来源修订查询核对页切口或归属调整审计。匹配时在内存标记 `review_only`，不修改历史行。撤回恢复再核对来源、通式和切口。若旧版已经恢复编号或整张通式，[旧稿来源判断](../markush/substituents/drawing/legacy_origins.py)沿已关闭的撤回或移出事件回查。每步限定项目和批次，核实原编号、通式和切口。后续改号或更换标签时，先用继承时相同的位点映射和取值复核恢复稿与当前稿，再按恢复当时的快照核对事件。复合编辑不能直接映射时，沿同源修订逐步按原继承规则举证。历史恢复的结构来源与当时的父稿可能不同。先查结构化恢复记录，缺少该类记录的旧库只查同项目、同批次下与之完全一致的较早非副本。若多次操作回到同一状态，所有匹配路径必须可核实地指向同一来源，缺失或循环时停止。比对完整决定与规则，规则仅忽略恢复时重写的父稿和说明，不从说明猜来源。遇到歧义或循环即停止，不把恢复本身当作核对页操作。旧试算绑定的历史与当前解释不一致时不能复用旧暂存。

个人画布的写入回执包含保存状态、编辑会话、模式、基础版本与本次序号。[画布暂存](../frontend/src/features/structure-editor/useCanvasDraft.js)只接受当前修改的匹配回执。[拆分暂存](../frontend/src/features/substituents/drawing/drawingSession.js)按原模式回读新令牌、基础版本、任务、偏好和各项选择，核实后才关闭。逐条选择与各组编号只允许顺序变化，不允许重复、缺失或无效条目。片段和批次操作本身须保留顺序，保证下一次撤销或重做仍针对原操作。回执无效或回读失败时保留本地编辑，服务器可能已经收到写入。

[已保存切口](../frontend/src/features/substituents/review/SavedFragments.jsx)按当前稿核对表的通式、片段和切口标识定位切法序号，并比对编号集合。标识缩写只供查看，排序和匹配使用完整标识。

## 同一预览内的示范与试算

[绘图路由](../markush/api/formulas/drawing.py)在同一份任务摘要上校验项目、批次、基础稿、通式和锁定依据。只读的 POST `drawing/guide` 与 `drawing/learn` 共用 DrawingLesson，前者拒绝模型许可与模型请求。[本机选题](../markush/substituents/drawing/guide.py)比较完整菜单和切口环境，预算内只返回一道问题。这个估算不产生保存凭证。

`learn` 默认沿用原有单次分析协议。启用 `refine` 还需本次模型请求、许可和运行配置。[受限分析](../markush/agents/lesson_advisor.py)按文字证据选择候选比较或整批试算，只发送获准文字、允许特征与汇总。比较不能填入，试算由[示范核验](../markush/substituents/drawing/lesson.py)复核。步骤与编号保留在本次响应，单条选择及来源仍用既有暂存与确认链路。发送前和返回时复查当前登录会话、权限与依据。同账号另一次登录不会延长已失效请求的许可。[页面](../frontend/src/features/substituents/drawing/DrawingLesson.jsx)按请求快照取消并丢弃过期回复，改回旧值也不能恢复已失效的请求。

## 第一步的任务管理与核对

基础通式工作区用 `data-stage-one` 限定操作按钮的样式。未建稿时，已有通式模式可从工作步骤打开 `scaffold`。此时导航仍以通式设计为返回点，不写入空的核对页。切换批次、模式或已有正式稿时，失效的手动入口不再恢复。

载入通式时由 `FormulaIntake` 负责恢复导入窗口。直接看主图或从已有预览打开选位由 `DrawingDialog` 区分来源。画布内选位由 `StructureEditor` 在原编辑器上打开，待用户确认后再将通式、X 位与位置规则一起交给预览。

[任务策略](../markush/agents/coordinator.py)在服务端集中规定轮次、单轮时限、总时限和链式试算次数。示范、连接诊断和通用建议使用每次新建的 Task，发送前、排队后及返回时复核本次授权。链式切口保留独立会话，自动设计保留布局协议，两者共用预算表，沿用各自的本机核验。

[调用策略](../markush/agents/model_policy.py)在原有建议接口外层绑定当前请求的截止时间。嵌套调用仅能缩短时限，退出或异常后恢复外层约束，旧接口沿用原授权回调。

[分组核对](../markush/formulas/designs/review.py)汇总每条输入。[既有图核对](../markush/substituents/drawing/recovery_advice.py)在原辅助请求中按重复环骨架给线索。只在无旧稿和受保护决定等条件满足时对最多 32 条短输入试算一个候选。时间限制在计算步骤间检查，耗时过长丢弃附加结果。

另列通式须对原图全部自动匹配编号明确返回不匹配。任何缺项、搜索中断或立体冲突都会撤下该方案。

[候选对照](../markush/formulas/designs/candidate_review.py)只在本机排序或获准评议后计算。按当前批次和方案保留取值证据，复用旧摘要时不推断取值相同。代表分子沿用预览取消信号和统一限时，自动生成继续用原后台任务和搜索时限。

代表分子试算将最初的会话绑定到项目、批次、原始输入和保护条件。送模前、格式修正、追加轮及返回时在稳定读事务中复查。未获授权的请求保留本机路径。

[历史规则](../markush/substituents/drawing/ownership.py)只允许同一通式和当前唯一候选吻合的已确认来源参与建议。恢复链不完整时仍保护旧选项。[基础稿检查](../markush/claims/draft_review.py)按权利要求比对图号、取值、图示和变量位置，提示只放在预览。

历史示范依次核对来源版本、原始取值、所属组、范围摘要和中间改号。辅助比较、后续问题及示范试算共用当前候选的核验结果。

恢复链逐个比对原始记录与当前版本的批次、适用范围和权利要求。仅在一次核对内缓存通式规范化结果与有限的历史快照。

同一来源的多个编号共享版本路径，逐条核实继承关系。若有多条可能的恢复路径，必须全部成立。跨来源再恢复时继续追溯原始决定。

### 候选比较与待核项

候选搜索版本 13 仍可读取旧任务。续算限于同版本和同一批有序输入。跨组搜索未找到整批确定项时，代表分子可获一次有上限的本地试算。候选比较仅在当前调用中使用逐位证据，输出差异与分组计数。小批全匹配候选可另核自由组合。固定图任务采用独立的补算标记，旧任务、固定端口和位置限制不自动启用。共享选择与矩阵筛选不写入正式版本。

在工作台的单图比较中，[跨系列搜索](../markush/formulas/designs/series_search.py)只补充候选。对至少 16 条有效输入、至少 12 种不同结构，若缺少全自动方案，或最佳完整方案平均留在母核外的重原子数不小于固定重原子数，才启动附加比较。按规范结构排序去重，最多取 48 种作初筛。[骨架生成](../markush/formulas/designs/series_frames.py)从环、子环和含杂原子的链段生长。[位点推断](../markush/formulas/designs/series_layouts.py)比较外接位置和元素差异。样本条件只决定试算顺序。常规、延长的附加搜索分别有 10、18 秒软时限。附加搜索和它触发的整批反查计入累计耗时，单独记录，续算时不扣减原有跨组搜索的额度。单组均衡首轮未调用跨组搜索或跨组搜索在返回之前失败时，仍记录附加试算和累计用时，该轮不额外扣减跨组额度。保留已完成的试算，选出至多两张图后逐张核对全部有效编号，耗时另计。不同版本不复用推断结果。


### 同图未匹配系列

首稿已有自动匹配且无保护、偏好和竞争归属时，本机分组核对可针对两至三个未匹配的重复环骨架，各选至多四个代表分子。先保留能通过整批检查的原有局部调整。若尝试另列多组，代表分子不足时可改用该组全体。要求组外每条均明确不匹配、组内唯一归属，原图和各组一起验证回拼与范围。最多 96 条，共用原有三秒软期限，已过时的结果丢弃。此比较不发起模型请求，不返回保存凭证。自动模式的候选搜索、排序和用户明确选择的原图保持原状。

### 批量拆分的提问

显式条件在本机解析。归纳示范只从本轮手选出发，先验证每个假设能唯一复现全部示范，再按覆盖的不同候选特征、编号数和限制数排序。最多给模型八份摘要及本次偏好，不附加清单编号或切口。手填偏好经位点名称转换后随请求外发，拦截本批编号与结构文本，不能替代用户的保密判断。普通提问用 Flash，至少三项、位置有区别且带偏好时用 Pro。只接收列表内的整数索引或放弃，继续使用既有项目授权、超时和失效检查。返回的问题不含可执行选择，用户明确转入文字栏后另走本机整稿核对。历史复核只读取本稿既有记录，不新增表或跨稿记忆。

## 绘图结果、历史证明与兼容入口

批选能力从连接拓扑判断。版本标志只用于区分计算结果。连接网络、并环、共享锚点、链长及可交换端点按受影响的候选域失效。片段投影使用第二版来源标志。化学键值规范化位于 markush/chem/keys.py，请求取消信号位于 markush/infrastructure/ai_preview.py。旧入口转发到同一上下文。

64 行及以上的拆分任务在后台尝试预计算选择簿，事务外完成。HTTP 仍须核对用户、当前版本、任务及完整输入输出摘要，缺失时按需重算。投影在同一授权范围内按最近使用顺序最多保存 8 份，选择簿按项目最多 4 份。每个缓存总量 16 MiB、单项 4 MiB，读回返回独立对象。旧版来源追溯只在未写入且不在事务内的同一连接复用，按数据库数据版本、版本号及原始决定摘要区分。连接关闭后丢弃。

导出旧入口按调用点读取兼容钩子，不改模块类型。API 输出阶段保持原有组件名和引用，模型保留实际所属模块。明确的输入校验使用 InvalidInput，冲突按现有协议处理，未分类的值异常返回隐藏内部细节的 500。

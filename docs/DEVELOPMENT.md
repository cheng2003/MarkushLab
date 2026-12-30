# 开发与验收

[本机环境和样本](../README.md) · [依赖方向](ARCHITECTURE.md) · [规则与反例](BUSINESS_RULES.md) · [交付演练](DEPLOYMENT.md)

## 开发环境

使用项目根目录的 Python 3.12 虚拟环境、requirements-dev.txt 和 frontend/package-lock.json。Windows 下先完成首页的依赖安装。浏览器测试使用 Edge 和本机独立端口，运行前构建前端。保持生产服务、数据和浏览器缓存与测试隔离。

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m scripts.verify
```

统一快检清理子进程的应用与模型配置，开启本地模式，检查导入边界、合成反例、版本事务、片段 Word、打包夹具、文档链接、Node 单测和 Vite 构建。只查后端可追加 `--python-only`。任一失败必须查原始输出。可选的 [CI 配置](../.github/workflows/verify.yml) 仅在仓库变量 `MARKUSH_ENABLE_CI` 为 `1` 时运行。允许远端检出代码、历史和跟踪资料之前保持关闭。没有自动部署步骤。

## 扩展回归

### 代码质量检查

在根目录运行 `npm.cmd ci --prefix frontend/quality --ignore-scripts` 安装隔离的检查工具。开发依赖中包含 Ruff。用 `python -m scripts.verify --quality` 连同快检运行 Python 错误检查、React Hook 调用规则、未定义变量和受控文件的 Prettier 检查。CI 同样使用 Node.js 24。项目运行包不需要这套工具。

`--quality` 还按 [类型配置](../frontend/quality/tsconfig.json) 对绘图状态、选择、决策和预览任务四个纯逻辑文件运行严格的 TypeScript 检查。输入形状见 [绘图类型](../frontend/src/features/substituents/drawing/drawingTypes.d.ts)。增加动作时同步检查分发、撤销、重做、暂存与请求体，补一条单元测试。React 调用方及实际发出的 HTTP 请求仍需浏览器验证。扩大格式检查范围时只加入本次维护的文件。

后端用 [试算类型](../markush/formulas/designs/advice_types.py) 说明本地候选、建议与未取得建议的区别。类型提示不做运行时校验。适配器只能逐字段构造发给模型的摘要，并将回复对照本轮候选和允许的动作校验。修改字段时同步运行 [本地响应反例](../tests/formulas/test_ranking_contract.py) 和 [授权失效用例](../tests/engineering/test_trial_isolation.py)。

在修改前运行 `python -m scripts.check_quality --freeze <新文件>`，完成后运行 `python -m scripts.check_quality --compare <原文件>`。按文件、规则、提示与次数检查新增的导入、重定义和 Hook 依赖提醒。先核对公开转发、pytest 夹具及监听生命周期，再处理存量提醒。避免批量自动修复。新 Python 文件用 Ruff 格式化，新前端文件按项目 Prettier 配置处理。对原有逻辑只格式化本次涉及的独立模块。

### 接口、数据和行为

精简第一步界面时，用 [常规核对与异常提示](../frontend/tests/workspace-v2.spec.js) 核对正常行、正文缺漏、位置待核、加载失败和重试。用 [105 条合成输入](../frontend/tests/workspace-fragment-routes.spec.js) 核查查找、拆分工具、单条例外、保存重开和跨页定位。另查 [切换变量和覆盖暂存](../frontend/tests/workspace-fragment-continuity.spec.js)，确保隐藏无效筛选后，切换分子会正确清除旧条件。

画布交互要验证实际点中的原子与键。折叠侧栏、缩放或切换工具会改变屏幕坐标。先完成布局操作，再从画布重新取点，等相邻帧中的位置稳定后点击。替换原子时同时核对原子总数、连接关系和保存后的实际结构，见 [正文编辑与成品导出](../frontend/tests/workbench.spec.js)。失败时先保留截图、请求和输入，在相同提交复现并解释原因，不能靠延长超时或重跑一次放行。

改动组合限定、分层变量、结构排除或 Word 校验时，运行 `python -m pytest -q -ra tests/delivery/test_artifact_sources.py`。从两种成品的可见子项独立还原搭配，检查可编辑对象和原始编号。分别在绘图、写表和保存时注入错误，并核对排除失败后的版本与任务。

改动 Word 下载权限时，在隔离环境运行 `python -m pytest -q -ra tests/delivery/test_word_access.py`。在真实渲染结束后用另一连接提交权限变化，同时检查响应、附件头和成功审计。正常路径回读图片版与可编辑版，对照历史稿、审核标记和审计目标。

上位分层回归分开注入审计写入失败、任务完成写入失败和提交后中断，逐项核对任务结果与数据库记录。SDK 回归保留真实参数处理和排队，替换运行器以观察交付次数。材料切换在 Edge 分开验证读取失败、快速回访和旧补录请求的成功、失败响应。见 [分层任务测试](../tests/claims/test_model_dispatch.py) 和 [材料交互测试](../frontend/tests/workspace-material-switch.spec.js)。

以下离线回归在专用测试终端运行，只在该终端移除真实服务、模型凭据和在线测试开关。联网实测另按[真实模型与正式版试用](#真实模型与正式版试用)执行。切勿指定既有项目目录。每次使用新证据目录。

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$proof = (New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("markush-" + [guid]::NewGuid()))).FullName
$env:MARKUSH_LOCAL_ONLY = '1'
$env:PYTHONUTF8 = '1'
& $python -m scripts.check_contracts --freeze "$proof\before.json"
& $python -m pytest -q -ra tests --junitxml "$proof\results.xml"
Push-Location frontend
try {
    $env:MARKUSH_BROWSER_PORT = '18765'
    node .\node_modules\@playwright\test\cli.js test --list
    node .\node_modules\@playwright\test\cli.js test --output "$proof\browser"
} finally { Pop-Location }
```

`--freeze` 只新建文件。分别记录基线、上一批和候选的提交、工作区、依赖、输入摘要和构建结果。在候选运行 `python -m scripts.check_contracts --compare <原清单>`。检查 OpenAPI、资源和原有 Python 测试，另核对浏览器用例、Node 用例和跳过条件。请求模型换目录时，重名类的 OpenAPI 引用也可能改变。改用例路径需逐条保留旧名、新名和断言。原始失败、超时、跳过和复跑分列，不能删除旧用例或用最后一次通过覆盖首次结果。

涉及外部模型时，在隔离环境运行 `python -m pytest -q -ra tests/claims/test_model_dispatch.py`。让独立连接在排队、会话就绪、末次授权读取过程中、重试和收到首轮后改变权限或依据。另测无关并发写入、只取消其他预览和已批准 PDF 上的人工补录。复核尚未结束时单独撤回文件许可、修改原件、调整规则或关闭功能，确保没有其他数据库写入掩盖问题。逐次检查假收件端的内容与次数，另查意见、稿件和任务状态。仅检查接口报错无法证明材料未交付。

修改 PDF 导入、索引或任务恢复时，运行 `python -m pytest -q -ra tests/documents tests/projects/test_workspace_consent.py tests/projects/test_workspace_recovery.py`。在合成库中模拟解析版本变化，分别核对扫描页、行内图、在途旧结果、重试和重新确认的单页。另在最终授权读取中途提交删除项目、撤销成员、重建和无关写入，按请求阶段核对假接收端收件及原件、引用和审计。

### 项目协作

运行[采纳预览回归](../tests/claims/test_adoption_preview.py)，覆盖更换建议、缺少凭证、提交中变化和有效保存。规则发布的并发测试须在另一连接中把生效规则与审计一起提交，另核对发送次数。

补测直接保存、采纳意见、另存修订和单一通式立即确认时的引用变化。保留材料未变的正例、另一成员重新试算的正例以及首稿任务完成前后打开工作台的对照。另查手绘结果在途时的成员变化，以及等待响应时换号的旧页面。

```powershell
& $python -m pytest -q tests/revisions/test_current_citations.py tests/projects/test_draft_wait.py tests/projects/test_drawing_membership.py
```

协作规则变动时，先在隔离环境中运行以下检查。用旧成员记录交换两位同事的身份，核对发起人离开后的匹配结果、接手署名、确认人、恢复后的新当前稿及原版记录。对照未开放分层、已换批、并发保存和备份恢复。另在 Word 准备期间撤回共享，核对文件和成功审计是否都被阻止。

```powershell
& $python -m pytest -q tests/projects/test_member_access.py tests/projects/test_draft_delegation.py tests/projects/test_collaboration_roundtrip.py
& $python -m pytest -q tests/revisions/test_history_confirmation.py tests/delivery/test_revision_word_access.py
```

实际界面见[账号与邀请](../frontend/tests/workspace-account.spec.js)和[共同撰写与恢复](../frontend/tests/workspace-collaboration.spec.js)。在临时合成项目中分别以普通成员和管理者操作，检查显示的确认账号、时间、版本和核对范围。单机预览具有管理能力，不能代替普通账号的检查。

核对上位稿正文的正例先等待初始骨架任务结束。另在授权复核过程中连续写入进度，验证快照无法稳定时零交付，稳定后重新请求恰好交付一次。

### 切口与归属

重画与归属回归另跑[相邻环](../tests/substituents/test_adjacent_redraw.py)、[同锚点](../tests/substituents/test_shared_anchor_review.py)及浏览器的[共同成环](../frontend/tests/workspace-shared-anchor.spec.js)、[相邻环核对](../frontend/tests/workspace-feedback-1222.spec.js)、[暂存与重开](../frontend/tests/workspace-fragment-continuity.spec.js)、[手选与示范](../frontend/tests/stage1-drawing.spec.js)。换行序、换原子顺序，重新读取两种 Word 的编号和端向。逐项核对暂缓、锁、同值和改值确认、勾选示范、排除后暂存再恢复。另查[核对页批量调整](../tests/substituents/test_workspace_assignments.py)的来源和重开示范列表，检查旧暂存无来源、升级前缓存的同锚点图与未受影响任务。用[旧稿回归](../tests/substituents/test_review_origins.py)验证历史切口、归属、撤销与恢复的审计范围，覆盖升级之前完成多次恢复、移出通式改名恢复、恢复后改号再改标签、扩展末端、连续恢复副本、改号再改回后有多份相同快照、缺证和重复事件。保留真手绘、非等价映射、历史恢复来源不符及断链的对照。另查可变连接位点的共同成环缓存及受阻通式的暂存偏好。扩展契约比较仅容许预览、比较、教学、暂存新增可选 `manual_ids` 和暂存专用 `suspended_manual_ids`，均最多 1000 个字符串编号。

[相邻环等价定位回归](../tests/substituents/test_equivalent_ring_positions.py)涵盖原子顺序、两套连接键、等价反例、锁定、可变位点与多种切法同现、保存重开和两种 Word 的可编辑对象回读。浏览器运行 [12 月反馈](../frontend/tests/workspace-feedback-1222.spec.js) 中的等价相邻环用例，检查完整片段与核对表的两种高亮，核实版本未改变。另测[锁定行重画](../tests/substituents/test_preserved_ring_gallery.py)，交替锁定一对构型相反的编号。锁定行缺少可用环图时须提示待核，不能借用另一行的构型。

用 `node --test frontend/unit/sdkResponses.test.js` 在本地替换 SDK 事件源。逐个验证单次与会话请求的成功、重复终态、错误次序、模型身份、清理及跨轮隔离。离线事件注入不能证明真实服务会产生这些异常。

修改切口归并或旧稿重画时，运行[归属竞争用例](../tests/substituents/test_assignment_competition.py)及[重画和整理浏览器用例](../frontend/tests/workspace-assignment-competition.spec.js)。分别交换组序和输入写法，检查未确认时的稿头、原子与锚点、重切后的撤销依据、锁定行和重开后的待核原因。

### 自动保留导入通式

运行 [接口与恢复测试](../tests/projects/test_recent_formulas.py) 和 [浏览器测试](../frontend/tests/workspace-recent-formulas.spec.js)。检查撤权、旧会话、错误批次、迟到结果、写入失败、备份恢复与翻页，重开后普通映射号仍需确认。用[剪贴板测试](../frontend/tests/workspace-import-clipboard.spec.js)检查关闭窗口或新选文件后的迟到读取。模式切换和导航测试分别检查导入框和最近列表中的文件名。扩展契约严格核对本次新增的批次内 GET、POST 和独立导入表，保留原识别接口。对实际历史清单仅在离线隔离环境核对读回结果。

### 已有通式的匹配预览

运行 [匹配合成回归](../tests/substituents/test_provided_match_review.py)、[分组单测](../frontend/unit/matchDiagnosis.test.js) 和 [预览浏览器用例](../frontend/tests/workspace-match-review.spec.js)。对照不同环大小、标签、原子顺序及明确构型冲突。另核对 Excel 中重复结构的不同编号，保留逐号保护。整批试算须核对新增与失去的编号、返回原图、保存前的状态及小屏对照。

新增历史工作簿在仓库外建立私有清单。按编号、顺序和结构比对旧输入，重复批次只统计一次，批内重复结构保留每行。同一系列或骨架有交集的批次分开记录，不用作相互独立的留出对照。冻结同一通式，离线比较新旧版本，单列建议试算的变化。

另跑[闭环与读事务反例](../tests/substituents/test_match_review_controls.py)、[示范选择](../tests/substituents/test_fragment_choices_api.py) 和[成员权限复核](../tests/projects/test_drawing_membership.py)。核对芳香性变化的双向反例、固定三键缺失、示范请求复核中无嵌套读连接、权限失效后旧任务不可使用。浏览器验收同时检查临时服务的数据库错误日志。

补跑[环路径正反例](../tests/substituents/test_equivalent_path_matching.py)。覆盖固定环、双端变量、链长范围、异元素、顺反构型、原子重排、搜索截断、固定位置与其他候选。新旧任务分开复测。分别统计可精确回拼、自动采用、需选择、仍无候选的编号，复核每个保留切口。不得将回拼数量直接作为逐位归属正确数。

用[保存重开与改名测试](../tests/substituents/test_equivalent_path_replay.py)确认首次手绘后的纯改名保留私有暂存，实际方案变化不继承暂存。先只保存自动结果，后到取代基页为待定编号选切口，再核对两次已保存的分配。另测两端可互换和原始结构不一致的反例。

### 已有通式预览交互回归

使用独立合成输入运行 workspace-match-hub、workspace-match-review、workspace-preview-agent 和 workspace-preview-exceptions 浏览器用例。检查混合与单类结果、窄屏主按钮、修图与构型试算后回到有效入口、原图返回、部分稿和全部工具。只有未匹配项时在整个预览弹窗检查没有建稿或保存入口。验证等待、无效回复、无比较结果、仅修图和实际比较时的来源提示。只浏览或返回不得写入新版本。历史输入的本机对照只留汇总。

### 分层许可

涉及 DeepSeek 分层许可时，另跑 `python -m pytest -q -ra tests/agents/test_layering_approval.py`。用临时许可文件分别验证字段异常、读取时替换和合法摘要。对照交付测试中的同步和后台结果，核实批准的案例仍可用、未获准的支持材料没有进入提示或证据包，核对意见、生成审计和项目头。

### 规则与画布

修改规则发布、备份恢复或个人画布暂存时，执行 [合成恢复回归](../tests/projects/test_rule_canvas_recovery.py)。用延迟外键验证实际提交失败，用独立备份读取确认未提交规则不可见，用重开检查规则版本、审计及同秒画布淘汰。扩展契约对规则迁移新增的 `generalization_rule_state` 表、`generalization_rule_audit` 索引及所有旧对象核对完整定义。

改动 Word 时追加 `python -m pytest -q tests/delivery/test_artifact_sources.py tests/delivery/test_word_access.py`。在保存和嵌入时分别检查隐藏标记与正常关闭标记，核对两种文件的逐号来源。修改上位下载时，另跑 `frontend/tests/workspace-writing-stages.spec.js` 中的上位稿下载场景，确认预览和列表分别提交各自的令牌。旧格式须复测管理员在预览后或导出期间更换规则。用 `python -m pytest -q tests/claims/test_model_dispatch.py -k guidance` 分别验证有无程序候选与指引是否有效。

### 结构核对回归

用[候选核验](../tests/formulas/test_candidate_assessments.py)的固定端口样本核对可扩展与应拒绝两种组合。找不到候选时报告尝试与失败原因。重开时要核对取值、切口与编号出现次数。相同结构分别来自 001 和 046 时，重复 001 不能补上缺少的 046。用[片段别名编辑](../tests/substituents/test_split_aliases.py)重放历史定义，核对重开前后的编号、同组组合、跨组隔离和 Word 子位句子。见[闭环回读](../tests/substituents/test_complex_closures.py)和[保存预览与重导](../frontend/tests/workspace-structure-review.spec.js)。

## 双端变量展示回归

运行 [骨架与支链](../tests/substituents/test_skeletal_display.py)、[两种 Word 与错误注入](../tests/delivery/test_fragment_display.py) 和 [混合列浏览器用例](../frontend/tests/workspace-fragment-display.spec.js)。另查交换端序、改号、环内外、相邻及同原子成环、直接相连、支链与主链互换、双键氮零氢、外三键碳、内键和楔键。分别复测文字点击编辑、端号、保存重开和下载回读。

实际数据在隔离副本上预先固定通式、切口和预期原子，按批比较旧版与候选的自动选择、未决、回拼、逐位位置和取值。另核图中外部单线与波浪线、真实氢数和内部构型。单条构造通式的回放不代表整批共用同一通式的业务正确率。

## 结构重放和性能

大范围重构在隔离检出中用 `--freeze <新文件> --extended` 同时采集临时 SQLite 库结构、兼容模块名、浏览器用例和 Node 测试。它会执行 Node 单测和 Playwright 列举，需要前端开发依赖。比较时自动读取清单范围。用例按名字与出现次数检查，避免仅改行号就丢失历史对照。动态跳过与失败仍须另对全量日志。新增业务文件自动加入 [依赖方向检查](../tests/engineering/test_dependency_directions.py)，迁出旧依赖时同批移除对应记录。

改动模块路径前后运行 `python -m scripts.diagnostics.compatibility`。加 `--static` 可只看引用与转发结构。快检也会在新进程中验证先导入旧名和先导入新名的情况。扩展契约记录旧名对应的目标。若有意迁移目标，先核对已有调用、替换点和更新包，再单独审查映射差异，不要直接覆盖基准。

```powershell
& $python -m scripts.replays.drawing_review "$proof\drawing" --trace
& $python -m scripts.replays.fragment_index --output "$proof\index"
& $python -m scripts.replays.fragment_choices --output "$proof\choices"
foreach ($size in '12','400','complex') {
    & $python -m scripts.benchmarks.drawing_review $size
}
```

在候选的新目录重跑并给第一条命令追加 `--compare <基线目录>\summary.json`。`--check-original` 仅复现早期快照。比较候选顺序、切口、编号、原子、端序、构型、锁定、未决原因与 Word 回读。400 条样本分按位置和按完整片段两种选择，每种分别跑原序和换序。路径之间允许存在有根据的差异，不能强制合并。历史数据只在其授权范围内本地运行。

一次基准含新进程冷轮和同进程新项目热轮。先测基线自身波动，再同机串行交替至少五对。保存匹配、验证、保存、重开、切口预览、Word、峰值内存和实际核验条数。浏览器另记按钮可用、完整图解码、批选和下载。小样本报中位数与最慢值，不能用减少工作量消除回归。

在隔离的单进程终端运行 `python -m scripts.diagnostics.design_search <本地 CSV 或 XLSX>`。可选 `--extend` 仅在普通搜索未完成时续搜。诊断报告给出有序输入摘要、算法版本、实际短名单、排名、预算及分配与索引摘要。只在独立诊断进程观察试算，不在应用中装载观察器。另用 `--fixed <含 formula 对象的本地 JSON>` 跳过搜索，固定 core、x_sites 与 atom_choices。先比输入和通式，再比分配、索引、重开与回拼。没有候选时 result 为空，不能据退出码认定验证通过。原始结构留在本地。

改动自动设计时，运行[共同环系回归](../tests/formulas/test_conserved_rings.py)和[待核片段排序回归](../tests/formulas/test_pending_cost.py)。用含可选外环、可变链长、立体反例和可交换位点的独立输入，对照首轮和续搜。备选项统计最多处理 8192 个不同的取值文本，超过时保留原始待选项，放弃本次成本估计。另查原有稿件的拓扑、环系恢复和骨架网络用例。

运行[跨系列母核回归](../tests/formulas/test_series_frames.py)，核对部分覆盖、稀有连接位点、相反构型、带电原子、对称多解、取消和超时。用可控时钟验证附加搜索不会挤占后续跨组搜索，同时累计耗时包含两项。覆盖单组均衡首轮、代表分子试算、跨组搜索异常和延长搜索的计时。另用[候选排序用例](../frontend/tests/single-ranking.spec.js)核对较大母核提示始终引用同一张图的自动归属数。用独立合成清单切换候选，确认仍能返回覆盖更多编号的方案。另用[候选互补测试](../tests/formulas/test_pending_cost.py)核对完全包含、独有编号和逆序输入，避免丢弃唯一能自动确定某条输入的备选。

## 单人开发与独立评审

1. 从需求确定一条正常操作、一个必须拒绝的反例、受影响的代码和禁止变化的结果。缺少明确业务标准时保护原行为，登记分歧。
2. 小步实现。先补能重现的用例，按业务命名。Python 模块使用 snake_case。React 组件同名，Hook 使用 useXxx。专属样式随功能，跨页样式放共享层。不要在新代码调用过渡入口。
3. 只读评审者直接看原始差异、调用方和冻结预期。高风险另从数据、权限或结构归属角度查反例。记录位置、条件、影响、严重度、置信度和可复现证据。同一根因合并。实现者不能替独立审查者签字。
4. P0 涉及丢数据、越权和未授权外发，立即隔离。P1 涉及可复现的核心错误、错图和漏包，修复并复测前不放行。P2 记录成本与受影响范围，违反硬性条件时同样阻断。P3 合并处理。高、中、低置信度依次表示可复现、有完整前提的代码路径、尚有假设。低置信度不能抵消严重后果。
5. 在同一候选执行快检和受影响回归。改变导入、打包、凭据、版本或保存逻辑时加做仓库外启动、撤权、晚到响应、失败回滚和历史恢复。对检查器本身用反向导入、删除接口、漏测试、漏资源、坏链接做故障注入。
6. 汇总变更、前后输出、首次失败、复测、缺口和回退点。负责人保留业务取舍和放行权。明示未确认的事项。技术通过、合并、部署和公开分别记录，结论随提交绑定。

## 五份文档的维护

| 变更 | 同一变更中核对的正文 |
| --- | --- |
| 用户入口、样本、环境或能力边界 | README |
| 模块边界、共享状态、请求、事务或资源位置 | ARCHITECTURE |
| 归属、状态、权限、例外、导出语义 | BUSINESS_RULES，附正反例 |
| 工具、测试、规范和审查 | DEVELOPMENT |
| 安装、运行配置、凭据、升级和恢复 | DEPLOYMENT |

每个事实维护一处，其他地方引用。提交前查相对路径和命令，发布前用干净目录复演。无需更新时说明原因。新经验先复现再补自动检查，经独立验证后更新所属正文。工具入口只指路。临时报告、录屏、个人笔记和逐批追踪留在仓库外。数据说明、夹具说明和集成 Skill 随本体维护。


## 测试与工具位置

Python 测试按业务放在 tests 下。合成项目、输入和可复用断言在 tests/support，避免导入另一个测试模块。新增用例优先从最接近的业务目录独立运行，检查它不依赖套件顺序。前端交互放在 frontend/tests，纯函数放在 frontend/unit。

重放、基准和诊断分别位于 scripts/replays、scripts/benchmarks 和 scripts/diagnostics。原脚本名保留命令行和导入转发。工程检查、浏览器服务、安装和更新保留稳定入口。正式扩展回归需要完整的开发检出与相应的已授权本地夹具，增量运行包不包含测试源码。

## 可选的交互复核

在上面的专用测试终端和已构建的 frontend 目录使用。每次只选一个场景，保持 `MARKUSH_LOCAL_ONLY=1`，不要指定 `MARKUSH_BROWSER_DATA`。浏览器会准备临时合成项目并打开操作说明。按说明完成后回到引导页继续执行相同的断言。默认自动运行不会等待人工操作。

| MARKUSH_UI_REVIEW | 用例 | 要观察的现象 |
| --- | --- | --- |
| project | workspace-project-switch.spec.js | 两个项目切换，旧响应不能覆盖新内容 |
| locked | workspace-locked-cut.spec.js | 012 保持人工锁定，其他 11 条可批选 |
| conflict | workspace-name-conflicts.spec.js | 预览和保存时的同名检查使用相同条件 |
| canvas | workspace-provided.spec.js | 暂存冲突后取消关闭，继续绘制时原分子仍在 |

```powershell
$env:MARKUSH_UI_REVIEW = 'locked'
try {
    node .\node_modules\@playwright\test\cli.js test tests/workspace-locked-cut.spec.js --headed
} finally { Remove-Item Env:MARKUSH_UI_REVIEW }
```

审核记录应区分自动断言、截图对照和真实操作者确认。演示结束后临时服务会关闭。

## 新任务与缺陷复现

先核对 `git status -sb`、`git worktree list`、目标分支与实际提交。隔离工作树之外保存证据。先写出具体输入、可观察结果、必须拒绝的反例和不允许变化的行为。分批改动逐批留证，修复后由原评审方向重新核对。主控保留架构和最终验收，简单盘点、日志汇总和链接核对交给可用的低消耗模型。记录实际分工，未能调度时说明缺口。

从实际失败或业务反例出发，独立构造最小合成输入，让旧实现先失败，再用同一断言复测。不能自动复现时写明前置条件、手动步骤和缺口，保留待核状态。例如批选覆盖手选时，断言应落实到编号、决定与保存后重开，详见[归属与例外](BUSINESS_RULES.md)。通用规律回填上表对应章节，临时案例和原始反馈不进入正文。换对话靠仓库入口和可执行用例衔接，不依赖聊天记忆。

## 真实样本与合成回归

影响导入、匹配、拆分、逐位归属、批量操作、保存重开、建议采纳或导出的开发，从定位问题时就用相关的获准历史样本。只改文档、样式或工具且不影响业务结果时，按实际影响验收。真实样本回归与自动分级检查分别留证。

**限定数据边界。** 先核对本机清单、本次授权和隔离条件。原件只读，只对仓库外本机隔离副本做离线分析，禁用外部模型与网络传输，不接正式库。原始内容、可逆变体和可识别项目的特征组合、逐条输出、截图和含材料的日志均留在隔离区，不送入模型、Git、CI 或交付包。故障注入、CI 和入库测试只用独立构造且不含敏感信息的合成数据。这些离线检查中的外部调用用本地替身验证。另用独立无敏感输入做真实模型验证，两类结果分开报告。未授权或无法隔离时不得使用对应材料，保留其他检查并说明缺口。

**先划分，再生成。** 按项目、批次和同源结构系列划分开发批与留出批，避免同系列和重复结构分到两边。留出批不参与提取规律、生成、选择参数或调试。只从开发批统计规模、结构特征的分布、共现关系、例外比例和失败模式。分别生成接近日常分布的样本与专门覆盖罕见组合、边界和已知失败的样本，分组报结果。材料不足或接触过全部批次时标明独立验证缺口，不把同批拆行当盲测。留出批一旦用于排错，转为开发批，另选未用批次复核。

**每种变化都要有判据。** 记录生成方法、随机种子、覆盖类别和预期结果。按改动交叉改变骨架、链长、位点数、对称性、成环、构型和批量规模，叠加锁定、批选、撤销和重开。核实生成结构及变换本身的有效性。正常例应得到事先独立确定的归属，歧义反例应保留待核。比如换行序后同一编号的已锁选择应保持，加入两个无法区分的切口时不得自动猜选。只改编号或复制原结构不算增加结构覆盖。不得用待测程序或模型自身的输出充当期望答案。

**回到实际批次。** 冻结输入、通式、判据和运行条件，比较基线与候选。先复测原批，再检验留出批，保留首次失败、超时和重跑。本地报告只保留必要汇总，逐批列总量、执行量、能判对错的分母、错分、漏分、未决和例外，另列人工示范、改选次数及耗时。回拼、逐位归属、范围完整性和人工节时分别说明。缺少确认的通式、逐条答案、实际操作记录或独立留出批，对应结论标为未验证。合成通过、程序自洽和机器耗时都不能替代实际业务证据。

## 真实模型与正式版试用

**真实模型默认开启。** 用独立模拟项目验证登录后直接预览，不点项目设置。检查新旧项目、普通协作成员、更换登录、失效标记、模型不可用及显式旧许可清单。核对自动建议只发匿名统计，其他手动许可不变。 开发、测试和本人试用默认开启真实大模型。沿用已明确的授权，仅使用允许外发的内容。涉及模型功能时，在独立进程用无敏感输入验证实际响应。分开记录功能开关、模型是否应答和业务效果。服务健康、凭据存在或本地替身通过都不能证明真实模型可用。模型不可用时说明原因和未验证项，不静默降级。历史输入、可还原材料和必须离线的检查仍遵守上节规定，离线设置只作用于相应进程。

**本人试用从正式账号入口开始。** 用户要求启动、打开或试用时，先核对已发布版本、正式服务和模型状态，打开正式版账号登录页。由本人登录、选择或创建项目、切换模式、导入文件和通式。不自动登录或预载样例，不拿开发版、演示库、免登录预览或研发验收流程代替正式版。所需功能未发布时说明版本差异。启动请求不包含合并或发布授权，也不改变项目的数据外发权限。

## 自动分级验收

在开发工作树执行。目标默认用本地 main，跨批可显式给上一批 SHA，最终再相对完整目标验收。先看计划并核对基线。目标前进或分叉须先处理，禁止为缩小范围随意改基线。

```powershell
& $python -m scripts.workflow plan --base main
# 完成提交、清理工作树后，新建本次证据
& $python -m scripts.workflow run --base main --out "$proof\run-1"
```

计划合并共同祖先至 HEAD、暂存、未暂存、非忽略的新文件。改名按删加处理。验收拒绝空差异和未提交内容。不要隐藏本应跟踪的文件。失败、超时、零执行或跳过均停下。复核按当前计划还原命令，将 pytest 的 JUnit 和 Playwright 的 JSON 逐项对照同一候选在执行前列出的用例，再与 Node 的 TAP 日志核对前端单测。清点命令只记录应执行的用例。普通及核心验收还核对原始 quality.json 和 contracts.json 的摘要。修复后换新目录复跑，保留历次 run.json、逐步日志、执行报告和冻结件。旧记录缺少这些原件时重跑。

| 等级 | 适用范围与自动检查 |
| --- | --- |
| 轻量 | 只动五份正文或入口，检查链接、依赖边界与流程自测 |
| 普通 | 限定的流程工具、其测试或共享样式。追加基线质量债与扩展契约对比、verify --quality（含 Node 与构建），涉及前端加浏览器 |
| 核心 | 其余含未知路径。再测合成 CSV、锁定、授权、恢复、Word、手选锁定与下载浏览器场景 |

默认组是最低要求。按业务影响追加具体模块的正反例，交互要覆盖实际改动的页面，核心改动另评估全量离线回归、性能与回退。仅列举用例不能算执行。下方广泛回归示例需另有材料授权，禁止无差别运行依赖 datasets 的整套用例。工具在临时副本中运行可信本地代码，复用本工作树已安装的开发依赖。Windows Edge 交互需要本工作树 .venv，端口 18765 须空闲。进程环境白名单不提供网络沙箱，运行新测试前审查输入和外部调用。

## 合成基准与证据

运行 `python -m scripts.benchmarks.drawing_review 400 position`。另用 `fragment` 和 `manual` 分别核对按片段批选和逐条选择，也可将 400 改成 12。记录每次切口请求的状态与耗时、完整预览时间、最终核对和墙钟时间。逐号核对请求和重开来源，执行条数、证据完整数、通过条数及待核编号分列。旧版基准的 `--module` 和对照脚本的 `--baseline` 可指向可信本地检出中的 `markush/chemistry.py` 或无包依赖的历史单文件。只在单线程命令中切换版本，保持数据冻结，不在服务进程内切换。

Node 清单和执行日志共用 TAP 校验。跳过、待办、取消、部分执行或缺少统计字段都不能通过。复审目录间保留相对位置并一同归档。复核逐轮重读前次请求、各方向原件、问题和提交关系。丢失原件时重新组织独立评审。

## 独立评审记录

主控负责需求与最终判断，可以兼任实施，不能兼任评审。提交后生成仓库外请求，列全主控和所有代码作者的实际标识。轻量至少一名架构评审兼核业务，普通分别委派 architecture、business，核心再加 data 审查权限、原件、外发和数据恢复。每人独立读需求、`git diff <base> <head>`、调用方、正反例与原始日志。只写自己的评审文件，不改受审代码。没有独立评审工具时标记缺席，保留阻断。脚本不发起模型请求。

```powershell
& $python -m scripts.reviews prepare "$proof\review-1" --authors /root
# 按输出 roles 分别委派，给每人相同的 head 和 request 摘要
& $python -m scripts.reviews check "$proof\review-1"
# 修复并提交后生成新请求，沿用原目标
& $python -m scripts.reviews prepare "$proof\review-2" --authors /root --previous "$proof\review-1"
```

请求目录只放 request.json 和要求的角色文件，汇总另存。额外意见必须先核清并纳入评审，不能直接丢弃。任一层重复 JSON 键都拒收。各角色交付 UTF-8 的 `<role>.json`。必填 role、reviewer（唯一实际身份）、head、request、evidence（查过的差异、位置与实际证据），以及 findings 和 rechecks 两个数组，无项也要写空数组。问题逐条填写 key（小写英文、数字、短横线，同根因共用）、location、trigger、impact、severity（P0 至 P3）、confidence（high、medium、low）、evidence 和 hard（是否触犯硬性条件，布尔值）。任一阻断报告都有效。修复须保留旧请求和原件，用 --previous 传递待核问题。原方向复核后在 rechecks 填 key、fix 与 evidence。仍然失败时继续列入 findings。

主控核对实际调度身份、原始答复、差异与历次证据。禁止隐去前轮问题、重开空白轮次、替人写报告或拿相同提交注销阻断。本地 JSON 能检查内容和版本，无法认证写入者身份或证明所有历史都已提供。未获业务确认的判据仍由负责人判断。

## 分支和主线

在 Windows Git 和 Python 3.12 环境中使用。从目标分支开 `feat/topic`、`fix/topic` 等独立分支，名称用小写英文、数字和短横线。提交标题如 `fix(review): preserve locked decisions`，一个提交说明一件事。允许的类型见 `scripts/policy.py`。保留有意义的阶段提交，禁止改写已发布历史。

每个新工作树在根目录运行 `python -m scripts.policy install` 并用 `git config --show-origin --get core.hooksPath` 核实。已有自定义钩子先评估兼容性。安装前须确认 Git 已启用独立工作树配置。仅对新建且不共享的普通检出，可用 `git config --local extensions.worktreeConfig true` 开启。钩子引用本检出的 .githooks，保留该目录。迁移前先准备可信副本，确认来源后再迁移引用。撤销本次安装只在相应工作树取消本次新增的 core.hooksPath。其他检出不会自动继承。Git 客户端的 PATH 要能运行 python。

本地钩子拒绝直接改 main，检查任务分支、标题和待推送的单个同名分支。仅在负责人明确授权此次传输后，为该次进程提供 MARKUSH_APPROVED_URL（此次获准的 origin 实际推送地址，不含凭据）、MARKUSH_APPROVED_PUSH（完整 SHA）、MARKUSH_CHECK_RUN 和 MARKUSH_CHECK_REVIEW（对应两份证据目录），以当前 main 重验。仅允许新建或快进同名任务分支。检查所有新增提交的敏感路径，删除文件不能消除历史记录。路径筛查不能证明材料可外发，另核对接收方、分支、历史与内容。禁止常驻授权。合并、主线同步和发布另行决策，先核实差异、数据和恢复点，再按本次授权临时调整本地主线保护并立即恢复。钩子只能减少误操作，有本机写权限的人能绕过。

按[PR 模板](../.github/pull_request_template.md)逐栏写入可披露的摘要，禁止贴原件、内部路径和未脱敏日志。离线用 CANDIDATE_SHA、TASK_BRANCH、PR_BODY 模拟事件，运行 `python -m scripts.policy ci --base main`，再按相同基线执行流程检查。只有可信代码和材料获准远端处理后才考虑启用 MARKUSH_ENABLE_CI。检出即使排除了 datasets 工作目录，也可能取得历史及相关对象。日志和依赖安装同样涉及传输。当前配置保留人工触发与同仓 PR 入口，不自动上传制品、不部署。CI 不持有本机独立评审原件。

远端限制需仓库管理者另在 GitHub 配置 main 规则，要求 PR、更新后的必要检查，限制强推和删除，确认单人审批可行性。禁用或跳过的任务不能作为通过证据。未获授权不改远端开关或规则。

## 形成验收结论

分批留存每轮的提交、首次失败、复跑和独立结论。最终以当前 main 和完整候选再跑一次，不能拼接不同提交上的通过项。检查原始日志与数量，列举用例不算执行。核实受影响正文、未测环境和人工待定事项。技术验收与[制品回退演练](DEPLOYMENT.md)共用同一提交。超时会尝试终止本次子进程树，复跑前核对测试端口与进程归属，禁止清理其他服务。

复测人工确认后跳转时，阻塞工作台刷新，先打开版本记录再放行，核对停留页面和确认人。分层规则的常规用例须等合成导入任务和覆盖检查完成，另用持续写入用例核对并发拒绝。

复测手工骨架意见时分别换批、换稿和使候选失效，检查意见及审计不增加。对变量来源表和具体取代基，保持编号不变，仅交换送绘结构，分别验证图片和可编辑版拒绝。历史修订须同时测有效排除可恢复和无效排除不换头。

运行 [PDF 合成回归](../tests/documents/test_pdf_reindex_consent.py) 时核对首次解析、重建索引、普通 OCR、手动精读、行内与分波路径。区分交付前替换原件、渲染时换件、交付后撤员及无关写入，分别核对接收次数、原摘录和索引。

原件复用同时测试同项目重复上传、跨项目正常复用及错误原件、创建硬链接时换件、复制后撤权和分段下载。核对实际字节、临时目录清理和原文件是否保留。

核对交互变更时，在已构建的 frontend 目录以本地模式运行 `node ./node_modules/@playwright/test/cli.js test tests/workspace-fragment-continuity.spec.js tests/workspace-fragment-routes.spec.js`。核对新保存或恢复的版本，先等待本版核算完成，再比较各编号的原子、切口和锁定状态。大批次需先等片段目录响应，避免将请求未完成误判为片段缺失。用 `node --test unit/drawingSelection.test.js` 覆盖重复、缺失、畸形与乱序回读。画布、可变位点与普通预览入口均需实测返回和确认，并核对发出的匹配请求。

## 主动示范的回归

依次检查[选题](../tests/substituents/test_active_guide.py)、[接口授权](../tests/substituents/test_guide_gateway.py)、[本机工具与模型替身](../tests/substituents/test_lesson_refinement.py)和[连接抽查](../tests/substituents/test_network_sampling.py)。旧协议要复跑[单次示范](../tests/substituents/test_drawing_lesson.py)。构建前端后在隔离端口跑[异步手选](../frontend/tests/workspace-active-guide.spec.js)、[整批示范](../frontend/tests/workspace-drawing-lesson.spec.js)和[锁定例外](../frontend/tests/workspace-locked-cut.spec.js)。[接口增量](../tests/engineering/test_guide_contract.py)限定新路径与原示范路径同形，并保持多轮请求默认关闭。

自动回归只用合成数据。交给同事前，另用已获准的历史输入做本机隔离回放，只保留汇总。自动推荐的通式、操作模拟和回拼均需与同事实际通式、逐位答案和独立操作记录分开报告。

## 第一步的任务管理与核对

运行[简单取值导出测试](../tests/delivery/test_simple_sources.py)并回读两种 Word。核对正文只显示一次短名称，主动选择附表时仍能逐号查来源。用[正文和环图用例](../frontend/tests/workspace-review-recovery.spec.js)核对图片与引用，用[输入清单用例](../frontend/tests/workspace-input-preview.spec.js)核对键盘、窄屏、缺图行和关闭后的筛选与滚动位置。

用[大环补搜合成测试](../tests/formulas/test_ring_retry.py)模拟首轮时限，复核正序、倒序、缺号、换号、歧义、片段变大和中途取消。用[单图续搜反例](../tests/formulas/test_single_retry.py)核对超时、错号和候选不能覆盖原有自动匹配的情况。另跑[候选展示浏览器测试](../frontend/tests/workspace-goals.spec.js)区分同一任务恢复、筛选编号、明示手选与旧版任务。历史输入只做隔离离线复测，分开报告自然搜索和分支复核。

在隔离项目运行 `frontend/tests/workspace-action-style.spec.js`、`workspace-layout.spec.js` 和 `workspace-position-return.spec.js`。核对三种模式的操作按钮、窄屏换行、正常和异常批次的核对栏。分别从导入、画布、结果预览、保存主图取消选位，另测提交被拒和重做确认取消。结合 `workspace-design-tools.spec.js` 检查首稿入口与保存后导航。

[任务边界测试](../tests/engineering/test_task_coordinator.py)注入时钟、模拟回包和授权变化，核对所有预算、取消和晚到回复。联测示范、连接诊断、候选排序和旧选择恢复。

[旧调用约定](../tests/projects/test_stage1_transactions.py)覆盖授权撤回、迟到回复、无效结果与仅限内容错误的重试。

回归见 [分组反例](../tests/substituents/test_recovery_advice.py) 和 [浏览器两条试算路径](../frontend/tests/workspace-batch-review.spec.js)。按项目预留检验批次后，在隔离环境按获准开发样本的聚合分布独立造新结构。分开统计已知答案、原批复测、留出检验、错漏分、未决和实际操作。不把回拼当成逐位正确，不将历史材料带入仓库。

在原图有自动编号时注入新图未查完、立体冲突、缺少编号和部分匹配，验证不会显示未经排除的系列。

[候选对照测试](../tests/formulas/test_candidate_review.py)覆盖无逐位依据、多解、保护、停止信号和模型迟到。对比历史项目时另固定同一输入和同一张图复算，搜索限时可能影响首选图，不能把两次搜索的命中差异计作算法收益。

[原会话复核](../tests/formulas/test_representative_session.py)在隔离环境中关闭模型，以替身覆盖发送前、排队、纠正、迟到和本机计算期间撤销会话。

[旧选择来源](../tests/substituents/test_review_origins.py)、[逐位示范](../tests/substituents/test_confirmed_rules.py) 和 [基础稿反例](../tests/claims/test_draft_review.py)覆盖恢复事件未闭合、位点重排、缺失定义、图号和取值冲突。实际项目回放与合成测试分开，曾经回放过的批次不得标成全新项目。

[恢复与重存反例](../tests/substituents/test_trace_reuse.py)覆盖指向同批错误版本、原始版本范围过期、错误所属组、来源缺失、重复保存和固定位置。

跨范围反例同时核对单号与整图恢复，保持两侧摘要各自有效，再分别改变批次、范围、权利要求或撤销时的中间版本。保留旧格式与连续恢复的正常例。历史输入在仓库外离线复测，按项目及同源系列隔离留出数据，重合部分单列。

[长历史回归](../tests/substituents/test_long_history.py)用合成的连续版本核对查询次数、不同编号及异常记录的隔离。查询次数只评价读库开销，同事耗时另行测量。

### 减少重复核对的回归

同图与允许探索两套对照都要测，区分均衡首轮和界面继续搜索的最终结果。核查旧任务、正向证据、预算耗尽、代表分子对照、错位、立体例外、共享选择交叠、覆盖范围和重开。补算限每行一次、每批 64 行及共享 2 秒软期限，优先处理搜索受限项，连续三行重现计算失败时停止，超时结果不采用。候选自由组合提示限至多 64 条无警告完整取值，核算上限 128。界面回归含大批首屏、回到全表、精确定位、预览撤销与范围提示。独立合成题可按单次授权测试真实模型，历史输入仍隔离离线。

### 项目示范和减负验收

运行 `python -m pytest tests/substituents/test_project_lesson.py tests/substituents/test_conditional_lessons.py tests/substituents/test_drawing_lesson.py`。检验配对长度、排除条件、标签歧义、锁定、历史来源、未授权、无效索引及迟到回复。分别回归旧的逐条选择、分组、批填、撤销、暂存、保存重开和未核完范围的只读入口。

同一输入和目标下对照原有片段批选、明确文字和两条示范后归纳。比较逐号切口及保留数，分列示范数、规则确认、未决和额外组合。区分模型选出的规则与本机首选是否相同。记录脚本和模型等待，实际人工时长单独采集。模型联调仅使用获准外发的独立模拟材料，历史回放单独离线执行。

## 全量前端检查与本机历史回归

普通与核心任务的 quality-delta 同时对比计划基线与候选的全部 src 下 JS、JSX。可用 python frontend/quality/check-new.py --base <基线提交> 单独复验。ESLint 与严格 checkJs 对比新增诊断，Prettier 核对变更行，保留原有受控文件的严格检查。运行 python frontend/quality/test-check-new.py 可核对增量比较的正反例。存量问题单列，不以总数抵扣新问题。

三处历史回归只在专门的离线进程执行。由仓库外隔离程序在授权范围内按批暂存只读副本，禁用联网和外部模型，设置 MARKUSH_LOCAL_ONLY=1、MARKUSH_ISOLATED_CASES 指向该次私有暂存目录，用隔离 Python 和独立临时库运行。没有暂存目录时这些用例显式跳过，不计入历史验收。不得在 CI 设置此目录。

### 自动建议的独立核对

合成数据运行 tests/substituents/test_preview_agent.py、test_repair_tools.py、test_project_preference.py 和 tests/projects/test_preview_agent_guard.py。另跑 frontend/unit/preferenceCoach.test.js 及 workspace-preview-agent、workspace-match-hub、workspace-preference-coach、workspace-active-guide 四个浏览器套件。核查无新增操作、逐项与组合核算、选择后撤销、试图后返回、保存前稿头不变、迟到回复丢弃、权限撤销和模型失效。本机回放固定基线通式，分别统计潜在组、联合核验通过的建议、人工采纳和例外。无人工实测不推算节时。真实模型仅用独立合成资料。

预览界面不显示批次勾选框和模型服务商说明。核对未批准、不匹配、失效、已批准的合成批次，确认页面不会代为声明用户同意。

新增契约仅允许从原 drawing/assist 复制出只读 drawing/agent，新增 PreviewAdvice 和 ProjectPreference 两个严格请求结构，并允许 DrawingLesson 新增可选 coach 和 project_rule。执行 tests/engineering/test_preview_agent_contract.py 检查缺字段、默认值、范围和其他路由变化。另跑 workspace-fragment-continuity.spec.js 核对位置批选与片段重做交叉场景、撤销前后编号及整批建议入口。

项目范围控制复核 tests/projects/test_project_preview_permission.py、tests/engineering/test_project_preview_contract.py 和 frontend/tests/workspace-project-preview-permission.spec.js。新增接口限 GET 和 PUT /api/projects/{project}/preview-permission。另跑 tests/substituents/test_preview_comparison.py，至少覆盖候选改序、不同端口编号、同分、弃权、预算、局部失败及整批重验。将未选、无法比较、未通过核对和超时区分开，记录范围核完状态及清单外组合，不将预选量当作正确数。

# 工作台旧版能力核对

初次盘点对照重构前的 `ecb4ba9` 与工作台基线 `0333963`。第二轮直接对照 `ecb4ba9` 与 `e00f87b`，另行验证修补后的行为。核对单位是用户操作和保存结果。接口存在、组件可导入、回拼总数相同，都不能单独证明迁移完成。

## 每次需要核对的行为

1. 按输入行导入。保留重复结构的不同编号，分别列出无法解析、多组分、未指定立体信息等情况。
2. 区分系列合并后的覆盖、一张通式可回拼的编号、自动确定的编号、有多个可行选项的编号和搜索未完成的编号。系列里的固定结构也需单列。
3. 对同一张图按编号比较原子变量、带方向的连接端点、立体信息和碎片归属。原始输入、反向求解和再回拼均应一致。保留人工选择、撤销、排除和锁定。
4. 在原图、改号、加位和更改连接四种操作中验证哪些旧取值仍可复用。只对同一非手性原子上的可交换单键端点进行等价归并。换号后要求全图有可证明的对应，互换位置本身改号且无法区分时保留待选。
5. 分别验收原始清单的回拼和权利要求范围。额外组合、未核完范围和缺失编号需要独立判断。任何自动选择都不能批准额外组合。保存前检查、另存版本和显式审核继续生效。

## 可复现检查

在仓库根目录运行 `python -m scripts.audit_workspace_batches`。也可在命令后列出一个或多个 CSV、XLSX 路径。默认检查 `datasets` 下全部 CSV 和 `datasets/colleague_projects` 下全部 XLSX。大批量会执行实际搜索，可能需要数分钟。

脚本只运行本地计算，逐批输出一行 JSON。它先比较系列与单图，按工作台规则在首轮未完成时继续单图搜索，再把首选图交给整批拆分。重匹配只绑定首轮自动分配，使用内存中的已有稿，绝不替用户选择待核项。真实持久化另由接口测试和浏览器测试检查。

| 字段 | 阅读方式 |
| --- | --- |
| total、valid、unique | 原始行数、可计算行数、可计算行内的不同结构数 |
| groups、fixed_groups、series_verified | 系列分组数、其中无可变位置的组数、系列整体按编号回拼数 |
| balanced、single | 初始比较和按需进行的单图续算。seconds 是从启动到该轮结束的累计耗时 |
| forward、matched、equivalent | 有回拼证据、自动确定归属、自动确定中经等价归并的数量 |
| ambiguous、pending、limited | 多解、尚不能确定或未匹配、搜索是否受限。受限与有无可用候选是两个维度 |
| replay.first_auto、replay.replay_auto | 以候选图重新整批拆分、再按旧归属重匹配时的自动确定数 |
| series_replay | 在各系列原编号内反向求解。分别统计保留原值、多解、未匹配、固定结构和保护项。不会将每个系列重新应用到其他组 |
| replay.changed、replay.incorrect | 自动归属发生变化的编号数、两次自动结果中未能还原输入的次数 |
| replay.incorrect_rows、replay.input_stereo_rows | 两次回放合并去重后，还原失败的编号数、按输入补回可唯一定位的母核构型且还原一致的编号数 |

回放与工作台使用同一条输入的构型证据。只有原通式未指定、输入已指定且能唯一对应的母核手性中心可以补回。已指定但冲突的构型仍须报错。同一编号在首算和重开各失败一次时，incorrect 为 2，incorrect_rows 为 1。

结果受搜索时间和机器负载影响。每批应保留统计、程序版本、首选图来源和异常原因。不得把未核完的范围当成零额外结构。工作簿仅含分子输入，不能用于证明通式符合发明人意图。

## 旧版 17 个浏览器文件的核对表

下表的前端名称均指 `frontend/tests` 下的同名 `.spec.js` 文件。后端名称指 `tests` 下的 `.py`。下表按业务能力归类，逐条浏览器复测结果见下文。

| 旧用例 | 当前入口与检查依据 | 结论和边界 |
| --- | --- | --- |
| site-label-roundtrip | workspace-name-conflicts、workspace-writing、test_site_mapping | 已覆盖改名占用、来源定位和结构映射。已重放 R1、环A、环B 的多轮改名，逐次刷新核对取值 |
| stage-02 | workspace-writing-stages、workspace-v2 | 已覆盖分层、证据变动、保存与恢复。模型建议质量待专业验收 |
| stage-03 | workspace-writing-stages | 已覆盖现有技术对照、来源变化和修订失效。检索完整性待验收 |
| stage1-agent | workspace-rematch、workspace-assignments、test_drawing_advisor | 主画布恢复安装开关和本次授权。浏览器使用模拟响应，未验证真实模型 |
| stage1-canvas-selection | workspace-first-use、workspace-series、workspace-provided、test_structure_locks | 已覆盖框选、锁定、X 位、变化和取消。手性、断环、复合选区仍保留拒绝路径 |
| stage1-claim-pairs | workspace-design-tools、workspace-writing、test_drawing_limits | 已覆盖组合限定、预览和取消。已重放同级互斥、交叉配对、固定单变量、取消可选限定和审核失效 |
| stage1-decisions | workspace-first-use、workspace-assignments、test_stage1_decision_reuse | 已覆盖定位、锁定、释放和旧决定复用 |
| stage1-designs | workspace-goals、workspace-v2、stage1-schemes、test_formula_design | 已覆盖单图、分组、续算、比较、采用和回到原稿。已核对大环双投影和闭环候选，未证明所有大环可搜索 |
| stage1-drawing-entry | workspace-provided、workspace-rematch、test_drawing_scratch | 导入默认只校验。已覆盖整批预览、保存、恢复和原图重匹配 |
| stage1-drawing-ux | workspace-provided、workspace-batch-cuts | 已覆盖取消、暂存、重开和发生冲突后的选择保护 |
| stage1-drawing | workspace-batch-cuts、workspace-rematch、test_drawing_batch、test_cut_rules | 已覆盖多位整批、链和分支扩展、例外、拆分要求、单次授权。复杂闭环和多锚点仍须单独核对 |
| stage1-include | workspace-assignments、workspace-status、workspace-writing | 已覆盖补位、排除、未匹配和再核对。已重放原图补入、改图默认范围、选择补入及双位切口取消重选 |
| stage1-overview | workspace-layout、workspace-design-tools、workspace-status | 已覆盖布局和状态显示。特殊屏幕和全部双端片段显示待核对 |
| stage1-trace-ux | workspace-provided、workspace-writing、workspace-design-tools | 已覆盖从变量追溯输入与返回。已重放多处骨架对齐及相连 R 位等价定位，其他桥连仍需人工检查 |
| stage1-verification-1215 | workspace-v2、workspace-projects、workspace-first-use、test_stage1_stereo_and_search | 已覆盖异常输入、核对、锁定和额外组合。历史稿只读、双窗口过期保存、审核摘要绑定均已做浏览器检查 |
| stage1-version-ux | workspace-import-flow、workspace-projects、stage1-schemes | 已覆盖切换、版本只读、导出和返回。历史位置以版本序号显示，短码不再作为操作依据 |
| workbench | workspace-account、workspace-projects、workspace-v2、workspace-writing | 登录、导入、手绘、批处理、正文、Word 有相应检查。成员管理和通用反馈入口按既有精简记录保持移除 |

## 本轮新增的回归保护

- `test_drawing_rematch` 对照两组非连续编号、相反于首选的旧方向、重排输入、锁定、排除、改号、失配和重复归属。代表分子与手绘入口共用相同的等价核对。
- `test_drawing_rematch` 还覆盖环外双键连接变量引起的芳香性表示变化。仅在常规定位失败时对受影响的环补查候选，所有取值仍按原始键型、构型和完整编号回拼。
- `test_single_formula_review` 用可控时钟检查续算时间分配。超时返回仍标记未核完。整批单图的实际搜索另由 `workspace-goals` 验证。
- `test_cut_rules` 核对多个类别中明确的偏好能否带入全部符合的编号。有额外结构时仍需用户检查并确认。
- `workspace-rematch` 检查实际刷新后原图重匹配、当次授权与重载不重发。`workspace-provided` 检查只打开画布不写个人备选，以及真实修改的暂存失败仍有提示。
- `stage1-schemes` 从高级设置进入指定骨架，并使用可见版本号定位历史记录，同时核实对应版本和不同 Word 导出地址。

仍需独立验收的内容包括实际模型服务、桌面 ChemDraw 打开后编辑保存再重开、原始发明材料支持程度和专业范围判断。

## 第二轮直接对照

从旧提交独立提取后端及原始用例，在旧代码与工作台分别运行。两次测试使用隔离数据库、同一 Python 环境、同一组输入。旧版 1,359 条后端用例中，1,296 条两版直接通过，17 条在纯本地模式都受阻，46 条只在工作台失败。禁用真实外连、启用模拟服务和分层权限后，17 条在两版均通过，另有 23 条原样通过。其余差异分别用当前契约验证。

| 数量 | 原因 | 复核方式 |
| ---: | --- | --- |
| 11 | 旧预览测试直接建表，缺少工作台初始化和批次标识 | `test_preview_isolation` 核对隔离、回收、并发和过期 |
| 7 | 拆分、整批比较和材料识别新增授权，后台发送前复核权限 | `test_linked_r_position`、`test_stage_01`、`test_ocr`、`test_concurrency` 核对模拟请求和授权 |
| 3 | 明确恢复历史版本时恢复当时的拆分示例和排除记录，当前锁定另外保护 | `test_stage1_decision_reuse` 分开核对普通切换和显式恢复 |
| 1 | 下载的工作簿模板改为空白 | `test_stage_01` 填写后上传，核对前导零和原编号 |
| 1 | 整批拆分直接导入工作台路由的私有函数 | 提取到 `linked_solver.single_anchor_fragment`，重跑模块依赖、整批和示教切分检查 |

旧版浏览器用例共 157 条。第二轮验证以下 7 个文件的 22 个场景，其余 135 条在第三轮逐条对照。旧版使用原始入口，新版按工作台流程进入相同操作。

- `site-label-roundtrip` 核对重名后直接更正、重新选位、反复改名和刷新。重名提示的临时选区不能当成用户手动框选的结构。
- `stage1-trace-ux` 核对显式溯源自动展开、逐行高亮及返回焦点。普通换行保持折叠。
- `stage1-include`、`stage1-claim-pairs`、`stage1-designs` 覆盖改图后补入、从属项限定、闭环和双投影等场景。
- `stage-02`、`stage-03` 核对材料回查、范围变化、确认、下载和只读历史。Word 地址必须绑定当前稿。模型可用性和授权请求用模拟响应检查，未接入外部模型。

复测时在 `frontend` 目录使用隔离测试服务，设置 `MARKUSH_LOCAL_ONLY=1` 与 `MARKUSH_BROWSER_STATIC` 指向新构建的静态目录，运行以下命令。不要将测试服务指向实际项目数据。

```powershell
node ./node_modules/@playwright/test/cli.js test site-label-roundtrip stage1-trace-ux stage1-include stage1-claim-pairs stage1-designs stage-02 stage-03
```

## 第三轮逐项浏览器复测

对照重构前的 `ecb4ba9` 和从 `823d71e` 开始修补的工作台。按文件和场景标题核对，参数化用例逐个计数。同一场景重复执行只计一次。旧版 135 项首轮通过 130 项，1 项选键单独复测通过，4 项在隔离环境模拟模型可用状态后通过。模拟只改变浏览器收到的功能开关并拦截模型调用，服务器保持本机模式。

| 旧版测试文件 | 原场景 | 新版保留功能 | 主要检查 |
| --- | ---: | ---: | --- |
| stage1-agent | 6 | 6 | 单轮、多轮、授权、取消和本机复验 |
| stage1-canvas-selection | 14 | 14 | 选键、母核、锁定、连接方向、环、X 位、合并和撤销 |
| stage1-decisions | 5 | 5 | 单条及批量决定、冲突、解锁和只读限制 |
| stage1-drawing-entry | 9 | 9 | 续办、例外、暂存冲突、历史稿和跨批隔离 |
| stage1-drawing-ux | 2 | 2 | 退出保护和修改前的选择 |
| stage1-drawing | 34 | 34 | 首次绘制、整批示教、切分位置、排除、补位和范围续算 |
| stage1-overview | 3 | 3 | 等待提示、三种视口、双端桥接片段 |
| stage1-verification-1215 | 14 | 14 | 组合矩阵、只读预览、切换、审核、并发冲突和历史恢复 |
| stage1-version-ux | 6 | 6 | 读取失败、恢复回执、重复提交防护和 Word 实际格式 |
| workbench | 42 | 41 | 项目管理、通式比较、图文编辑、串联变量、子变量、核算和导出 |
| 合计 | 135 | 134 | 另有 1 个通用反馈入口按既有精简决定移除 |

合并前轮 22 项，157 个旧场景中有 156 个保留业务能力。原来的反馈提交、列表失败和重试没有恢复。现有测试验证工作台不展示反馈入口且不发起列表请求，后端数据隔离另由 `test_feedback_is_isolated_and_visible_to_admin` 验证。画布测试另有 1 条新版用例，检查重新载入代表分子后是否仍应沿用原图。因此这 17 个文件现在有 158 条测试。

### 补齐的操作

- 在通式比较页改图、改规则或确认拆分后，跟随这次保存返回的新版本，保留原输入行、系统稿展开状态和针对本次修改的回执。换批、切换到其他页面或另一窗口更换版本时不套用这些状态。历史稿仍只读。
- 候选结果异步到达后保持已经展开的高级设置。待选、排除和未匹配明细中的“返回手绘继续核对”可直接打开手绘窗口。只有本图已采用的编号都指向同一通式时才提供对应的继续核对操作。
- 在自动生成候选的入口显示任务排队、已用时间、当前阶段及进度。后台有参考耗时才显示预计区间，超过区间仍继续等待真实结果。进度测试以模拟任务时钟重现各阶段，最后采用实际计算出的分组并核对还原数。
- 从覆盖范围切回权利要求草稿时收起原核对面板，展开系统稿并定位到含 Word 导出的稿件标题栏。

### 保留的产品差异

导入后先校验清单，生成候选和创建基础稿分别由用户发起。未指定手性或顺反的结构按原样纳入并在审核时提醒。已有稿的整批手绘操作位于“通式设计 → 比较通式方案 → 高级设置”。历史版本通过序号、标题和实际绑定的稿件定位。X 位取值预先滤除不含所选元素的选项。还原数、连接位置归属和正文覆盖范围分别验证。

### 复测入口

在已安装依赖的 Windows 工作区，从 `frontend` 目录运行。每次启动使用独立的临时数据库和静态目录。涉及画布坐标及耗时较长的搜索在机器繁忙时可按文件单独复跑。

```powershell
$env:MARKUSH_LOCAL_ONLY = '1'
$env:MARKUSH_BROWSER_DATA = $null
$run = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$env:MARKUSH_BROWSER_STATIC = Join-Path $run 'ui'
npm.cmd run build -- --outDir $env:MARKUSH_BROWSER_STATIC
$cases = @(
  'stage1-agent', 'stage1-canvas-selection', 'stage1-decisions', 'stage1-drawing-entry',
  'stage1-drawing-ux', 'stage1-drawing.spec', 'stage1-overview', 'stage1-verification-1215',
  'stage1-version-ux', 'workbench.spec', 'site-label-roundtrip', 'stage1-trace-ux',
  'stage1-include', 'stage1-claim-pairs', 'stage1-designs', 'stage-02', 'stage-03'
)
node ./node_modules/@playwright/test/cli.js test @cases --output (Join-Path $run 'results')
```

模型返回质量、桌面 ChemDraw 内修改再保存和专业人员对具体保护范围的判断，需要单独验收。

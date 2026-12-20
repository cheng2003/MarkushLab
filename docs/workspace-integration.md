# 五步工作台整合与试用

2026-12-17 · 第一批 · `dev/markushlab-v2` · 起点 `523bdc8`

本批按同事需求第 9、12、30、45、469、484 行梳理旧功能。主界面只保留五步，日常操作不要求项目审核或现有技术对照。需要继续做分层的项目仍按原权限和审核规则推进。旧侧栏、第二套阶段导航、经典界面开关、重复的项目查找和多处整稿恢复按钮已删除。已有结构、版本、证据、校验和模型接口继续使用。

## 2026-12-19 更新 · 基础通式的四项模型建议

正式账号服务以 `scripts/start.ps1` 绑定本机 127.0.0.1 的 8765 端口。以下为该启动方式的默认值。每项均可用同名进程环境变量独立设置，1 启用，0 关闭。修改后需重启服务。登录后的 /api/me 返回 workspace_agents，启动日志也记录四项实际可用状态。

| 环境变量 | 默认值 | 主动触发方式 | 发送至 WorkBuddy 的数据 |
|---|---|---|---|
| MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES | 1 | 从代表分子开始 → 比较代表分子 → 请 AI 比较候选 | 受限候选动作、原子和键序号、还原和待确认数量等摘要 |
| MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS | 1 | 取代基核对 → 比较取代基归属或单切口 → 请 Agent 比较归属 | 位置、片段特征、预设偏好、候选范围与数量 |
| MARKUSH_WORKSPACE_AGENT_MERGE | 0 | 合并通式时勾选模型评议 | 分组、骨架保留、变量和额外组合统计 |
| MARKUSH_WORKSPACE_AGENT_EXAMPLES | 0 | 正文中的请 AI 筛选扩展示例 | 类别统计及规则库候选名称 |

仅向获授权的外部模型提交可分享的数据。四项均需主动请求，建议不自动存稿。关闭选项仍可使用本机试算、手动归属、合并和规则库示例。缺少可用的 WorkBuddy SDK 或启用 MARKUSH_LOCAL_ONLY 时四项全部不可用。原 MARKUSH_WORKSPACE_AGENT 不再授权任何功能。直接运行 Python 时默认全关。以下为早期开发环境说明，测试端口和数据目录与正式服务分开。

## 试用入口

打开[账号工作台](http://127.0.0.1:28747/)。这个开发实例是独立空库，使用小写公司邮箱注册测试账号，密码自行设置。原项目、账号和登录状态不迁移。启动后只监听本机，不能作为正式内网服务。试用请选合成示例。

从工作树根目录运行以下命令。首次启动前准备好 Python 虚拟环境及项目依赖，并在 `frontend` 和 `integrations/codebuddy-stage1` 中分别完成 `npm.cmd ci`。已构建时可直接执行最后一行。

```powershell
Push-Location frontend
npm.cmd run build -- --outDir dist-integration
Pop-Location
& .\scripts\start_workspace_v2.ps1
```

脚本使用本工作树的 `frontend/dist-integration`、`instance/workspace-accounts` 和独立的会话 Cookie，不加载正式启动脚本。关闭窗口前可按 Ctrl+C 停止。旧开发预览的目录 `instance/workspace-v2` 和端口 28746 继续隔离。两边互不导入项目。工作台不再依赖 `MARKUSH_WORKSPACE_V2`，遗留的 `?classic=1` 参数不会切换页面。

默认读取现有用户的 WorkBuddy 配置。AI 候选评议、代表分子建议和高级合并沿用原有模型调用与确认流程。未配置时仍可进行人工编辑与结构核算。测试时可加 `-Offline` 阻止外部模型调用，登录和页面保持相同。此次没有更换模型，也没有用真实公司项目测试。

## 旧功能去向

| 原任务 | 新位置 | 主要实现和验收要点 |
|---|---|---|
| 登录、注册和项目列表 | 顶部切换项目、新建项目 | `main.jsx`、`ProjectMenu.jsx`。一个选择框同时查找与切换，创建人仅在接口允许时显示。 |
| 文件导入和整批计算 | 导入化合物 → 通式设计 | `DesignWorkspace.jsx`、`workspace.py`。CSV 或 Excel 先校验，原行号和错误保留，不自动采纳方案。 |
| 已有通式、手绘、代表分子、自动候选 | 通式设计的三种起点 | `Workbench.jsx`、`FormulaIntake.jsx`、`Representatives.jsx`、`DesignOptions.jsx`。可以复用历史通式的一张图，整稿恢复有独立确认。 |
| 单一通式、逐层合并、AI 深化与组合规则 | 通式设计 → 高级通式设置 | `structures.jsx` 复用规则编辑器、候选比较和保存影响核对。 |
| 明细、追溯、示教、锁定和重画 | 取代基核对，复杂问题进入切分与归属 | `VariableReview.jsx`、`CutDialog.jsx`、`structures.jsx`。按编号或变量核对，进入工具时沿用当前行。只需取代基时可直接导出。 |
| 核算差异与确认 | 核对与审核 | `ProjectTools.jsx`、`routes.py`。已审核基础稿可建立修订稿，复制锁定和归属信息后重新核算，原审核记录保留。 |
| 参考专利、本案依据和意见 | 项目管理 → 专利材料与依据、审核意见 | `materials.jsx`、`reviews.jsx`。可上传、选择依据并回查 PDF 原页，意见按账号开放范围显示。 |
| 范围概括、案例分层、从属项 | 分层与范围 → 案例与分层撰写 | `WritingDesk.jsx`、`layering.jsx`。保留基础稿与分层稿的不同数据结构，分层建议采纳时核对变更。 |
| 指定现有技术、命中和修订 | 已审核项目的项目管理 → 现有技术对照 | `priorArt.jsx`。不增加第六步。已保存的对照修订稿可在第四步接续处理。 |
| 正文、图形和 Word | 正文与导出 | `WritingDesk.jsx`、`ProjectTools.jsx`、`routes.py`。基础稿保留编辑和按变量选取。分层及对照稿显示对应版本正文，Word 优先嵌入 ChemDraw 对象，嵌入失败时可回退图片。后两类 Word 沿用原审核附页。 |
| 版本、成员、反馈与删除 | 项目管理 | `ProjectMenu.jsx`、`ProjectTools.jsx`。整稿恢复仅限同批次，另存并核算。成员和删除由服务端校验权限。删除需明确确认，沿用项目归档语义。 |

## 验证与边界

- 后端 15 份专项测试共 178 项通过。包括普通账号、权限、冲突、锁定、结构核算、导出和工作流。Starlette 对测试客户端的依赖给出一条弃用警告。后续调整了分层稿和修订稿的 Word 导出，重跑其中 32 项，嵌入成功、失败回退及图片版文字一致性均通过。
- 本机 Edge 使用独立临时库。20 个场景通过，包括 146 条不同合成结构逐行反查、临时编辑恢复、空白项目名、加载时切换项目、删除取消和确认、材料回查与 Word 下载。额外在允许外部模型的配置下复跑注册与授权，禁用模型任务且无真实模型请求。
- 旧浏览器脚本中仍有部分依赖旧侧栏或导入后自动建稿的用例，尚待逐项迁移。上述结果只覆盖指定回归。构建仍提示按需加载的绘图编辑器包较大。
- 实际下载基础稿、分层稿、对照修订稿各一份，逐份读回文字和一个 ChemDraw 嵌入对象。在桌面 Word 16.0 中操作副本，修改文字、保存、重开后，三份文件均保留改动和嵌入对象。分层稿副本激活对象时出现 ChemDraw 许可窗口，未能修改化学结构，改图后保存和重开尚未验收。
- 真实模型效果、复杂化学边界、IP 业务验收和正式数据迁移仍需单独验证。此次未部署。
- 后续工作以同事文档的逐项审查为依据。优先核对复杂取代基的归属与完整性、Agent 建议的采纳边界、分层正文与核对附页分离，以及实机编辑后回读。

以下命令在独立工作树的新 PowerShell 会话中执行，测试机需有 Edge。测试服务另用临时目录和空闲端口，所有样例均为合成数据。

```powershell
$env:MARKUSH_LOCAL_ONLY='1'
$env:MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES='0'
$env:MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS='0'
$env:MARKUSH_WORKSPACE_AGENT_MERGE='0'
$env:MARKUSH_WORKSPACE_AGENT_EXAMPLES='0'
$env:MARKUSH_ENABLE_LAYERING='1'
$env:MARKUSH_BROWSER_PORT='28827'
Remove-Item Env:MARKUSH_BROWSER_DATA -ErrorAction SilentlyContinue
$env:MARKUSH_BROWSER_STATIC=(Resolve-Path 'frontend/dist-integration').Path
Push-Location frontend
node node_modules/@playwright/test/cli.js test stage-02.spec.js stage-03.spec.js workbench.spec.js:44 workbench.spec.js:82 workspace-account.spec.js workspace-provided.spec.js workspace-v2.spec.js --timeout=65000 --reporter=list
Pop-Location
```

## 回退

停止本开发实例即可退出试用。需要对比时可以从本批起点 `523bdc8` 单独检出并重新构建，使用自己的测试目录。Git 回退不恢复数据库和附件。任何正式接入都需要先单独备份并验证恢复，且须另获批准。

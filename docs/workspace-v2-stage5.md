# MarkushLab V2 · 撰写工作台与五阶段联调

2026-12-17。在独立分支 `dev/markushlab-v2` 完成联调。本文中的启动方式、暂存和 Word 默认项适用于当前版本，覆盖早期阶段记录中的旧默认值。

## 运行与数据

在独立工作树内安装 Python 依赖，分别在 frontend 和 integrations/codebuddy-stage1 执行 npm ci，在 frontend 执行 npm run build。回到工作树根目录，在 PowerShell 执行 `& .\scripts\start_workspace_v2.ps1`，打开 [工作台](http://127.0.0.1:28746/)。服务只监听回环地址，使用免登录预览身份。仅供本机开发试用，不可直接暴露给同事或接入正式库。开发数据在此工作树的 instance/workspace-v2。空库可直接导入，试另一组样例时选“新建项目”，无需删除旧项目。

预览启动时尝试读取当前用户的 WorkBuddy 配置。未配置时只保留结构核对和人工操作。隔离测试可显式传入 -Offline。页面右上角显示配置状态，调用时仍可能超时。新增候选评议只提交本次候选代号、动作类别、原子序号和统计量。扩展示例筛选只提交类别统计和候选名称。仅在点击对应 AI 操作后发送，候选选择需要再次核对。经典功能、图片识别等有各自的输入和外发边界。未获授权的结构、图片和说明文字不能发送。

## 入口和实现

|原有能力|新版操作|代码和数据来源|适用范围|
|---|---|---|---|
|默认导入并创建计算任务|导入化合物，校验后选择设计起点|routes.py、workspace.py、DesignWorkspace.jsx|新版使用 validate_only，原入口保持|
|手绘、已有通式与原子编辑|我已有通式，载入文件、文本或绘制|workspace_formula.py、FormulaIntake.jsx、Editor.jsx、BatchDrawing.jsx|复用原匹配及保存前检查，图像识别需另行授权|
|按编号选母核|从代表分子开始，点选、对齐、锁环、设 X/L、试算|workspace_compare.py、workspace_proposals.py、Representatives.jsx|选样用于比较，全部有效输入参加匹配。拓扑锁限于明确指定的 X 位变化|
|自动成稿与多方案|全自动生成，先预览后采用|workspace_design.py、DesignOptions.jsx|支持转入代表分子或画布。高级合并保留在经典工作台|
|暂存、撤销及恢复|我的方案、历史版本、文字历史|workspace.py、Ideas.jsx、workspace_manuscript.py|画布、个人试算、项目稿及段落历史分开。恢复旧结构稿生成新版本|
|分配明细、拆分与示教|取代基核对，按化合物、按变量、只看异常|workspace_review.py、workspace_cut.py、VariableReview.jsx、CutDialog.jsx|按输入行保留异常、方向、来源和不同状态，先预览再确认。高级归属仍可从经典工作台进入|
|结构图与正文反查|点图上变量或段落中的变量，查看完整取值和原始编号|VariableMap.jsx、WritingDesk.jsx|图、段落和变量从同一批次、当前稿投影，未识别的复杂查询图需人工核对|
|取代嵌套、上位概括、组合限制|分层与范围|workspace_manuscript.py 复用 upper_layering、generalization 和 Stage1ClaimPreview|先保留实际取值。建议范围及优选要人工审阅，组合限制需单独预览确认|
|正文与核对表|正文与导出，自选段落、变量及附表|workspace_word.py、workspace_review.py、WritingDesk.jsx|正文和附表分页。优先 ChemDraw 对象，图片版可选。结构无法安全嵌入时按提示切换格式|
|分层定稿、案例来源、现有技术及更多工具|经典工作台|原入口及对应版本权限|已进入后续阶段的稿件使用经典页面，不强行转换为基础通式|

后端文件在 markush，前端文件在 frontend/src 或其 workspace 子目录。其余阶段见 [工作台](workspace-v2-stage1.md)、[已有通式](workspace-v2-stage2.md)、[代表分子](workspace-v2-stage3.md) 和 [自动候选](workspace-v2-stage4.md)。

## 数据和写入边界

- 工作位置、自动暂存和个人方案按项目、输入批次和用户隔离。启用新版路由时创建 workspace_cursors、workspace_canvases、workspace_ideas 和 workspace_manuscripts。未启用新版不初始化这些表。
- 整批通式画布改动稳定约 0.75 秒后提交结构文件和当前选择。服务端解析并核对 X 和待锁定选区，仅写入最近五个编辑会话可读取的结构快照。晚到的同会话序号和旧基础稿会被拒绝。成功后从“我的方案”恢复到画布再试算。未完成的无效图、坐标、撤销栈、尚未显示成功的修改和其他专用编辑器的临时状态不保证恢复。命名方案需要可回查的试算任务。两种恢复均不复用授权、审核或人工确认。
- 当前稿的正文按结构版本和段落依据记录。仅从直接祖先版本链继承。变量或图形变化时标示受影响段落，保留旧文供比较。文字历史的恢复会再存一条记录。结构位置、标签、片段标记、顺序和版本摘要由程序检查。自然语言含义、支持性和适宜保护范围须交撰写人判断。
- 完整通式定义包含所有位点。只要某一变量时用“仅导出”，实际取值、分层定义、拟议上位范围和优选实施方案可分别选择。核对附表带本表自己的取值索引，保留每个输入编号。Word 输出核对段落及图文顺序，嵌入对象沿用原读回核验。未核对稿不能作最终授权或提交结论。

## 复测与回退

前端先构建。测试使用独立临时数据库，在 PowerShell 设置以下进程变量，再运行两份浏览器回归。先清理测试目录、静态服务的外部环境覆盖。正式实例无需改配置。

```powershell
$env:MARKUSH_LOCAL_ONLY='1'
$env:MARKUSH_WORKSPACE_V2='1'
$env:MARKUSH_WORKSPACE_AGENT='0'
$env:MARKUSH_BROWSER_PORT='28747'
Remove-Item Env:MARKUSH_BROWSER_DATA, Env:MARKUSH_BROWSER_STATIC -ErrorAction SilentlyContinue
Push-Location frontend
node node_modules/@playwright/test/cli.js test workspace-provided.spec.js workspace-v2.spec.js --timeout=55000 --reporter=list
Pop-Location
```

在另一个未设置新版开关的进程运行后端回归，用隔离数据和测试内的模型替身。浏览器可执行用例含已有通式补 X 重算、画布恢复、锁定切口、全自动转人工、146 行来源、结构反查、只选一个变量和组合取消。真实模型另用合成数据试用。

当前开发试用可通过 Ctrl+C 停止服务。切回同一开发库的[经典界面](http://127.0.0.1:28746/?classic=1)只改变显示方式。项目稿回退用历史版本，文字回退用文字历史。Git 只回退代码。正式接入前须单独演练账号权限、备份和数据库恢复，使用独立数据先验证，再按批准的范围接入。正式服务及其原有未提交文件不在本次修改范围。

# MarkushLab V2 第一阶段开发与验收

> 本文记录当期实现。当前版本的外部 AI、画布暂存和 Word 默认设置见[五阶段联调说明](workspace-v2-stage5.md)。

2026-12-17 · 本地分支 `dev/markushlab-v2`

第一阶段交付五步工作台和三种设计起点，接入现有计算、存稿和导出服务。只供本机使用合成数据评估。分支起点为 `2fecb5b`，`ecb4ba9` 保存了开发开始时已有的 56 个已跟踪文件的改动，后一个提交集中包含 V2 第一阶段。原目录中的改动和未跟踪文件保留在原处。

## 在这台机器上试用

[打开新版](http://127.0.0.1:28746/) · [打开同一开发实例的经典工作台](http://127.0.0.1:28746/?classic=1)

服务停止后，在本分支根目录用 PowerShell 运行下列命令。窗口保留到结束试用，按 Ctrl+C 关闭服务。再次运行会继续使用该分支自己的数据。

```powershell
& .\scripts\start_workspace_v2.ps1
```

地址只绑定本机回环接口。开发数据保存在本工作树的 `instance\workspace-v2` 中，使用本机预览身份，免登录。新旧界面共享这份开发数据。脚本不读取正式启动配置，不迁移已有数据库。只需停止这个进程就能结束试用。Git 回退处理代码，数据库中的操作需用版本恢复或独立备份处理。

若从头建立开发环境，请按仓库说明使用 Python 3.12 和 Node.js，在独立工作树内创建依赖并构建。当前工作树已准备好。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Push-Location frontend
npm.cmd ci
npm.cmd run build
Pop-Location
```

## 走一遍完整路径

1. 空库首页点 **载入 8 条合成示例**。已有项目时，先点 **新建项目**。示例通过正常 CSV 导入路径读取，导入后只校验输入。
2. 在 **我已有通式** 下点 **载入示例通式进行匹配**，再点 **预览批量拆分结果**。此时尚未创建版本。示例快捷入口只对在当前标签页主动载入的示例批次显示。重新打开标签页后，可通过 **输入通式或恢复暂存** 输入 `[*:1]Oc1ccc(F)cc1`。
3. 核对预览后点 **确认保存拆分结果**。如果页面显示 **保存前检查改动**，先查看差异，再点 **确认保存新版本**。
4. **取代基核对** 中选编号 001，点击右侧 R1 取值查看原图高亮。示例预期整稿还原 8 / 8。还需人工判断切口和变量归属。
5. 进入 **分层与范围** 查看现有范围说明，也可以直接进入 **正文与导出**，下载 **导出待核对稿 Word**。完整分层编辑仍在经典工作台。保存过的分层稿和对照稿会显示回到对应经典界面的入口。

另外两种起点可各用一个新项目试用。

- **从代表分子开始** 支持精确查找原编号。输入 008，点该分子，再点 **从该分子选母核** 打开 Ketcher。未保存时返回不会写入当前稿。
- **全自动生成** 中点击 **计算候选通式**。切换起点不会创建版本。没有当前稿时，需依次点击 **采用整套分组** 和 **创建首稿并核算**。已有稿件时可带入候选图手动调整，不能直接覆盖原稿。

## 技术边界

|模块|现有行为|
|---|---|
|入口和开关|仅在本机计算模式且 `MARKUSH_WORKSPACE_V2=1` 时，`markush/app.py` 初始化个人位置表并启用新版路由。未启用时，经典入口和默认导入流程保持原样。|
|导入|`markush/routes.py` 增加 `?start=validate_only`，保留原始行、重复结构、异常提示。返回空任务编号，不自动生成。新版导入拒绝替换已有批次。|
|个人位置|`markush/workspace.py` 按项目、批次和用户保存步骤、模式和选中行。更新校验当前稿及位置版本，发现过期则要求重读。画布未保存的修改仍按现有暂存流程处理。|
|生成与保存|候选任务与创建首稿分开。采用时从服务端读取本批已完成任务并核对输入及空稿状态。手画或改图复用原有预览、结构锁、确认和核算路径。|
|前端|`frontend/src/workspace/` 管理工作台、个人位置与任务轮询。`BatchDrawing.jsx` 提供直接唤起编辑器的入口。Ketcher 资源较大，首次打开画布时再加载。|
|Agent|原有 Agent、工具和模型策略代码保留，开发实例关闭外部模型。全自动候选使用本机计算。本期没有接入新版局部建议、示教推广和多轮 Agent 流程。|

第一阶段尚未交付多代表分子联动对齐、多套个人草稿、完整变量矩阵、单变量选择导出、正文逐段编辑。结构编辑沿用弹窗。Word 可能使用图片回退，未用桌面 ChemDraw 编辑、保存并重开验证。范围展示沿用原有计算及未穷举提示。

## 回归记录

- 后端专项 67 项通过，覆盖新版入口、旧版开关、手绘、变更保护、结构锁、链式建议和模型策略。测试框架报告一条 TestClient 依赖弃用提示。
- Edge 经典界面 29 项通过，覆盖画布、手绘入口、版本和导出状态。新版 4 项通过，其中 3 项用真实本机服务，另 1 项模拟后续阶段稿件，检查界面分流。Word 下载校验了文件名和 ZIP 签名。
- 146 条不同的合成结构使用给定单切口通式，全部分配并还原。一次独立计时为导入 0.27 秒、匹配 1.89 秒、预览保存和回读 3.67 秒，共 5.83 秒。该用例已计入后端专项，未调用自动生成或外部模型。计时只适用于这组简单结构。
- 本地前端构建通过，Vite 报告大型资源包。Edge 首屏未请求编辑器包。测试没有使用公司项目数据。

复测命令从独立工作树根目录运行。浏览器测试使用临时库与本机 Edge，端口需空闲。

```powershell
$env:MARKUSH_LOCAL_ONLY='1'
.\.venv\Scripts\python.exe -B -m pytest -q tests/test_workspace_v2.py tests/test_drawing_workflow.py tests/test_stage1_change_guard.py tests/test_structure_locks.py tests/test_chain_advisor.py tests/test_model_policy.py
Push-Location frontend
Remove-Item Env:MARKUSH_BROWSER_DATA, Env:MARKUSH_BROWSER_STATIC -ErrorAction SilentlyContinue
$env:MARKUSH_WORKSPACE_V2='1'
$env:MARKUSH_BROWSER_PORT='28747'
node node_modules/@playwright/test/cli.js test workspace-v2.spec.js --reporter=list
$env:MARKUSH_WORKSPACE_V2='0'
$env:MARKUSH_BROWSER_PORT='28748'
node node_modules/@playwright/test/cli.js test stage1-canvas-selection.spec.js stage1-drawing-entry.spec.js stage1-version-ux.spec.js --reporter=list
Pop-Location
```

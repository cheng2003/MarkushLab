# MarkushLab 项目交接给 Antigravity

**快照日期 2026-11-28 · Windows · 项目根目录 `D:\MarkushLab`**

MarkushLab 是供小分子研发和知识产权（IP）同事使用的部门内网专利撰写工作台，预期服务本部门几十人。它把一批分子整理成可核对的 Markush 基础草稿，参照在先专利生成上位取代基实施方案，再按本案指定的现有技术做具体结构对照和修订。IP 负责确认撰写范围、证据支持和对照结论。

当前工作区已实现三步的开发功能。第二步的最新版可一键生成按 R 位的上位定义并导出 Word，2026-11-27 的办公机更新包已在隔离环境跑过升级。跨不同真实项目的业务验收和当前更新包的办公机实装仍待完成。

## 1. 接手时先确认的版本

- 业务代码、前端、测试和发布脚本都在 `D:\MarkushLab`。`D:\面试\先声药业` 可能只是对话工作目录。
- 核对时 Git 分支为 `main`，HEAD 为 `2bb37c7`。**最新实现位于现有工作树**，包含已有的修改和未跟踪文件。读取当前目录后用 `git status --short` 确认差异。另开 checkout 时需显式带上要测试的工作树改动。
- 重要未跟踪源文件包括 `markush/upper_layering.py`、`markush/pdf_quality.py`、`markush/linked_r_batch.py`、`frontend/src/LinkedRChoices.jsx` 和 `tests/test_upper_layering.py`。这些文件影响现行功能和回归。
- 文档、代码和历史验收含不同阶段的实现。操作和配置看 [README.md](../README.md) 与 [UPDATE.md](../UPDATE.md)。现行数据流和校验以代码为准。旧阶段文档适合追踪设计和当时的测试。

## 2. 业务目标和已确认的工作方式

| 阶段 | 输入 | 系统产物 | IP 工作 |
| --- | --- | --- | --- |
| 第一步 基础马库什 | 带编号的分子 CSV 或 XLSX | 分组通式、整批唯一通式候选、各 R 位原图、结构核算和基础 Word | 核对通式与取代位置，必要时编辑，确认基础稿 |
| 第二步 上位分层 | 当前已确认且精确核算的基础稿、参考专利 PDF，可附本案支持 PDF | 按 R 位写的上位定义、对应具体结构、可回查的案例页和 Word | 检查引用和范围，按需在 Word 继续编辑 |
| 第三步 现有技术对照 | 已确认的组合分层版本、本次明确指定的现有技术 PDF 及原件页上的具体结构 | 命中、范围差异、拟排除和收窄结果、修订版 Word | 确认原件披露，决定修订和评价新颖性 |

- **第一步成文格式**。每个 R 位另起一段，用「在一些实施方案中，R1 选自……」且紧接完整取代基图。下一个 R 位另段。正文按位点写，跨位搭配依据保存在后台的原始组合和核对记录。取代基图接头沿用波浪连接端，避免重复标注该片段所属的 R 位。
- **第二步所说的上位关系**。同一 R 位从可核对的共同骨架层写到已观察到的具体基团。比如中层是一张含 `R4a` 的共同结构图，下文定义 `R4a` 取值并列出属于该组的完整 R4 片段。未被这组覆盖的原片段另段保留。同事提供的《示例3-R2具体基团》和《取代基定义（专利格式）—待审核草案》用于对照成文格式。
- **第二步主流程**。上传参考专利后自动找页，可以直接生成和导出 Word。系统根据本案片段和案例写法出稿，人工指导是旧路径的可选能力。参考专利提供分层写法，本案材料提供扩大范围所需的项目依据。
- **真实验收口径**。业务演示用完整的已确认批次、实际参考专利和可核对的本案支持，通过真实工作台操作。同事实际节省的时间要以她读稿、补图和修改的工作量衡量。合成数据、模拟模型、人工留样对应技术验证。
- **通用性要求**。根据结构、语言、页面版式和识别质量判断。新案例用通用规则处理。结果受当前模型、结构形态和材料质量影响，具体瓶颈应能在另一批分子或另一版式上复现。

## 3. 第一步的实现

### 导入、通式和覆盖

- 导入接受 UTF-8 CSV 和 XLSX。表头有编号（`编号`、`分子编号`、`ID`、`No.` 或 `No`）和 `SMILES`。XLSX 识别首个非空行与表头相符的唯一可见工作表，支持保留文本编号与补零的整数显示。多个表同时符合时需选一份表另存。
- 每条记录保留源编号和结构。结构重复可对应多个源编号。重复编号、缺失字段、非法 SMILES 和多组分进入待确认。输入中未指定的潜在立体中心按原表示保留并提示，已指定构型分别核对。
- 分组骨架先生成。整批唯一通式与分组通式各自核算，可切换查看。唯一通式通过整批回拼、位置对齐和成文核对时优先展示。等价通式去重，需要设为基础稿时再保存和确认。自动处理尽可能保留结构相近物的共同环系、连接端和 X 位。
- **逐编号回拼**检查每个原分子能否由其分配复原。**覆盖差集**检查枚举结构集相对输入的漏项和多项。**对齐与成文**检查同一 R/X 位的化学语义和草稿图片一致性。三种检查各有用途，回拼通过后仍可能有连接位待复核。
- 新导入页面以新项目开新批次。同一项目内使用版本记录、候选切换、规则编辑和重新核算。编辑后由项目审核人确认当前版本。

### 编辑和导出

- Ketcher 支持通式、固定结构与片段的网页编辑，也可用 SMILES 指定骨架并按编号重提一部分分子。桥接片段保留两个 R 连接端。相连 R 位的批量拆分先根据选定的保留片段匹配，再逐编号回拼，失败记录供逐条检查。
- 网页和 Word 使用同一套成文逻辑。Word 末尾有结构与编号核对记录。普通 Word 正文可编辑，结构图以内嵌图片呈现。
- 基础草稿有单独的 ChemDraw 可编辑 Word 入口。服务机需要 Windows Word 与 ChemDraw COM/OLE 注册。CDXML 文件与网页结构编辑也可单独使用。读者在兼容桌面 Word 中双击嵌入结构的实机闭环仍待验收。
- WorkBuddy 第一阶段辅助从已批准使用的当前批次提议候选母核和位点。本地 RDKit 负责切片、枚举和核验，候选校验通过后可供用户预览或采用。

## 4. 第二步的现行实现

### 一键上位稿

1. 启动工作台前设置 `MARKUSH_ENABLE_LAYERING=1`。从当前已确认的第一步稿点击「进入分层拓展」，上传参考专利 PDF，等待解析完成，然后点「生成分层稿」。请求要求当前基础版本仍是项目 head，覆盖核算为精确，且已存在可用参考案例页。
2. 本地 RDKit 按原母核连接端分解已观察的片段，构造共用结构与内部子变量。对拆出的结构重新拼合，校验连接方向、片段和原始立体信息。单组目前至多两个子变量。双变量逐组列出实际出现的配对，同一 R 位可以有多个覆盖不同片段的并列定义。
3. 自动检索综合子变量句式、基团类别、实施方案和上下页结构图。混合正文与图式时可保留相邻页及单独图页。选中的页带文档与原件页码。WorkBuddy SDK 的图文模型可接收所选原件页图。
4. 支持的模型返回候选 ID、证据页和理由。服务器检查候选与证据的归属，去除重复覆盖，给同一 R 位的子变量连续编号。没有可引用模型归纳时，使用能回拼的本案结构候选并在结果标明依据。上位文字如需引入更宽类别，需选择本案支持页，范围由 IP 回查。
5. 保存一条 `upper_layering` 审核意见，绑定生成时的已确认基础版本。预览和 Word 复用该版本，先检查正文结构图，再导出。旧草稿从历史意见取回。未被选中的具体片段保留，已有旧式单子变量记录仍能读取。

### 组合分层和两条路径的衔接

- 「版本记录 → 审核意见」保留按组合试算的流程，支持证据包、WorkBuddy 自动或客户端回填结构化方案、按位点 `restrict` 从直接母项约束中筛选及手工指定 `combinations`。
- 扩大独立项的有限结构范围需要项目支持依据。试算给出新增、保留、移除、母从关系和相等、空范围或越界提示。采纳并确认后形成正式 Stage 2 规则版本，作为第三步入口。
- 新的上位稿是绑定基础版本的撰写意见和 Word。第三步读取已确认的组合分层版本。Word 内的人工修改由 IP 继续管理，目前没有把修改后的 Word 自动同步成规则版本的入口。
- 多于两个内部子变量、桥连位点上位归纳和更复杂的层级写法仍有边界。遇到无法回拼或归纳的片段，保留基础稿的具体结构。

### PDF、OCR 和原件

- `pypdf` 提取每页文字。先判断正文质量，剔除只有页码、页眉和损坏字符的内容，识别隐藏文字层。按原件页拆分权利要求、实施例等证据条目。
- 文字缺失或隐藏层质量不足时，先尝试运行服务的 Windows 账户已有的 OCR 语言包。语言缺失、失败或正文不足时，用本机 Tesseract 复读。更新包带 `eng`、`chi_sim` 和运行依赖。源码环境从 `dist/ocr-runtime/tesseract.exe`、系统路径或 `MARKUSH_TESSERACT` 查找。
- 复读按每页像素留白和识别行位置判断串栏。可分别识别左右栏，并保留可信文本块。低质量、图页和结构图保留原件回查入口。OCR 获取可搜索文字，结构图中的具体结构由工具已有的原件预览或 IP 核对。
- `PDF_TEXT_VERSION=4`。启动时给旧参考案例重建索引。旧证据标为被替代，历史草稿仍可定位原引用。新检索走当前索引。状态为「正在更新索引」时先等解析完成。
- 上传类型由用途决定。`case` 是参考写法，项目审核人可发布为部门共享案例。`support` 是本案依据，留在项目权限内。`prior` 是第三步明确指定的对照资料。

## 5. 第三步的实现

- 从已确认的组合分层版本进入。上传本次对照 PDF，登记公开号、公开日和原件页，在已确认披露的页面录入或绘制具体结构，然后勾选这次参与比对的材料。
- 对照按条款与已勾选原件分别计算。完全一致的具体结构给出明确命中和原件页，构型未指定、只有文字或通式等情况保持待核查。
- IP 选择排除明确命中，按需收窄从属项，再试算。保存版本时留存原件定位、改前后差异和修订理由。确认或导出 Word 前可复核版本和证据。
- 当前通过本地合成端到端验收。对真实专利的披露、范围和新颖性由 IP 判断。详见 [stage-03.md](stage-03.md)。

## 6. 技术栈和运行结构

| 层 | 当前实现 |
| --- | --- |
| 前端 | React 18、Vite 6、Ketcher 3，FastAPI 提供生产构建的静态文件 |
| 应用 | Python 3.12、FastAPI、Uvicorn、Pydantic，Python 路由和本机后台 Worker |
| 化学计算 | RDKit，异构 SMILES、骨架、连接点、逐分子回拼、结构范围枚举和差集 |
| 文档 | pypdf、Windows PDF 渲染与 OCR、Tesseract 5.5.3、python-docx，可选 Word/ChemDraw COM |
| 存储 | SQLite 与 FTS5，原始 PDF 单独存放。数据目录由 `-DataDirectory` 或 `MARKUSH_DATA` 决定，默认 `instance` |
| 审核和审计 | 项目编辑、审核和管理员角色。版本通过 `parent_id` 追溯，项目当前版本为 `head_id`，操作落审计记录 |
| 测试 | pytest、FastAPI TestClient、Playwright 和本机 Edge，常规测试用临时数据目录 |

`projects → batches → revisions` 是结构稿主线。`documents → evidence` 保存页级材料，绑定项目权限。`packets → opinions` 支撑证据包、模型意见和上位稿。`jobs` 保存后台导入、生成、覆盖、PDF 解析和 OCR 的状态与结果。应用以 `revision_id` 绑定稿件、核算与导出，处理结果写入前检查版本状态。

### 模型如何接入

- 第二步优先使用已配置的 WorkBuddy Managed Agent，其次 WorkBuddy/CodeBuddy SDK，随后进入获准的 DeepSeek 直连路径。SDK 可以选择模型。默认文本模型 ID 为 `deepseek-v4.1-flash`，有图页时默认图文模型 ID 为 `minimax-m3-pay`。具体可用模型以服务账户与企业配置为准。
- Managed Agent 配置存于数据目录的 `workbuddy-managed-agent.json`。启动脚本从当前 Windows 服务账户的加密文件或环境变量读取模型凭据。凭据、会话令牌和本案原始数据由其各自配置与数据目录保存。
- DeepSeek 直连的授权检查涉及批次和已批准 PDF 指纹。图文调用、文本回退或纯本案结构归纳在版本意见中留来源。本地 Ollama 或 llama.cpp 属独立合成实验入口。
- 浏览器看到模型不可用时，先检查服务账户的供应商路径、Node SDK 依赖和配置状态。验收模型连通性以实际返回为准。 [README.md](../README.md)

## 7. 接手时常用的代码入口

| 要查的问题 | 当前入口 |
| --- | --- |
| 启动、组装路由、账号、静态前端 | [markush/__main__.py](../markush/__main__.py)、[markush/app.py](../markush/app.py)、[markush/routes.py](../markush/routes.py)、[frontend/src/main.jsx](../frontend/src/main.jsx) |
| CSV/XLSX 导入、骨架、相连 R 位、唯一通式 | [spreadsheet.py](../markush/spreadsheet.py)、[chemistry.py](../markush/chemistry.py)、[linked_r_batch.py](../markush/linked_r_batch.py)、[total_formula.py](../markush/total_formula.py)、[stage1_assist.py](../markush/stage1_assist.py) |
| 后台任务、覆盖和项目存储 | [work.py](../markush/work.py)、[progress.py](../markush/progress.py)、[storage.py](../markush/storage.py)、[contracts.py](../markush/contracts.py) |
| 第一步界面和绘图 | [structures.jsx](../frontend/src/structures.jsx)、[Stage1ClaimPreview.jsx](../frontend/src/Stage1ClaimPreview.jsx)、[Editor.jsx](../frontend/src/Editor.jsx)、[LinkedRChoices.jsx](../frontend/src/LinkedRChoices.jsx) |
| 第二步一键上位稿 | [review.py](../markush/review.py) 中的 `upper_layering`、[upper_layering.py](../markush/upper_layering.py)、[layering.py](../markush/layering.py) 中的 `read_upper`、[layering.jsx](../frontend/src/layering.jsx) |
| 组合分层、证据包和模型 | [review.py](../markush/review.py)、[layering.py](../markush/layering.py)、[case_retrieval.py](../markush/case_retrieval.py)、[managed_agents.py](../markush/managed_agents.py)、[workbuddy_sdk.py](../markush/workbuddy_sdk.py)、[deepseek_layering.py](../markush/deepseek_layering.py) |
| PDF、OCR、页索引和原件权限 | [materials.py](../markush/materials.py)、[work.py](../markush/work.py)、[pdf_quality.py](../markush/pdf_quality.py)、[ocr.py](../markush/ocr.py)、[pdf_ocr.ps1](../scripts/pdf_ocr.ps1) |
| Word 和结构图片核对 | [export.py](../markush/export.py)、[stage1_text.py](../markush/stage1_text.py)、[chemdraw.py](../markush/chemdraw.py)、[embed_chemdraw.ps1](../scripts/embed_chemdraw.ps1) |
| 现有技术对照和修订 | [prior_art.py](../markush/prior_art.py)、[work.py](../markush/work.py)、[priorArt.jsx](../frontend/src/priorArt.jsx) |
| 备份和打包 | [backup.py](../markush/backup.py)、[package_update.py](../scripts/package_update.py)、[package_offline.py](../scripts/package_offline.py)、[update-existing.ps1](../scripts/update-existing.ps1) |

核心 API 相对 `/api/projects/{project}`。

| 操作 | 接口 |
| --- | --- |
| 分子导入，查询后台任务 | `POST /imports`，`GET /jobs/{job}` |
| 保存、确认和导出基础或组合版本 | `POST /revisions`，`POST /revisions/{revision}/review`，`GET /revisions/{revision}/word` |
| 上传材料，查看证据和原件 | `POST /documents`，`GET /documents/{document}/evidence`，`GET /documents/{document}/original` |
| 新链路生成、预览和导出上位稿 | `POST /layering/upper`，`GET /layering/upper/{opinion}`，`GET /layering/upper/{opinion}/word` |
| 组合分层试算与采纳 | `GET /layering/{opinion}/preview`，`POST /layering/{opinion}/apply` |
| 现有技术预览和保存修订 | `POST /prior-art/preview`，`POST /prior-art/revisions` |

## 8. 本机启动、测试和发布

以下命令在 `D:\MarkushLab` 执行。已有 `.venv` 和前端构建时可直接启动。临时预览使用独立数据目录，本机预览只监听环回地址。

```powershell
Set-Location D:\MarkushLab
$env:MARKUSH_ENABLE_LAYERING = '1'
.\scripts\start.ps1 -LocalPreview -DataDirectory "$env:TEMP\MarkushLab-Antigravity" -Port 8766
```

访问 `http://127.0.0.1:8766`。预览和导入使用隔离数据。开发机已有真实项目的数据路径以各自服务的启动参数为准。新环境的依赖和构建步骤如下。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Push-Location frontend
npm.cmd ci
npm.cmd run build
Pop-Location
.\.venv\Scripts\python.exe -m pytest -q
Push-Location frontend
npx.cmd --no-install playwright test tests/stage-02.spec.js
Pop-Location
```

- 回归入口见 [tests/test_upper_layering.py](../tests/test_upper_layering.py)、[tests/test_stage_02.py](../tests/test_stage_02.py)、[tests/test_stage_03.py](../tests/test_stage_03.py)、[tests/test_ocr.py](../tests/test_ocr.py) 和 [frontend/tests](../frontend/tests)。第一步合成输入在 [tests/fixtures/stage1](../tests/fixtures/stage1)。
- SDK 依赖单独通过 `npm ci --prefix integrations/codebuddy-stage1 --ignore-scripts` 安装。开发机可在本机运行。目标共享办公机原拟为 ThinkPad T490，安装前以现有服务账号、数据目录、端口和内网配置为准。
- 共享试用支持密码或公司邮箱模式。公司邮箱模式按域名接受输入，邮箱所有权未校验。正式身份验证、内网 TLS、第二台机器访问和 Office 环境需要在目标机确认。
- 更新包为 `D:\MarkushLab\dist\MarkushLab-update-20261127.zip`，约 53.4 MB。同目录 `.sha256` 可校验。包里含预构建前端、程序、Excel 离线 wheels、中英文 OCR 和 SDK 依赖清单。
- 现有安装的升级步骤见 [UPDATE.md](../UPDATE.md)。更新脚本先检查 OCR 运行时并备份原数据库、PDF 与会被覆盖的程序，再复制新版。恢复到全新目录时会校验数据库与原件、刷新会话并重新排队未完成任务。 [离线安装与恢复](offline-deployment.md)

## 9. 已有验证证据和待验收边界

| 验证 | 已观察结果 | 适用范围 |
| --- | --- | --- |
| 第一步历史第二批困难合成基准 | 100 批共 5,450 个分子走完网页流程，分组稿逐编号回拼。80 个有预设单式参考的批次精确回拼，59 个通过位置与成文检查可优先展示 | 合成测试。模型只在少量案例抽查 |
| 第一步 66 条真实批次历史回归 | 已恢复的候选同账号、同输入重复运行维持 66/66 回拼。历史记录有 7 个 X 位和 12 个 R 位 | 同账号与完全相同输入。重新编号、排序、其他账号和冷启动尚待验证 |
| 第二步 43 条完整真实批次 | 之前从实际工作台完成相关链路，图文模型读案例页并引用 CN122705584A 原件第 30 页。在已保存 R4 结果中 18 个片段属对应上位定义，另 14 个另段列。修复后回读并重新导出了 Word | 一个真实批次。该次数量是 R4 片段数。最新复杂分层的跨项目业务验收仍待进行 |
| 第二步新版并列和双子变量 | 合成端到端回归中，同一 R 位含两组定义，其中一组两个子变量，5 种已观察的组合回拼并导出，组外片段保留 | 合成技术验证，模型返回受控 |
| OCR 全文和分栏 | US20130310387A1 与 US9315500B2 分别得到 27/27 和 22/22 页可检索文字。后者双栏样页恢复了独立的权利要求 7、8、9。CN121991061A 的 14 页图式可回查原页 | 历史实际 PDF 技术验证，个别化学名与符号仍以原件为准 |
| 新版参考定位 | 两份公开专利的选中参考页实际渲染为原件图。相邻图页和单独图页排序由技术回归覆盖 | 已验证原页定位与取图。跨系列的检索准确率暂无业务测量 |
| 2026-11-27 更新和回归 | 后端 151 项通过，第二步 Edge 专项 1 项通过。更新包校验后从旧版在隔离目录实际升级，原测试账号、项目和 PDF 保留，中英文测试图识别通过 | 本机技术回归和隔离升级。新版未在办公机实装 |
| 浏览器历史全量 | 这轮改动前的全量为 18/19，第一步旧用例在已有批次项目等待再次导入按钮而超时 | 11-27 后续只重跑了第二步浏览器专项 |

近期的核心缺口仍是业务验证。当前没有可开展的真实业务验收条件。后续获得条件时，使用不同分子系列的完整批次和有页码依据的本案材料，记录分层可用性、引用页相关性、Word 图文错误数和人工修改耗时。

## 10. 资料索引

- 三阶段项目规格与历史回归入口。 [SPEC.md](../SPEC.md)
- 第一步详细规格、反馈、化学对齐与历次验收。 [stage-01.md](stage-01.md) · [stage-01-feedback-20261118.md](stage-01-feedback-20261118.md)
- 早期组合分层与真实专利写法参考。部分旧界面、模型路由和功能限制已被 11-27 的实现更新。 [stage-02.md](stage-02.md) · [stage-02-target-draft.md](stage-02-target-draft.md)
- 第三步端到端过程和验收。 [stage-03.md](stage-03.md)
- 交接后修改应围绕具体任务核对入口、保存、重试和导出。优先跑对应的回归与实际界面路径，记录运行环境、输入来源和验证结果。

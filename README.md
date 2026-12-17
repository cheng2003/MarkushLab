# MarkushLab 小分子专利工作台

当前开发分支统一使用五步工作台。登录后依次可进入导入化合物、通式设计、取代基核对、分层与范围、正文与导出。只提取取代基时可在核对页直接导出。

本分支试用请先看[账号工作台启动、功能去向与回归](docs/workspace-integration.md)。开发端口为 28747，使用独立账号库。下方保留原有服务运维与业务阶段说明，旧页面路径以整合说明为准。

- 独立开发分支 `dev/markushlab-v2`
- 目标为一台部门共享 Windows 办公机，拟在 ThinkPad T490 上验收
- 当前开发机验证使用合成案例。办公机性能、企业 WorkBuddy 租户和真实案例另行验收
- [项目规格与阶段验收](SPEC.md)

## 原有服务与环境配置

单人在本机验收时，从 PowerShell 运行预览模式，然后打开 http://127.0.0.1:8765 直接进入工作台。预览仅监听本机环回地址，操作记为本机预览。

    cd D:\MarkushLab
    .\scripts\start.ps1 -LocalPreview

使用已存在的数据目录时，同时传入 `-DataDirectory`。部门多人使用时，从 PowerShell 创建第一个管理员，再按下文的内网配置启动。密码通过终端提示输入。

    cd D:\MarkushLab
    .\.venv\Scripts\python.exe -m markush add-user lab-admin --admin
    .\scripts\start.ps1

### 内网试用（无证书）

部门内网临时试用时，可以直接在指定网卡地址上以 HTTP 启动，流量不加密：

    .\scripts\start.ps1 -ListenAddress 192.168.1.50 -Port 8765 -AllowHttp -DataDirectory C:\MarkushLabData

同事用 http://192.168.1.50:8765 访问，并需要先用 add-user 建好的账号登录。该模式只接受私有地址或本机环回地址，启动时终端会提示流量未加密。正式使用前请改用公司证书或本机 TLS 反向代理。

### 邮箱登录（内网试用）

不想给每位同事发密码时，可以用公司邮箱登录：第一次输入即建账号，不需要注册；管理员由启动参数指定。运行示例前，将邮箱换成实际的管理员公司邮箱。

    .\scripts\start.ps1 -ListenAddress 192.168.1.50 -Port 8765 -AllowHttp `
      -MailboxLogin -MailboxDomain simcere.com -AdminEmail your.name@simcere.com

登录页只要求输入公司邮箱，会话保持 12 小时。只接受 `-MailboxDomain` 列出的域名。该模式把头像邮箱作为身份记录，**邮箱本身不做校验**，适合部门内网试用；需要严格身份确认时请改用密码或企业 SSO，已有账号和历史记录可以沿用。

进入工作台后，新建项目并导入 CSV。工作台自动生成基础草稿并核算。核算完成后可查看、导出 Word 和记录人工复核。共享模式下，其他账号用同一个 add-user 命令创建，省略 --admin。项目审核人可在「项目成员」里分配编辑和审核角色。

管理员和项目审核人可在页面右上角删除当前项目。确认后项目从工作台移除，同时撤回项目共享的案例并取消后台任务。项目记录和原件仍存于本机数据目录，并纳入备份。

在新机器上重建环境时，使用企业批准的 Python 3.12 运行时和 Node.js，或将预构建前端和已审核 Python wheels 复制到目标机器。

    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    Push-Location frontend
    npm.cmd ci
    npm.cmd run build
    Pop-Location

SQLite 使用含 WAL 修复的运行时。开发机验证的 SQLite 版本为 3.53.1。较旧版本本机调试会使用回滚日志，内网 TLS 服务启动时检查 WAL。前端 Ketcher 随应用构建，在打开结构编辑器时加载。

## 按阶段操作

### Stage 0 · Windows 环境和模型

应用默认监听环回地址。共享发布时，IT 可配合本机 TLS 代理和公司证书，或指定办公机网卡及 TLS 证书直接监听。以下为参数示例，实际网卡地址、证书和目录使用 IT 提供的值。

    .\scripts\start.ps1 -ListenAddress 192.0.2.10 -Port 8765 -Certificate C:\IT\cert.pem -PrivateKey C:\IT\key.pem -DataDirectory C:\MarkushLabData

通过本机 TLS 反向代理时，后端使用环回监听和 -LocalTlsProxy。生产数据目录由服务账号管理，部署方负责设定 Windows 防火墙、TLS、启动和重启策略。由另一台办公机实际访问、登录和下载草稿后，记录网络验证结果。

本地模型试验获准后，由 IT 提供本机 Ollama 和批准的模型文件。合成基准固定使用 127.0.0.1:11434、短上下文和单请求。启用 Ollama 本地模式，保持模型端口绑定到环回地址。

    $env:MARKUSH_ENABLE_LOCAL_MODEL_LAB = '1'
    .\.venv\Scripts\python.exe -m scripts.model_lab --model qwen3:1.7b --repeats 3 --output local-1.7b.json

先测 1.7B，再按实机内存余量测试 qwen3:4b-instruct。报告包含端到端耗时、模型进程生命周期峰值工作集、输出格式和预期定位通过率。建议内容由 IP 核对。工作台另测模型运行期间的响应。已安装模型由本地 Ollama 加载，基准脚本使用固定的合成题目。

开发机还验证了便携 CPU 版 llama.cpp b12282 与 Qwen3-1.7B Q4_K_M 的合成结构实验。运行时和权重位于 instance\model-lab。下面命令启动仅本机可访问的离线推理服务，完成候选选择与骨架生成试验后释放服务。目标办公机使用前需由 IT 确认本地推理及模型文件分发。

    .\scripts\run_stage1_model_lab.ps1

结果和环境记录写入 instance\model-lab。

### Stage 1 · 基础草稿与结构对照

「导入分子」支持 Excel（.xlsx）和 UTF-8 CSV。表头需包含编号（编号、分子编号、ID、No. 或 No）与 SMILES。Excel 会选取首个非空行匹配表头的唯一可见工作表，且保留文本编号及补零格式显示的整数编号。多个工作表都符合时，请另存要导入的工作表。编号和 SMILES 单元格请填实际值。

重复结构可保留多个源编号。缺失编号、空结构、非法结构、重复编号和多组分记录进入待确认。未指定的潜在立体中心保留原样并提示。上传修订后的分子文件时可新建项目，旧草稿可在原项目的版本记录查看。

若一组分子共享芳香环系，程序会结合环周围的连接关系，尝试识别可取 CH 或 N 的一个或两个位置（X1、X2）。只有所在系列逐编号回拼一致且已列组合漏 0、多 0 时，才采用候选。网页和 Word 按同一组展示 X 位和 R 位。自动基础稿以源 CSV 中出现的整组组合为范围，默认直接按有限枚举核算。

导入后默认按 CSV 的原始结构表示直接核算。未指定的立体信息保留原样并显示提醒，不需要额外选择核算模式或确认后重新生成；已有明确构型仍分别核对。非法结构、重复编号、多组分等问题继续进入待确认。Word 草稿记录核算口径与未指定提示。

生成时页面显示当前处理阶段、阶段进度和已用时间；随后自动显示覆盖核算进度。预计耗时参考本机已完成的相近任务，首次缺少记录时明确提示暂无法可靠估时。超过参考时间时继续显示当前阶段，完成后自动打开草稿。阶段进度表示已完成的阶段数，各阶段耗时不同。

1. 导入分子后，工作台直接展示草稿、通式和覆盖核对。选择式号、固定结构或分子编号查看对应结构图和逐编号分配。
2. 调整某张通式时，直接点击草稿中的结构图，使用编辑器顶部的 SMILES 输入或画布。需要比较候选、调整组合或按编号重提通式时，使用「更多操作 → 编辑完整规则」。片段用 | 分隔。桥接片段包含两个 R 标签，作为一个片段输入。
3. 选「保留逐编号出现的组合」或编辑允许组合。覆盖核算基于结构差集；回拼单独按原编号核对。
4. 在合成样例中，用指定骨架 [*:1]c1nccc([*:2])c1。原始三组应漏 0、多 0。增加 Cl[*:1] | CC[*:2] 后应多 1。再移除 F[*:1] | CC[*:2] 时总数仍为 3，应漏编号 2 且多 1。
5. 查看回拼一致数、待确认、差集及版本改动。基础马库什权利要求草稿直接显示与 Word 一致的正文限定、通式和片段图。点正文中的片段编号，或在通式、固定结构和片段图下点「编辑结构」，即可打开网页绘图。点「保存并重新核算」生成新版本。完整精确覆盖后可由项目审核人确认本版本。Word 文末可按限定组查到 CSV 编号和片段 SMILES。
6. CSV 导入自动生成分组稿，精确覆盖核算完成后会试算「唯一通式」。整批回拼、位置对齐和成文核对通过时，默认显示唯一通式。两个入口得出相同的单一通式时只显示一份草稿。存在不同表达时可切换方案，Word 跟随当前查看。需要采用时点击「将唯一通式设为基础稿」，以便保存和确认版本。

本地唯一通式试算结束后，可按需点击「用 WorkBuddy 查找唯一通式」。此操作使用现有 WorkBuddy 访问密钥和官方 CodeBuddy SDK，向 DeepSeek V4.1 Flash 提交本批规范 SMILES 和临时编号。模型提供骨架及连接位，工作台在本机提取整组取值并核算。核对通过且与已有方案不等价的结果可供预览、导出和单独采纳。

在启用此功能的服务机上安装 Node.js 及 SDK 依赖，使用现有 `scripts/start.ps1` 启动。该脚本读取本 Windows 账户已保存的 WorkBuddy 密钥。

    npm ci --prefix integrations/codebuddy-stage1 --ignore-scripts

结构编辑使用项目自带的 Ketcher，在网页内完成，无需安装或购买 ChemDraw。点击「导出 Word」下载当前版本草稿。

基础草稿核算完成后，点「导出方案 Word」下载当前方案的 `.docx`。通式、固定结构和片段默认嵌入为可编辑的 ChemDraw 对象，在装有并注册 ChemDraw 的 Windows 桌面版 Word 中双击结构即可编辑。嵌入失败时会以图片形式导出同一方案。结构核对记录可在工作台展开查看，有待核对项时 Word 首页会提示。

编辑时可修改原子、键和结构，并可新增 R 位或绘制相连的 R 位。请保留原 R 位编号和原连接键型，以及通式已有的 X 位编号。每个 R 编号在当前图中对应一个位置。通过 SMILES 载入时，R3 可写作 `[*:3]`、`[R3]`，也可用 CXSMILES 的 R 位标签。

通式保存后，从提示卡点「查看分组」可核对相连变量。串联通式按连接顺序逐条回拼，唯一有效的切法自动填入。已有 WorkBuddy 授权和配置的工作台可在数据目录放置空文件 `auto-linked-chain-ai`。启用后，保存新增串联变量的通式会把有多种切法的候选片段交给 WorkBuddy，逐条回拼通过的建议生成新草稿版本，剩余项仍可分组处理。正在处理期间如果原草稿已有更新或已确认，自动结果不会覆盖它。

逐条核对时按界面列出的连接端点填写片段 SMILES，同一接点用 `[*:编号]`。点骨架端可高亮对应原子。网页和 Word 会按整组列出各 R 位的片段和连接位置。手工允许组合仍需逐组核对。

同一系列有两套不同的 R 位方案且均通过完整覆盖核算时，可在「候选骨架 → 比较通式」中切换，再确认基础稿。审核证据包沿用页面上的候选编号。待确认详情会展示程序记录的对齐位置、尝试的骨架和片段，或回拼所得结构。

测试 CSV 与项目 CSV 使用同一个「导入分子」入口，上传后由本机 RDKit 提取和核算。合成用例位于 [`tests/fixtures/stage1`](tests/fixtures/stage1)。

在基础稿的规则编辑器展开「按编号重提通式」，勾选分子并输入或绘制共同骨架。预览会逐编号显示拆分、回拼和覆盖结果。采用后，所选分子进入新通式，余下分子保留各自的分配。点击「保存新版本并重算」核算整批覆盖。原通式的自定义组合保留，涉及手工限定条款范围时通过高级规则编辑同步修改引用。

开发机已按约定加密保存个人 DeepSeek Key 时，可运行候选比较实验。RDKit 先从固定合成题生成候选，并逐条核算。只有至少两套方案通过，才把候选及撰写目标交给 DeepSeek Flash 比较。模型返回已有编号和理由，报告写入 `instance\model-lab`。这个入口与项目导入隔离。

    .\scripts\run_stage1_deepseek_lab.ps1

个人 DeepSeek 三路线对照使用本机加密凭据和代码里的固定合成题，比较 RDKit、模型直接生成及模型提候选后由 RDKit 核算。结果包含逐编号回拼、分组和通式表达的评分。

    .\scripts\run_stage1_deepseek_lab.ps1 -Compare -Model deepseek-flash

用思考模式复试 X1 和桥接两道直接生成题：

    .\scripts\run_stage1_deepseek_lab.ps1 -ThinkingProbe -Model deepseek-flash

高级规则编辑可复制 groups JSON。A/B 实验用同一 CSV 和人工对照组，A/B 文件包含 groups 和 review_seconds。用工具计算等价编号下的骨架及位点一致数、需修改数和 RDKit 差集。

    .\.venv\Scripts\python.exe -m scripts.compare_scaffolds input.csv gold.json pure-rdkit.json ai-assisted.json

### Stage 2 · 分层建议

工作台默认开放基础通式。开发环境可在启动前设置 `MARKUSH_ENABLE_LAYERING=1`，开启分层撰写入口。

从已确认基础稿点击「进入分层拓展」，上传参考案例 PDF，点「生成分层稿」。系统按取代基类别、子变量写法和相邻结构图定位参考页。RDKit 按原连接端寻找共同片段骨架并逐图回拼。同一 R 位可以有多组并列定义，单组最多有两个子变量，双子变量按本案已观察到的组合列出。模型引用案例页提供写法。加入更宽类别前需关联本案依据，类别范围供 IP 核对。

网页显示上位定义、对应的本案原图和案例页。点击「导出 Word」可以继续在 Word 里编辑正文。草稿和引用以生成时的基础稿版本为准，可在审核意见中查回导出。正式条款的试算、采纳和确认仍通过组合分层流程，入口在「版本记录 → 审核意见」。

WorkBuddy SDK 可以自动选择图文模型读取所选案例页图。配置的企业 Agent 和已获准的 DeepSeek 路径按参考原文出稿。上位候选需要核对原图时可直接打开对应页。DeepSeek 仅用于指纹匹配的获准批次和案例。

### Stage 3 · 现有技术对照

首版将第三步标为「后续」。已有现有技术材料或对照记录的项目，可从已确认分层稿进入对照。展开「准备现有技术材料」上传 PDF，记录公开号和公开日。由 IP 在原件对应页录入或绘制可确认的具体结构。勾选本次要比较的原件，点击「开始对照」，逐项查看明确命中和待人工核查的材料。命中链接可打开原件的具体页。

由 IP 选择拟排除的明确命中结构，按需收窄从属项，再点「试算修订范围」。页面给出各条款的新增、保留、移除及母从关系。修改范围后应重新试算。保存时填写修订理由，随后确认版本或导出 Word。文字、通式或未指定构型由 IP 核查。更复杂的改动可在「结构与草稿」编辑规则并重新核算。使用说明见 [第三阶段对照与修订](docs/stage-03.md)。

## 扫描版 PDF

上传 PDF 后，工作台提取文字并检查页眉、页码及隐藏文字层。缺正文或存在隐藏文字层的页自动排队执行本机 Windows OCR。图页保留原件页链接。旧参考案例在工作台启动后后台更新索引，历史草稿引用仍可回查。

OCR 优先使用运行工作台的 Windows 账号下已安装的识别语言包。语言缺失、识别失败或提取的正文不足时，工作台可用本地 Tesseract 复读原件页。它从 `dist/ocr-runtime/tesseract.exe`、PATH 或 Windows 标准安装目录查找，也可通过 `MARKUSH_TESSERACT` 指定路径。英文使用 `eng`，简体中文使用 `chi_sim`，不明语言的扫描页需要这两种识别数据。本地 OCR 无需把 PDF 发给模型。旧案例索引会在升级后重新提取。

复读保留页码。遇到有可识别栏间留白的页面，工作台会检查串栏并按栏复读。整页质量不足时，也可以按版面块收录可信正文，低置信度的内容留在原件中供核对。识别正文不足的图页保留原件，化合物名称、数字、上下标和图式均可回查。

## WorkBuddy 接入

已实现企业客户端回填流程。工作台创建证据包，IP 将获准的内容用于企业版 WorkBuddy，再回填结构化建议。应用验证证据、条款和分子编号，模型输出限于审核意见。

配置 Managed Agents 后，也可点「用 WorkBuddy 自动生成建议」直接调用专用 Agent。自动链路复用同一证据包、结构校验和人工复核流程，不会自动采纳建议。数据目录下的 `workbuddy-managed-agent.json` 配置示例：

    {
      "enterprise_id": "企业 ID",
      "agent_id": "专用 Agent ID",
      "api_base": "https://www.workbuddy.cn",
      "timeout_seconds": 240
    }

个人 API Key 不写入该配置或数据库。`scripts/start.ps1` 会从当前 Windows 账号的 `%LOCALAPPDATA%\MarkushLab\workbuddy-api.clixml` 读取加密密钥，并仅在服务进程内设置 `WORKBUDDY_API_KEY`。也可用同名环境变量覆盖配置。分层模型未就绪时，分层页会显示连接或配置提示。

integrations/workbuddy/markush-review/SKILL.md 是可供企业管理员审阅的 Skill 源文件，可作为专用 Agent 的撰写约束。实际租户权限、模型选择、额度和数据策略以企业配置为准。

## 备份与恢复

SQLite 在线备份与引用的 PDF 原件打包。恢复到全新目录会校验数据库和原件，清理浏览器登录会话，再重新排队未完成的任务。

备份用的 `--data` 应与服务启动时的 `-DataDirectory` 一致，放在 `backup` 前面。例如服务使用 `C:\MarkushLabData` 时：

    .\.venv\Scripts\python.exe -m markush --data C:\MarkushLabData backup C:\MarkushLabBackup\snapshot.zip
    .\.venv\Scripts\python.exe -m markush restore C:\MarkushLabBackup\snapshot.zip C:\MarkushLabRestore
    .\scripts\start.ps1 -DataDirectory C:\MarkushLabRestore -Port 8766

## 回归验证

    .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    .\.venv\Scripts\python.exe -m pytest -q
    Push-Location frontend
    npm.cmd run build
    npx.cmd --no-install playwright test
    Pop-Location

后端测试使用临时数据库和合成 PDF，覆盖基础拆分、三级草稿、证据匹配、Word、权限、并发版本及恢复。浏览器测试使用本机 Edge 和临时测试账号。测试账号由测试进程生成并随临时环境使用。


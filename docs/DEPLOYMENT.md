# 部署与恢复

构建前使用同一提交的干净检出。源码、构建配置和锁文件沿用 Git 约定的 LF，Windows 脚本使用 CRLF，原始数据和测试夹具保留仓库字节。换行策略变更后需重新构建并按当前检出校验清单，不得复用其他目录的旧资源或跳过摘要检查。静态检查工具独立于应用的前端锁文件。

[项目入口](../README.md) · [开发环境](DEVELOPMENT.md) · [运行模型](ARCHITECTURE.md)

## 首次安装

在 Windows 上将完整离线包解压到独立目录。安装目标为空目录，数据目录与程序分开。下例只安装不启动。示例中的磁盘、端口和目录都应替换成专用值。

```powershell
.\setup.ps1 -Target D:\LabDemo\App -DataDirectory D:\LabDemo\Data -Port 8766 -SkipStart
Set-Location D:\LabDemo\App
.\scripts\start.ps1 -ListenAddress 127.0.0.1 -Port 8766 -DataDirectory D:\LabDemo\Data -LocalOnly -LocalPreview
```

单机预览只绑定本机地址。账号模式去掉 `-LocalPreview`，用 `.\.venv\Scripts\python.exe -m markush --data D:\LabDemo\Data add-user demo --admin` 交互创建管理员。检查健康端点 `/api/health`、登录、模板、画布、保存和下载。内网多用户使用证书和私钥，或已有的受信任本机 TLS 代理。`-AllowHttp` 只适用于已许可的临时试用。邮箱入口 `-MailboxLogin` 与管理员地址、域名组合要按环境审核，不要把免密邮箱输入当作身份核验。

## 运行配置

- `scripts/start.ps1` 使用本机安装目录和 `frontend/dist`。`-LocalOnly` 或 `MARKUSH_LOCAL_ONLY=1` 禁止应用调用外部模型。开发工具的网络行为需另外控制。
- `scripts/workspace-runtime.ps1` 处理工作台配置。代表分子、分配、合并和示例四项分别由 `MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES`、`MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS`、`MARKUSH_WORKSPACE_AGENT_MERGE`、`MARKUSH_WORKSPACE_AGENT_EXAMPLES` 控制。脚本默认前两项开、后两项关，实际可用性仍受本地模式、凭据、依赖和授权限制。`MARKUSH_ENABLE_LAYERING` 默认由启动入口限制到管理员，测试环境可显式开启。
- WorkBuddy 使用运行 Windows 账号的 `%LOCALAPPDATA%\MarkushLab\workbuddy-api.clixml` 或受控进程环境 `WORKBUDDY_API_KEY`。离线模式不加载保存的凭据。企业代理配置在数据目录的 `workbuddy-managed-agent.json`。SDK 依赖位于 `integrations/codebuddy-stage1`，按获准环境单独安装。不要把密钥、租户配置或证据包放进仓库。启用 `auto-linked-chain-ai` 前核对自动任务的外发范围与授权。
- 经 WorkBuddy SDK 生成上位分层时，参考页图准备、SDK 排队、重试和图文降级共用 240 秒的模型调用预算。预算耗尽时停止后续交付，仍按分层规则处理可用的本地结果。
- 非内置演示批次使用 DeepSeek 分层时，从数据目录读取 UTF-8 普通文件 `deepseek-layering.json`。根对象只含当前批次的 `batch_sha256` 和对象 `documents`。后者只含必需的 `case` 和可选的 `support`，分别填对应 PDF 的 SHA-256。三个摘要均用 64 位小写十六进制字符串，键名不得重复。缺文件、文件不可读、结构或案例许可无效时停用本次许可。仅支持摘要无效或重复时排除该支持文件。更新时先核实授权及摘要，在同目录准备完整文件后原子替换。更新后重新核对选页和[撤回规则](BUSINESS_RULES.md#模型和人工判断)。内置演示批次仍使用固定合成文件映射。
- PDF 原件保存在数据目录。文本不足时检查 Windows OCR 语言包、`dist/ocr-runtime`、`MARKUSH_TESSERACT` 和语言数据 eng、chi_sim。优先验证可执行程序在目标路径能枚举语言，再用合成扫描页核实正文和来源页。中文路径兼容性应在目标机器复核。
- 已准备版本化目录时，`$ReleaseRoot` 下的 active 和 rollback 各自包含 markush_local_app.py、markush 和 ui。用相同的服务账号依次执行 `.\scripts\start-release.ps1 -ReleaseRoot $ReleaseRoot -CheckOnly`、去掉检查开关启动、另一个终端加 `-VerifyRunning` 确认。切换版本给每条命令加 `-Version rollback`。先验证数据兼容并停止旧进程。健康检查不能证明租户权限、额度或真实模型可用。

## 构建两个包

在已通过回归的干净 Git 检出目录构建前端。完整包使用 Git 跟踪清单确认开发文件，缺少清单时停止构建。完整包复用可信种子包中的 Python 安装程序和依赖轮子。另备齐 dist 中的 OCR、语言授权文件及 Excel 依赖。以目标脚本的参数为准。

```powershell
npm.cmd run build --prefix frontend
.\.venv\Scripts\python.exe -m scripts.package_update D:\LabDemo\update.zip
.\.venv\Scripts\python.exe -m scripts.package_offline D:\LabDemo\seed.zip D:\LabDemo\setup.zip
```

完整离线包附带已跟踪的测试、前端检查配置、类型声明、Git 钩子与 PR 模板，供离线查阅。它不含 Git 历史、开发虚拟环境或 Node 依赖，开发验收仍需可信检出和开发依赖。增量运行包不附带这些开发材料。解压不会安装 Git 钩子。

核对 Ketcher 依赖目录与公开资源清单，检查独立绘图模块是否进入可达的构建产物。使用外置 Indigo 的版本还要检查 indigo.wasm。验收在首次检查及生成回执时分别比对 ZIP 与伴随摘要，并冻结两份文件。回退结果按逐文件清单重算。

两包递归收集运行模块、显式资源和五份维护文档，兼容路径由构建生成。Vite 的模块归属、入口、动态依赖与文件摘要必须匹配。打包前核对跟踪清单，禁止从任意目录通配收集私人记录。解压到仓库外，分别从包内验证模块来源、静态文件、匿名拒绝、登录、模板、画布和 Word。保留提交号、制品摘要和演练日志。

涉及旧模块迁移时，分别从带运行清单的上一版和无清单的历史包升级，在副本上验证旧名、新名均能载入并指向同一实现。回退后复核原程序逐文件摘要与本地附加文件。程序回退和数据恢复分别演练，安装目录中的用户数据不能用旧程序包覆盖。

升级后刷新已打开的工作台，使用新页面下载上位稿。缺少概括结果的旧意见和已重新概括的意见需要当前预览令牌。升级验证应以合成旧稿对照规则发布前后的预览，确认过期下载被拦截，已保存的概括结果仍保持原文。无需改写历史意见。

前端、拆分接口和两个 SDK 适配器随同一版本核对。用旧合成稿验证暂缓与显式锁、原批选来源与人工确认、暂存恢复和两种取代基 Word。旧稿不批量回写。可逆相邻端口的任务版本从 `.adjacent1` 更新为 `.adjacent2`，同一锚点有多个末端端口的任务加 `.shared1`。相关旧试算失效，旧暂存可能只返回原令牌和创建时间，无法直接继续。升级前请先核对并保存需要保留的选择，保留可恢复的完整副本。升级后重新试算并核对逐号端点。已有共同成环证据须重新核验，不能仅凭 X 当前取值合列。检查包中 `query.mjs`、`chain-session.mjs` 与候选一致，离线演练不连接模型服务。

升级验收应保留一份多组重切的合成旧稿。若旧记录只标记归属冲突，普通重画仍应能预览，撤回无法定位的原切口应被拒绝。候选规则变化时，旧的可变位置、可交换端口或相连双位切口试算可能失效，需重新试算并核对选择。不要按旧选项序号套用新结果。

## 更新与回退

1. 在旧程序确认数据目录、当前版本、原件和任务。停写后生成快照 A，恢复到空目录验证。准备旧程序、旧依赖与 A 的配对副本。
2. 在隔离副本解开增量包。核对目标、端口和备份位置，在解压目录运行下面的更新命令。检查 before-update 备份。出现未知文件冲突或校验失败时先查实际差异，不要强行覆盖。
3. 用新程序打开旧稿，核对原件、历史和暂存。另存新稿，检查旧头版本被拒绝，再建快照 B。分别回读旧程序与 A、新程序与 B。
4. 发生问题先停写，保全新增稿和原件。仅回退程序时从增量解压目录执行下方 rollback 命令。依赖和数据是否需要切换须按验证过的配对决定。A 不含升级后的新增内容，禁止直接覆盖最新库。

```powershell
.\update.ps1 -Target D:\LabDemo\App -DataDirectory D:\LabDemo\Data -BackupDirectory D:\LabDemo\Backups -Port 8766
# 仅在决定回退、已停服且已保留新版数据后执行。$before 为实际备份目录。
& D:\LabDemo\App\.venv\Scripts\python.exe -I -B .\update_program.py rollback D:\LabDemo\App $before
```

没有 runtime-files.json 的历史安装使用 更新包根目录的 legacy_modules.json 对照重构前两个版本的旧路径和内容。仅为识别统一换行符，备份和回退保留原始字节。未知模块、被修改的旧实现或新增位置的同名本地文件应先另行核实。若无法识别旧程序，使用独立空目录安装并验证数据副本，不要手工删除旧文件。

## 数据备份

```powershell
.\.venv\Scripts\python.exe -m markush --data D:\LabDemo\Data backup D:\LabDemo\A.zip
.\.venv\Scripts\python.exe -m markush restore D:\LabDemo\A.zip D:\LabDemo\RestoredA
```

上位分层任务在排队时记录本次材料摘要、服务商和适用的模型。升级前先等在途请求结束。旧的待处理任务缺少这些依据时，需重新选择当前稿和材料并确认，不能沿用旧授权。

启动后检查旧案例的 PDF 索引。解析版本过旧或缺失时，后台可以在本地重新解析和执行 OCR。核对索引完成状态、当前摘录及旧引用。中断的原页精读需重新确认，详见[单次授权规则](BUSINESS_RULES.md#模型和人工判断)。

恢复使用新位置。核对数据库和原件摘要、项目版本、任务、审核记录、登录会话失效以及待授权任务的处理。业务页的历史恢复只创建新版本。模型授权、桌面 ChemDraw 双击编辑后保存重开及正式服务切换，均需要各自的实际环境证据。

### 旧项目与未完成的首稿

前后端同步更新。升级前打开的组合分层采纳框需关闭并刷新。直接调用采纳接口的客户端也要先取得[本次预览凭证](ARCHITECTURE.md#任务发布与材料切换)，缺失或不一致将收到 409。

更新前已打开的现有技术试算缺少账号绑定。更新后需要用保存人的账号重新试算。以旧稿的案例或支持页创建新版本前，核对这些页是否仍在共享、是否已被替换。

升级前核对项目的创建人和成员名单。旧库继续保留兼容字段，不要把所有成员批量改成审核人。旧审核人如果没有创建该项目且不是系统管理员，将失去项目管理能力。原编辑人可以在功能开放、依据齐备时自行确认具体版本。检查旧项目的创建者是否仍可用，缺少有效负责人的项目由系统管理员核对。

恢复备份后，先校验成员资格、项目当前稿和未完成任务。对仍有有效候选的旧自动首稿任务，由有权成员核对本批材料并确认接手。检查来源、实际建稿人、待确认状态和再次打开后的稿件数量。恢复前的个人委托不能成为新授权。程序回退可能恢复旧的角色判断及自动建稿行为，切换前单独复核未完成任务和权限。

旧恢复记录缺少可核实的结构化来源时，界面会提醒核实。旧修订没有证据签名时，以当时保存的核算输入检查材料。无法核实时，先重新对照再保存新版本。更新后让已有标签页刷新，以启用当前账号一致性检查。旧客户端或单独打开下载地址时没有页面账号信息，服务器按当前登录会话核对访问资格，无法比较原页面显示的账号。

### 全局规则迁移

备份保留当时生效的全局概括规则。恢复会校验规则内容、摘要和关联审计，再生成目标目录。管理员重置后才采用当前程序自带的默认规则。

升级旧数据前停写并保留完整目录副本，包括可能存在的 `generalization-rules.json`。新版首次打开副本时校验并迁入旧文件，写入独立的迁移审计，后续发布使用数据库。旧包留有规则发布审计却没有配套规则时，需从可信的同一快照取得旧规则文件，在旧数据的完整副本上迁入并重做备份。仅使用默认规则且没有发布记录的旧包可以使用当前内置规则恢复。程序回退配用升级前备份的数据副本。

## 开发与发布权限

本机 [Git 检查](DEVELOPMENT.md) 仅保护已接入的工作树。PR 通过、CI 成功和本地合并都不自动触发部署。远端运行、材料传输、目标机器发布与数据恢复分别确认授权范围，升级前核对实际运行提交与制品。

## 提交与制品验收

使用开发工作树的 Python 3.12 和已安装的两套前端依赖。准备可信的离线依赖目录，内有 ocr-runtime 与 xlsx-wheels，不含项目材料。以下 $proof 是仓库外本次证据根目录，run、review 指向当前 main 基线上的成功检查和独立评审原件。重跑时使用新的 rehearsal 目录。

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m scripts.delivery rehearse --assets D:\LabDemo\OfflineAssets --out "$proof\rehearsal"
$evidence = @('--run', "$proof\run", '--review', "$proof\review", '--rehearsal', "$proof\rehearsal")
& $python -m scripts.delivery accept @evidence
& $python -m scripts.delivery check @evidence
```

rehearse 使用当前开发依赖和同一份离线资源，分别从本地 main 与候选导出的临时源码构建增量包。交付构建要求实体 node_modules 目录，临时复制依赖以保留 Ketcher 模块归属。只复制更新器认可的 OCR 资源，拒绝资源目录联接。演练从候选 ZIP 解出的 `update.ps1 -CheckOnly` 启动只读预检，需显式指定临时目标和测试 Python。预检核对更新器、依赖轮子、历史兼容清单及程序文件。随后用包内 Python 更新器对带清单与无清单的临时程序分别升版和回退，逐文件对照并保留升级前、升级后、回退后的清单，核对本地文件保留。三次用应用内测试客户端核对健康、匿名访问拒绝和首页，另跑合成数据备份恢复。实际依赖安装、OCR 命令和实际机器上的历史安装需各自验证。

只有 accept 对比提交、评审、必跑步骤、制品、包旁摘要、演练日志及恢复测试的执行报告后才生成 acceptance.json。check 在交付前重验，任一项不匹配立即停止。记录只反映技术演练，不能授权合并、外发、上线或数据恢复。实际发布另存负责人决定、目标、旧版备份、数据快照、制品摘要、操作时间和线上验证。若切回旧版，另记对应数据版本及新增内容去向。出现旧版与新数据不兼容时先停写保全，不自动恢复旧快照。

升级前核对 PDF 原件与上传记录的摘要。识别使用独立的临时 PDF 副本，需确保临时目录可写且仅供运行账号使用。旧骨架证据包缺少候选快照，提交新意见前需重新准备。历史排除无可核对的覆盖结果时，应从原稿重新对照。

预留并发下载时校验 PDF 副本的临时空间。若原件校验失败，先检查存储和历史备份。重新上传会建立新的可用记录，不自动修复旧稿中的引用。

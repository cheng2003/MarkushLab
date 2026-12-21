# MarkushLab 离线安装

安装包附带 Windows x64 的 Python 3.12 安装程序、离线依赖和已构建的前端。完整解压后，在 PowerShell 里运行：

    powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1

默认安装程序到 `D:\MarkushLab`，将项目数据保存到 `D:\MarkushLabData`。安装完成后，打开脚本打印的访问地址。脚本用同一个地址检查服务是否就绪。部门内网试用时，以管理员身份运行 PowerShell 可以自动配置防火墙。

| 参数 | 用途 |
| --- | --- |
| `-Target` | 安装目录，默认 `D:\MarkushLab` |
| `-DataDirectory` | 项目数据目录，默认 `D:\MarkushLabData` |
| `-Port` | 端口，默认 8765 |
| `-ListenAddress` | 指定本机内网 IPv4 地址，省略时自动选择。本机试用可填 `127.0.0.1` |
| `-AdminEmail` | 管理员公司邮箱，省略时由安装脚本提示输入 |
| `-SkipStart` | 只安装程序和依赖 |

例如在本机另开一个端口试用：

    powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 -ListenAddress 127.0.0.1 -Port 8766

安装后可从程序目录手动启动。将下面的监听地址、管理员邮箱和数据目录换成实际值：

    .\scripts\start.ps1 -ListenAddress 192.168.1.50 -Port 8765 -AllowHttp -MailboxLogin -AdminEmail admin@simcere.com -DataDirectory D:\MarkushLabData

邮箱登录用于内网试用，页面会提示邮箱用于记录归属。共享发布的账号及 TLS 配置见程序目录里的 `README.md`。

## 备份与恢复

在程序目录运行。将 `--data` 填成启动时的 `-DataDirectory`，放在 `backup` 前：

    .\.venv\Scripts\python.exe -m markush --data D:\MarkushLabData backup D:\MarkushLabBackup\snapshot.zip
    .\.venv\Scripts\python.exe -m markush restore D:\MarkushLabBackup\snapshot.zip D:\MarkushLabRestore

恢复后，用 `-DataDirectory D:\MarkushLabRestore` 启动并核对项目和原件。

## 本机账号版的工作台 AI

普通启动使用 `scripts/start.ps1`。已准备好 active 或 rollback 快照的本机版本使用 `scripts/start-release.ps1`。两条路径共用 `scripts/workspace-runtime.ps1`，由当前 Windows 账号加载已加密的 WorkBuddy 凭据。显式进程配置优先。请勿将明文密钥写入脚本、命令行、日志或发布包。离线模式不会加载保存的凭据。

本机 127.0.0.1 的 8765 账号服务默认启用代表分子评议和变量归属建议，关闭合并和示例建议。保留四项独立开关。若切换版本，先在当前服务仍运行时执行下列第一条命令。预检会加载待发布的程序，检查开关、密钥、Node.js 和 SDK，不请求模型。预检通过、备份完成且没有任务后，停止原服务，再执行后两条。

    .\scripts\start-release.ps1 -ReleaseRoot $ReleaseRoot -CheckOnly
    .\scripts\start-release.ps1 -ReleaseRoot $ReleaseRoot
    .\scripts\start-release.ps1 -ReleaseRoot $ReleaseRoot -VerifyRunning

`$ReleaseRoot` 是包含 `active\markush_local_app.py`、`active\markush` 和 `active\ui` 的发布目录。回退时为每条命令加 `-Version rollback`。不要直接运行 Uvicorn 跳过凭据加载。若无法通过检查，先核对实际运行的 Windows 账号、凭据和依赖。上线后的核验会对照本次启动日志、对应进程和健康接口。密钥到期、额度不足和外部网络故障仍需通过实际业务调用发现。

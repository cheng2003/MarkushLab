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

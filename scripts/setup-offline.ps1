param(
    [string] $Target = 'D:\MarkushLab',
    [string] $DataDirectory = 'D:\MarkushLabData',
    [ValidateRange(1, 65535)] [int] $Port = 8765,
    [string] $AdminEmail,
    [string] $ListenAddress,
    [switch] $SkipStart
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSCommandPath
$source = Join-Path $root 'app'
$wheels = Join-Path $root 'wheels'
$installer = Join-Path $root 'python-3.12.10-amd64.exe'

function Step([string] $text) { Write-Host "`n== $text" -ForegroundColor Cyan }
function Fail([string] $text) {
    Write-Host "`n[失败] $text" -ForegroundColor Red
    exit 1
}

function Quote-Argument([string] $value) { "'" + $value.Replace("'", "''") + "'" }

$Target = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Target)
$DataDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DataDirectory)
if ((Test-Path -LiteralPath $Target) -and
    (-not (Test-Path -LiteralPath $Target -PathType Container) -or
     ((Get-Item -LiteralPath $Target -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
     (Get-ChildItem -LiteralPath $Target -Force | Select-Object -First 1))) {
    Fail '新安装请选择空目录。已有程序请使用增量更新包，或在新目录验证后切换。'
}
if (-not $SkipStart) {
    if ([string]::IsNullOrWhiteSpace($AdminEmail)) {
        $AdminEmail = (Read-Host '请输入管理员公司邮箱').Trim()
        if ([string]::IsNullOrWhiteSpace($AdminEmail)) {
            Fail '请填写管理员公司邮箱，或通过 -AdminEmail 传入。'
        }
    }
    if ($ListenAddress) {
        $address = $null
        if (-not [System.Net.IPAddress]::TryParse($ListenAddress, [ref]$address) -or
            $address.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork -or
            $address.ToString() -notmatch '^(127\.|10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)') {
            Fail '监听地址须为本机环回或已分配给本机的内网 IPv4 地址。'
        }
        $ip = $address.ToString()
        if (-not (Get-NetIPAddress -AddressFamily IPv4 -IPAddress $ip -ErrorAction SilentlyContinue)) {
            Fail "监听地址 $ip 未分配给本机。"
        }
    } else {
        $addresses = Get-NetIPAddress -AddressFamily IPv4 | Where-Object {
            $_.IPAddress -match '^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)' -and
            $_.InterfaceAlias -notmatch 'VMware|VMnet|vEthernet|Loopback|Bluetooth|蓝牙'
        }
        $ip = ($addresses | Where-Object { $_.IPAddress -like '172.*' } | Select-Object -First 1).IPAddress
        if (-not $ip) { $ip = ($addresses | Where-Object { $_.IPAddress -like '10.*' } | Select-Object -First 1).IPAddress }
        if (-not $ip) { $ip = ($addresses | Select-Object -First 1).IPAddress }
        if (-not $ip) { Fail '找不到内网 IPv4 地址，请先连接内网，或用 -ListenAddress 127.0.0.1 在本机试用。' }
    }
    $busy = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalAddress -in @($ip, '0.0.0.0', '::') }
    if ($busy) { Fail "地址 ${ip}:$Port 已被占用，请停止旧服务或用 -Port 指定其他端口。" }
}

Step '检查安装包完整性'
foreach ($path in @($source, $wheels, (Join-Path $source 'markush\app.py'))) {
    if (-not (Test-Path $path)) { Fail "缺少 $path，请把压缩包完整解压后再运行" }
}

Step '检查 Python 3.12'
$pyExe = $null
$pyArgs = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    $version = & py -3.12 -V 2>$null
    if ("$version" -match '3\.12') { $pyExe = 'py'; $pyArgs = @('-3.12') }
}
if (-not $pyExe -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $version = & python -V 2>&1
    if ("$version" -match '3\.12') { $pyExe = 'python' }
}
if (-not $pyExe) {
    Write-Host '未找到 Python 3.12，开始静默安装（约 1 分钟）...'
    if (-not (Test-Path $installer)) { Fail '缺少 python-3.12.10-amd64.exe' }
    $pythonInstall = Start-Process -FilePath $installer -Wait -PassThru -WindowStyle Hidden -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_pip=1'
    if ($pythonInstall.ExitCode -ne 0) { Fail "Python 安装程序退出，代码 $($pythonInstall.ExitCode)。" }
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $version = & py -3.12 -V 2>$null
        if ("$version" -match '3\.12') { $pyExe = 'py'; $pyArgs = @('-3.12') }
    }
    if (-not $pyExe -and (Get-Command python -ErrorAction SilentlyContinue)) {
        $version = & python -V 2>&1
        if ("$version" -match '3\.12') { $pyExe = 'python' }
    }
    if (-not $pyExe) { Fail 'Python 安装后仍找不到 3.12，请重开终端后再运行本脚本' }
}

$verifier = Join-Path $root 'update_program.py'
& $pyExe @pyArgs -I -B $verifier verify $source
if ($LASTEXITCODE -ne 0) { Fail '安装包文件不完整或已变化，请重新解压。' }
Step "复制程序到 $Target"
New-Item -ItemType Directory -Force $Target | Out-Null
Copy-Item (Join-Path $source '*') $Target -Recurse -Force

& $pyExe @pyArgs -I -B $verifier verify $Target
if ($LASTEXITCODE -ne 0) { Fail '安装后程序清单不匹配。' }

Step '创建虚拟环境'
$venvPy = Join-Path $Target '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
    & $pyExe @pyArgs -m venv (Join-Path $Target '.venv')
}
if (-not (Test-Path $venvPy)) { Fail '虚拟环境创建失败' }

Step '安装依赖（离线）'
& $venvPy -m pip install --no-index --find-links $wheels -r (Join-Path $Target 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Fail '依赖安装失败，检查 wheels 目录是否完整' }

if ($SkipStart) {
    Write-Host '安装完成。启动方式见程序目录中的 DEPLOY.md。'
    exit 0
}

if ($ip -notlike '127.*') {
    Step '配置防火墙'
    $ruleName = "MarkushLab-TCP-$Port"
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($admin) {
        if (-not (Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -Name $ruleName -DisplayName "MarkushLab TCP $Port" -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Any | Out-Null
        }
        Write-Host "已放行 TCP $Port"
    } else {
        Write-Host '当前不是管理员。如需同事访问，请用管理员 PowerShell 配置防火墙：'
        Write-Host "  New-NetFirewallRule -Name '$ruleName' -DisplayName 'MarkushLab TCP $Port' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Any"
    }
}

Step '启动服务'
New-Item -ItemType Directory -Force -Path $DataDirectory | Out-Null
$stdoutLog = Join-Path $DataDirectory 'startup.stdout.log'
$stderrLog = Join-Path $DataDirectory 'startup.stderr.log'
$entry = Quote-Argument (Join-Path $Target 'scripts\start.ps1')
$startCommand = "& $entry -ListenAddress $ip -Port $Port -AllowHttp -MailboxLogin -AdminEmail $(Quote-Argument $AdminEmail) -DataDirectory $(Quote-Argument $DataDirectory)"
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($startCommand))
$arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded)
$server = Start-Process -FilePath 'powershell.exe' -ArgumentList $arguments -WorkingDirectory $Target `
    -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog
$serviceUrl = "http://${ip}:$Port"

Add-Type -AssemblyName System.Net.Http
$handler = New-Object System.Net.Http.HttpClientHandler
$handler.UseProxy = $false
$client = New-Object System.Net.Http.HttpClient($handler)
$client.Timeout = [TimeSpan]::FromSeconds(2)
$deadline = [DateTime]::UtcNow.AddSeconds(30)
$ready = $false
try {
    while ([DateTime]::UtcNow -lt $deadline -and -not $server.HasExited) {
        try {
            $health = $client.GetStringAsync("$serviceUrl/api/health").GetAwaiter().GetResult() | ConvertFrom-Json
            if ($health.status -eq 'ok') {
                $ready = $true
                break
            }
        } catch {
            # The process may not have opened the listener yet.
        }
        Start-Sleep -Milliseconds 400
    }
} finally {
    $client.Dispose()
}
if (-not $ready) {
    Fail "$serviceUrl/api/health 未返回就绪状态。启动日志：$stderrLog。可手动运行：$startCommand"
}

Write-Host "`n完成。访问地址：$serviceUrl" -ForegroundColor Green
Write-Host "  数据目录：$DataDirectory"
Write-Host "  登录方式：输入公司邮箱，不需要密码"

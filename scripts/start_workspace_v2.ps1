# Start a separate, loopback-only development instance. Never source scripts/start.ps1 here.
[CmdletBinding()]
param([ValidateRange(1024,65535)][int]$Port = 28747, [switch]$Offline, [switch]$Chemistry, [switch]$Writing, [switch]$Delivery)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if ($Delivery -and !$PSBoundParameters.ContainsKey('Port')) { $Port = 28750 }
if (($Writing -and $Chemistry) -or ($Delivery -and ($Writing -or $Chemistry))) { throw 'Choose one workspace.' }
if ($Writing -and !$PSBoundParameters.ContainsKey('Port')) { $Port = 28749 }
if ($Chemistry -and !$PSBoundParameters.ContainsKey('Port')) { $Port = 28748 }
$build = if ($Delivery) { 'dist-delivery' } elseif ($Writing) { 'dist-writing' } elseif ($Chemistry) { 'dist-chemistry' } else { 'dist-integration' }
$static = Join-Path $root "frontend\$build\index.html"
if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $static)) {
    throw "Set up .venv and run npm run build -- --outDir $build in frontend first."
}
if ($Port -in @(8765, 28746)) { throw 'Choose a separate port for this workspace.' }
$instance = if ($Delivery) { 'workspace-delivery' } elseif ($Writing) { 'workspace-writing' } elseif ($Chemistry) { 'workspace-chemistry' } else { 'workspace-accounts' }
$directory = Join-Path $root "instance\$instance"
foreach ($item in @((Join-Path $root 'instance'),$directory)) {
    if ((Test-Path -LiteralPath $item) -and ((Get-Item -LiteralPath $item).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'The V2 instance must be inside this checkout.'
    }
}
$agentKeys = @('MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES','MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS')
$previous = @{}
foreach ($key in @('MARKUSH_LOCAL_ONLY','MARKUSH_ENABLE_LAYERING','WORKBUDDY_API_KEY') + $agentKeys) {
    $previous[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
}
Push-Location -LiteralPath $root
try {
    $env:MARKUSH_LOCAL_ONLY = '1'
    $env:MARKUSH_ENABLE_LAYERING = '1'
    if (!$Offline) {
        if (!$env:WORKBUDDY_API_KEY -and !$env:WORKBUDDY_API_KEYS) {
            $path = Join-Path $env:LOCALAPPDATA 'MarkushLab\workbuddy-api.clixml'
            if (Test-Path -LiteralPath $path -PathType Leaf) {
                $stored = Import-Clixml -LiteralPath $path
                if ($stored -is [System.Security.SecureString]) {
                    $env:WORKBUDDY_API_KEY = [System.Net.NetworkCredential]::new('', $stored).Password
                }
            }
        }
        foreach ($name in $agentKeys) {
            if ($null -eq $previous[$name]) {
                [Environment]::SetEnvironmentVariable($name, '1', 'Process')
            }
        }
        $env:MARKUSH_LOCAL_ONLY = '0'
        & $python -B -c 'from markush.workbuddy_sdk import available; raise SystemExit(0 if available() else 1)'
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'WorkBuddy is unavailable. Starting with chemical checks and manual editing.'
            $env:MARKUSH_LOCAL_ONLY = '1'
        }
    }
    & $python -B -m markush --data $directory serve --frontend-build $build --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) { throw 'Workspace process did not start or exited with an error.' }
} finally {
    Pop-Location
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key,$previous[$key],'Process')
    }
}

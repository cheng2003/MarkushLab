# Start a separate, loopback-only development instance. Never source scripts/start.ps1 here.
[CmdletBinding()]
param([ValidateRange(1024,65535)][int]$Port = 28747, [switch]$Offline)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$static = Join-Path $root 'frontend\dist-integration\index.html'
if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $static)) {
    throw 'Set up .venv and run npm run build -- --outDir dist-integration in frontend first.'
}
if ($Port -in @(8765, 28746)) { throw 'Choose a separate port for this workspace.' }
$directory = Join-Path $root 'instance\workspace-accounts'
foreach ($item in @((Join-Path $root 'instance'),$directory)) {
    if ((Test-Path -LiteralPath $item) -and ((Get-Item -LiteralPath $item).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'The V2 instance must be inside this checkout.'
    }
}
$previous = @{}
foreach ($key in @('MARKUSH_LOCAL_ONLY','MARKUSH_ENABLE_LAYERING','MARKUSH_WORKSPACE_AGENT','WORKBUDDY_API_KEY')) {
    $previous[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
}
Push-Location -LiteralPath $root
try {
    $env:MARKUSH_LOCAL_ONLY = '1'
    $env:MARKUSH_ENABLE_LAYERING = '1'
    $env:MARKUSH_WORKSPACE_AGENT = '0'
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
        $env:MARKUSH_WORKSPACE_AGENT = '1'
        $env:MARKUSH_LOCAL_ONLY = '0'
        & $python -B -c 'from markush.workbuddy_sdk import available; raise SystemExit(0 if available() else 1)'
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'WorkBuddy is unavailable. Starting with chemical checks and manual editing.'
            $env:MARKUSH_WORKSPACE_AGENT = '0'
            $env:MARKUSH_LOCAL_ONLY = '1'
        }
    }
    & $python -B -m markush --data $directory serve --frontend-build dist-integration --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) { throw 'Workspace process did not start or exited with an error.' }
} finally {
    Pop-Location
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key,$previous[$key],'Process')
    }
}

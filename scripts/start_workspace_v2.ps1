# Start a separate, loopback-only development instance. Never source scripts/start.ps1 here.
[CmdletBinding()]
param([ValidateRange(1024,65535)][int]$Port = 28746)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$static = Join-Path $root 'frontend\dist\index.html'
if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $static)) {
    throw 'Build the isolated Python environment and frontend first.'
}
if ($Port -eq 8765) { throw 'Choose a separate port for this workspace.' }
$directory = Join-Path $root 'instance\workspace-v2'
foreach ($item in @((Join-Path $root 'instance'),$directory)) {
    if ((Test-Path -LiteralPath $item) -and ((Get-Item -LiteralPath $item).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'The V2 instance must be inside this checkout.'
    }
}
$previous = @{}
foreach ($key in @('MARKUSH_LOCAL_ONLY','MARKUSH_WORKSPACE_V2','MARKUSH_ENABLE_LAYERING')) {
    $previous[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
}
Push-Location -LiteralPath $root
try {
    $env:MARKUSH_LOCAL_ONLY = '1'
    $env:MARKUSH_WORKSPACE_V2 = '1'
    $env:MARKUSH_ENABLE_LAYERING = '1'
    & $python -B -m markush --data $directory serve --local-preview --local-only --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) { throw 'Workspace process did not start or exited with an error.' }
} finally {
    Pop-Location
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key,$previous[$key],'Process')
    }
}

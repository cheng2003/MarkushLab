# Versioned 127.0.0.1 account service. Always run -CheckOnly before stopping a working version.
param(
    [Parameter(Mandatory)][string]$ReleaseRoot,
    [ValidateSet('active','rollback')][string]$Version='active',
    [switch]$CheckOnly,
    [switch]$VerifyRunning
)
$ErrorActionPreference = 'Stop'
if ($CheckOnly -and $VerifyRunning) { throw 'Choose one validation mode.' }
. (Join-Path $PSScriptRoot 'workspace-runtime.ps1')
$appRoot = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $appRoot '.venv\Scripts\python.exe'
$ReleaseRoot = (Resolve-Path -LiteralPath $ReleaseRoot).Path
$dir = Join-Path $ReleaseRoot $Version
foreach ($file in @($runtime, "$dir\markush_local_app.py", "$dir\markush\workspace_advice.py", "$dir\ui\index.html")) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "Release file missing: $file" }
}
$check = @'
import json, os, shutil, sys
from pathlib import Path
folder = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(folder))
from markush import workbuddy_sdk as sdk, workspace_advice as advice
from markush.model_policy import local_only
if Path(advice.__file__).resolve().parent != folder / "markush":
    sys.exit("Wrong application directory.")
flags = {k: os.getenv("MARKUSH_WORKSPACE_AGENT_" + k.upper()) for k in advice.FEATURES}
if not local_only() and any(v not in ("0", "1") for v in flags.values()):
    sys.exit("Missing or invalid workspace agent flag.")
expected = {k: not local_only() and v == "1" for k,v in flags.items()}
if any(expected.values()):
    if not sdk.api_keys():
        sys.exit("WorkBuddy credential not loaded. Check the Windows account and saved credential.")
    if not shutil.which("node") or not sdk.RUNNER.is_file() or not sdk.available():
        sys.exit("WorkBuddy Node runtime or SDK unavailable.")
if advice.capabilities() != expected:
    sys.exit("Configured workspace agent flags disagree with actual capabilities.")
import markush_local_app
if advice.capabilities() != expected:
    sys.exit("Release entry point changed the effective workspace agent flags.")
print(json.dumps(dict(agents=expected, keys=sdk.queue_status()["key_count"])))
'@
Invoke-MarkushWorkspaceRuntime -LocalAccounts -Action {
    $output = $check | & $runtime -B - $dir
    if ($LASTEXITCODE -ne 0) { throw 'Release check failed. Existing service not changed.' }
    $wanted = $output | ConvertFrom-Json
    Write-Output ("Preflight: " + ($wanted.agents | ConvertTo-Json -Compress))
    if ($CheckOnly) { return }
    if ($VerifyRunning) {
        $serverLog = (Get-ChildItem -LiteralPath $ReleaseRoot -Filter "$Version-*-server.log" -File |
            Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName
        if (!$serverLog) { throw 'No startup log for this version.' }
    } else {
        $stamp = Get-Date -Format yyyyMMdd-HHmmss-fff
        $serverLog = Join-Path $ReleaseRoot "$Version-$stamp-server.log"
        $stdLog = Join-Path $ReleaseRoot "$Version-$stamp-out.log"
        $launch = '-B -m uvicorn markush_local_app:app --app-dir "'+$dir+'" --host 127.0.0.1 --port 8765 --no-access-log'
        $proc = Start-Process -FilePath $runtime -ArgumentList $launch -WindowStyle Hidden -WorkingDirectory $appRoot -PassThru -RedirectStandardOutput $stdLog -RedirectStandardError $serverLog
    }
    for ($n=0; $n -lt 90; $n++) {
        Start-Sleep -Milliseconds 400
        if (!$VerifyRunning -and $proc.HasExited) { throw "Server exited. Check $serverLog" }
        # The redirected log exists before Uvicorn writes its first complete line.
        $log = Get-Content -LiteralPath $serverLog -Raw -Encoding utf8
        if ([string]::IsNullOrWhiteSpace($log) -or !$log.Contains('Uvicorn running on http://127.0.0.1:8765')) {
            continue
        }
        if ($log -notmatch 'Started server process \[(\d+)\]') { continue }
        $serverId = [int]$Matches[1]
        $server = Get-CimInstance Win32_Process -Filter "ProcessId=$serverId"
        if (!$server -or !$server.CommandLine.Contains($dir) -or !$server.CommandLine.Contains('--port 8765')) {
            throw 'Startup log does not belong to the running release.'
        }
        $health = Invoke-RestMethod 'http://127.0.0.1:8765/api/health' -TimeoutSec 5
        if ($health.status -ne 'ok' -or $health.ai_queue.key_count -ne $wanted.keys) {
            throw 'Release verification failed: service health or credential count mismatch.'
        }
        $line = [regex]::Match($log, 'Workspace AI:\s*(\{[^\r\n]+\})').Groups[1].Value
        if (!$line) { throw 'Startup did not report workspace agent capabilities.' }
        foreach ($item in $wanted.agents.PSObject.Properties) {
            $pattern = "'" + [regex]::Escape($item.Name) + "'\s*:\s*(True|False)\b"
            $actual = [regex]::Match($line, $pattern).Groups[1].Value
            if (!$actual -or [bool]::Parse($actual) -ne $item.Value) {
                throw "Runtime capability mismatch: $($item.Name), expected $($item.Value), observed $actual"
            }
        }
        Write-Output "Healthy $Version service $serverId with verified workspace agents."
        return
    }
    throw 'Release start timed out.'
}

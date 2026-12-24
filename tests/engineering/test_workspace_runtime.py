"""Windows launcher regression checks. No live credentials or model traffic."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from scripts.package_update import RUNTIME_SCRIPTS

ROOT = Path(__file__).resolve().parents[2]
SHELL = shutil.which("pwsh") or shutil.which("powershell")
windows = pytest.mark.skipif(os.name != "nt" or not SHELL, reason="Windows PowerShell launcher")


def test_all_windows_launchers_ship_the_same_runtime():
    assert {"start-release.ps1", "start.ps1", "workspace-runtime.ps1"} <= set(RUNTIME_SCRIPTS)
    for name in ("start.ps1","start-release.ps1"):
        text = (ROOT / "scripts" / name).read_text(encoding="utf8")
        assert "workspace-runtime.ps1" in text and "Invoke-MarkushWorkspaceRuntime" in text


def run_shell(tmp_path, code):
    env = {k:v for k,v in os.environ.items() if not k.startswith(("WORKBUDDY_", "MARKUSH_", "DEEPSEEK_"))}
    env["LOCALAPPDATA"] = str(tmp_path)
    result = subprocess.run(
        [SHELL, "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference='Stop';. ./scripts/workspace-runtime.ps1;"+code],
        cwd=ROOT, env=env, capture_output=True, timeout=40)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert b"fixture-secret" not in result.stdout + result.stderr


@windows
def test_windows_credential_loading_offline_and_cleanup(tmp_path):
    run_shell(tmp_path, r"""
    $d=Join-Path $env:LOCALAPPDATA 'MarkushLab'
    New-Item -Path $d -ItemType Directory | Out-Null
    ConvertTo-SecureString 'fixture-secret' -AsPlainText -Force |
        Export-Clixml -LiteralPath (Join-Path $d 'workbuddy-api.clixml')
    foreach ($i in 1,2) {
        Invoke-MarkushWorkspaceRuntime -LocalAccounts -Action {
            if ($env:WORKBUDDY_API_KEY -ne 'fixture-secret') { throw 'Not loaded' }
            if ("$env:MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES$env:MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS$env:MARKUSH_WORKSPACE_AGENT_MERGE$env:MARKUSH_WORKSPACE_AGENT_EXAMPLES" -ne '1100') { throw 'Defaults changed' }
        }
        if ((Test-Path Env:WORKBUDDY_API_KEY) -or (Test-Path Env:MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS)) { throw 'State left behind' }
    }
    Invoke-MarkushWorkspaceRuntime -LocalAccounts -LocalOnly -Action {
        if ($env:WORKBUDDY_API_KEY -or $env:MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS) { throw 'Offline leak' }
    }
    $env:MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES='0'
    $env:WORKBUDDY_API_KEYS='override'
    try {
        Invoke-MarkushWorkspaceRuntime -LocalAccounts -Action {
            if ($env:WORKBUDDY_API_KEY -or $env:MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES -ne '0') { throw 'Override lost' }
            throw 'fixture failure'
        }
    } catch { if ($_.Exception.Message -ne 'fixture failure') { throw } }
    if ($env:WORKBUDDY_API_KEYS -ne 'override' -or $env:MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES -ne '0' -or (Test-Path Env:MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS)) { throw 'Bad cleanup' }
    """)


@windows
def test_preflight_rejects_missing_credentials_without_starting_service(tmp_path):
    runtime = ROOT / ".venv" / "Scripts" / "python.exe"
    if not runtime.is_file():
        pytest.skip("Local Windows runtime not installed")
    active = tmp_path / "active"
    (active / "ui").mkdir(parents=True)
    (active / "ui" / "index.html").touch()
    (active / "markush_local_app.py").write_text("raise RuntimeError('should not be started')\n")
    shutil.copytree(ROOT / "markush", active / "markush", ignore=shutil.ignore_patterns("__pycache__"))
    run_shell(tmp_path, r"""
    $rejected=$false
    try { & ./scripts/start-release.ps1 -ReleaseRoot $env:LOCALAPPDATA -CheckOnly }
    catch { if ($_.Exception.Message -notlike 'Release check failed*') { throw }; $rejected=$true }
    if (!$rejected -or (Get-ChildItem $env:LOCALAPPDATA -Filter '*-server.log')) { throw 'Preflight did not block the deployment' }
    """)

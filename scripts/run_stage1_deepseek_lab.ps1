param(
    [switch] $Compare,
    [switch] $ThinkingProbe,
    [ValidateSet('deepseek-flash')]
    [string] $Model = 'deepseek-flash'
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo '.venv\Scripts\python.exe'
$keyPath = Join-Path $env:LOCALAPPDATA 'MarkushLab\deepseek-dev.clixml'
$key = Import-Clixml -LiteralPath $keyPath
if ($key -isnot [System.Security.SecureString] -or $key.Length -eq 0) {
    throw 'The saved DeepSeek credential is missing or invalid.'
}

$lab = Join-Path $repo 'instance\model-lab'
New-Item -ItemType Directory -Path $lab -Force | Out-Null
$prefix = if ($ThinkingProbe) {'stage1-deepseek-thinking-probe-'} elseif ($Compare) {'stage1-deepseek-comparison-'} else {'stage1-deepseek-verified-'}
$report = Join-Path $lab ($prefix + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json')
$savedKey = $env:DEEPSEEK_API_KEY
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($key)
Push-Location -LiteralPath $repo
try {
    $env:DEEPSEEK_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    if ($ThinkingProbe) {
        & $python -B -m scripts.stage1_provider_comparison --model $Model --thinking-probe --output $report
    } elseif ($Compare) {
        & $python -B -m scripts.stage1_provider_comparison --model $Model --output $report
    } else {
        & $python -B -m scripts.stage1_verified_candidates --output $report
    }
    if ($LASTEXITCODE -ne 0) { throw 'The DeepSeek benchmark did not complete.' }
    Write-Output $report
} finally {
    $env:DEEPSEEK_API_KEY = $savedKey
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    Pop-Location
}

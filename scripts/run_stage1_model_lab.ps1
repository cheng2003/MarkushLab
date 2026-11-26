param(
    [ValidateSet('1.7b', '4b')]
    [string] $Model = '1.7b',
    [int] $Port = 18089,
    [ValidateRange(1, 8)]
    [int] $Threads = 4
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$lab = Join-Path $repo 'instance\model-lab'
$server = Join-Path $lab 'llama-b12282-cpu\llama-server.exe'
$modelName = if ($Model -eq '4b') { 'qwen3-4b-instruct-q4_k_m' } else { 'qwen3-1.7b-q4_k_m' }
$weights = Join-Path $lab ($modelName + '.gguf')
$python = Join-Path $repo '.venv\Scripts\python.exe'
foreach ($required in @($server, $weights, $python)) {
    if (!(Test-Path -LiteralPath $required -PathType Leaf)) { throw "Missing file: $required" }
}
if (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue) {
    throw "Loopback port $Port is already in use."
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$report = Join-Path $lab ('stage1-qwen3-' + $Model + '-' + $stamp + '.json')
$stdout = Join-Path $lab ('llama-' + $stamp + '.log')
$stderr = Join-Path $lab ('llama-' + $stamp + '-error.log')
$os = Get-CimInstance Win32_OperatingSystem
$before = $os.FreePhysicalMemory
$serverArgs = @('--offline', '--no-ui', '--host', '127.0.0.1', '--port', "$Port",
    '--model', ('"' + $weights + '"'), '--alias', $modelName,
    '--n-gpu-layers', '0', '--ctx-size', '2048', '--parallel', '1', '--threads', "$Threads",
    '--threads-batch', "$Threads", '--reasoning-budget', '0')
$proc = Start-Process -FilePath $server -WindowStyle Hidden -PassThru -WorkingDirectory (Split-Path -Parent $server) -ArgumentList $serverArgs -RedirectStandardOutput $stdout -RedirectStandardError $stderr

try {
    $ready = $false
    for ($attempt = 0; $attempt -lt 80; $attempt++) {
        if ($proc.HasExited) { break }
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
            if ($health.status -eq 'ok') { $ready = $true; break }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    if (!$ready) { Get-Content -LiteralPath $stderr -Tail 18; throw 'The local model did not become ready.' }

    $listeners = @(Get-NetTCPConnection -State Listen -OwningProcess $proc.Id -ErrorAction SilentlyContinue)
    if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1' -or $listeners[0].LocalPort -ne $Port) {
        throw 'The model process did not bind exclusively to the requested loopback address.'
    }

    Push-Location -LiteralPath $repo
    try { & $python -B -m scripts.stage1_local_eval --port $Port --output $report }
    finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { throw 'The benchmark script failed.' }
    $measured = Get-Process -Id $proc.Id
    $after = Get-CimInstance Win32_OperatingSystem
    $machine = [ordered]@{
        model = $modelName
        cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name)
        system_visible_mib = [math]::Round($os.TotalVisibleMemorySize / 1024)
        system_available_before_mib = [math]::Round($before / 1024)
        system_available_at_end_mib = [math]::Round($after.FreePhysicalMemory / 1024)
        server_peak_working_set_mib = [math]::Round($measured.PeakWorkingSet64 / 1MB)
        threads = $Threads
        context_tokens = 2048
        slots = 1
        endpoint = "http://127.0.0.1:$Port"
        report = $report
    }
    $machine | ConvertTo-Json | Set-Content -LiteralPath ($report + '.machine.json') -Encoding utf8
    $machine | ConvertTo-Json -Compress
} finally {
    if (!$proc.HasExited) { Stop-Process -Id $proc.Id }
}


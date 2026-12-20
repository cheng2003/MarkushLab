param(
    [string] $Target = 'D:\MarkushLab',
    [Parameter(Mandatory=$true)][string] $DataDirectory,
    [string] $BackupDirectory = 'D:\MarkushLabBackup',
    [ValidateRange(1,65535)][int] $Port = 8765
)

$ErrorActionPreference = 'Stop'
$payload = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'app')).Path
$installed = (Resolve-Path -LiteralPath $Target).Path
$data = (Resolve-Path -LiteralPath $DataDirectory).Path
$backupRoot = [IO.Path]::GetFullPath($BackupDirectory)

$python = Join-Path $installed '.venv\Scripts\python.exe'
$database = Join-Path $data 'lab.sqlite3'
$wheels = Join-Path $PSScriptRoot 'wheels'
$xlsxRequirements = Join-Path $payload 'requirements-xlsx.txt'
$ocrRuntime = Join-Path $payload 'dist\ocr-runtime'
foreach ($path in @($python, $database, (Join-Path $installed 'markush\app.py'),
        (Join-Path $payload 'markush\case_retrieval.py'), (Join-Path $payload 'frontend\dist\index.html'), $xlsxRequirements,
        (Join-Path $ocrRuntime 'tesseract.exe'), (Join-Path $ocrRuntime 'tessdata\eng.traineddata'),
        (Join-Path $ocrRuntime 'tessdata\chi_sim.traineddata'), (Join-Path $ocrRuntime 'tessdata\configs\tsv'))) {
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Required file not found: $path" }
}
# Check both file-to-package and package-to-file collisions before any writes.
$modules = Get-ChildItem -LiteralPath (Join-Path $payload 'markush') -Recurse -File -Filter '*.py'
foreach ($module in $modules) {
    $relative = $module.FullName.Substring($payload.Length + 1)
    $dest = Join-Path $installed $relative
    if ($module.Name -eq '__init__.py') {
        $conflict = (Split-Path -Parent $dest) + '.py'
    } else {
        $conflict = Join-Path ($dest.Substring(0, $dest.Length - 3)) '__init__.py'
    }
    if (Test-Path -LiteralPath $conflict -PathType Leaf) {
        throw "Conflicting Python module: $conflict. Check the old installation before updating."
    }
}
$ocrLanguages = & (Join-Path $ocrRuntime 'tesseract.exe') --tessdata-dir (Join-Path $ocrRuntime 'tessdata') --list-langs
if ($LASTEXITCODE -ne 0 -or 'eng' -notin $ocrLanguages -or 'chi_sim' -notin $ocrLanguages) {
    throw 'Bundled OCR runtime could not load both languages. No program files were modified.'
}
if (!(Test-Path -LiteralPath $wheels -PathType Container)) { throw "Offline wheels not found: $wheels" }
foreach ($root in @($installed, $data, $payload)) {
    $prefix = $root.TrimEnd('\') + '\'
    if (($backupRoot.TrimEnd('\') + '\').StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Choose a backup directory outside the program, project data, and extracted update.'
    }
}
if ($installed -ieq $payload) { throw 'Extract the update to a separate directory.' }
$listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
if ($listeners | Where-Object Port -eq $Port) {
    throw "Stop the existing workbench on port $Port before applying the update."
}

$backup = Join-Path $backupRoot ('before-update-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$programBackup = Join-Path $backup 'program'
New-Item -Path $programBackup -ItemType Directory | Out-Null

Push-Location -LiteralPath $installed
try {
    & $python -m markush --data $data backup (Join-Path $backup 'data.zip')
    if ($LASTEXITCODE -ne 0) { throw 'Data backup failed. No program files were modified.' }
} finally {
    Pop-Location
}

& $python -m pip install --disable-pip-version-check --no-index --find-links $wheels -r $xlsxRequirements
if ($LASTEXITCODE -ne 0) { throw 'Excel dependencies could not be installed. No program files were modified.' }

$files = Get-ChildItem -LiteralPath $payload -Recurse -File
foreach ($file in $files) {
    $relative = $file.FullName.Substring($payload.Length + 1)
    $existing = Join-Path $installed $relative
    if (Test-Path -LiteralPath $existing -PathType Leaf) {
        $saved = Join-Path $programBackup $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $saved) | Out-Null
        Copy-Item -LiteralPath $existing -Destination $saved
    }
}

try {
    foreach ($file in $files) {
        $relative = $file.FullName.Substring($payload.Length + 1)
        $updated = Join-Path $installed $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $updated) | Out-Null
        Copy-Item -LiteralPath $file.FullName -Destination $updated -Force
    }
} catch {
    throw "The update did not finish. Keep the service stopped. Program and data backups: $backup"
}

Write-Output "Updated: $installed"
Write-Output "Existing data: $data"
Write-Output "Backups: $backup"
Write-Output 'Start the workbench using the same account, data directory, and launch settings as before.'

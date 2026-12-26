[CmdletBinding(DefaultParameterSetName='Apply')]
param(
    [string] $Target = 'D:\MarkushLab',
    [Parameter(ParameterSetName='Apply',Mandatory=$true)][string] $DataDirectory,
    [Parameter(ParameterSetName='Apply')][string] $BackupDirectory = 'D:\MarkushLabBackup',
    [Parameter(ParameterSetName='Apply')][ValidateRange(1,65535)][int] $Port = 8765,
    [Parameter(ParameterSetName='Check',Mandatory=$true)][switch] $CheckOnly,
    [Parameter(ParameterSetName='Check',Mandatory=$true)][string] $CheckPython
)

$ErrorActionPreference = 'Stop'
$updater = Join-Path $PSScriptRoot 'update_program.py'
if (!(Test-Path -LiteralPath $updater -PathType Leaf)) { throw "Required file not found: $updater" }
if ($CheckOnly) {
    if (!$PSBoundParameters.ContainsKey('Target')) { throw 'CheckOnly requires an explicit target directory.' }
    $installed = (Resolve-Path -LiteralPath $Target).Path
    $python = (Resolve-Path -LiteralPath $CheckPython).Path
    & $python -I -B $updater check-bundle $installed
    if ($LASTEXITCODE -ne 0) { throw 'Bundle preflight failed.' }
    return
}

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
& $python -I -B $updater check-bundle $installed | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Program preflight failed. Nothing has been changed.' }
# Tesseract's CLI may fail to decode an absolute extraction path with non-ASCII characters.
Push-Location -LiteralPath $ocrRuntime
try {
    $ocrLanguages = & '.\tesseract.exe' --tessdata-dir '.\tessdata' --list-langs
} finally {
    Pop-Location
}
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
New-Item -Path $backup -ItemType Directory | Out-Null

Push-Location -LiteralPath $installed
try {
    & $python -m markush --data $data backup (Join-Path $backup 'data.zip')
    if ($LASTEXITCODE -ne 0) { throw 'Data backup failed. No program files were modified.' }
} finally {
    Pop-Location
}

& $python -m pip install --disable-pip-version-check --no-index --find-links $wheels -r $xlsxRequirements
if ($LASTEXITCODE -ne 0) { throw 'Excel dependencies could not be installed. No program files were modified.' }

& $python -I -B $updater upgrade $payload $installed $backup
if ($LASTEXITCODE -ne 0) {
    throw "The update did not finish. Keep the service stopped and verify program and data backups: $backup"
}

Write-Output "Updated: $installed"
Write-Output "Existing data: $data"
Write-Output "Backups: $backup"
Write-Output 'Start the workbench using the same account, data directory, and launch settings as before.'

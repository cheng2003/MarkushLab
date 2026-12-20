param(
    [string] $ListenAddress = '127.0.0.1',
    [int] $Port = 8765,
    [string] $DataDirectory,
    [string] $Certificate,
    [string] $PrivateKey,
    [switch] $LocalTlsProxy,
    [switch] $LocalPreview,
    [switch] $LocalOnly,
    [switch] $AllowHttp,
    [switch] $MailboxLogin,
    [string[]] $MailboxDomain,
    [string[]] $AdminEmail
)
$ErrorActionPreference = 'Stop'
$AppRoot = Split-Path -Parent $PSScriptRoot
$Runtime = Join-Path $AppRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $Runtime)) { throw 'Run the setup commands in README.md first.' }
$LaunchArgs = @('-m','markush')
if ($DataDirectory) { $LaunchArgs += @('--data',$DataDirectory) }
$LaunchArgs += @('serve','--host',$ListenAddress,'--port',$Port)
if ($Certificate -or $PrivateKey) { $LaunchArgs += @('--tls-cert',$Certificate,'--tls-key',$PrivateKey) }
if ($LocalTlsProxy) { $LaunchArgs += '--behind-local-tls-proxy' }
if ($LocalPreview) { $LaunchArgs += '--local-preview' }
if ($LocalOnly) { $LaunchArgs += '--local-only' }
$SkipModelKeys = $LocalOnly -or ($env:MARKUSH_LOCAL_ONLY -and $env:MARKUSH_LOCAL_ONLY.Trim() -notin @('0','off','no','false'))
if ($AllowHttp) { $LaunchArgs += '--allow-http-network' }
if ($MailboxLogin) { $LaunchArgs += '--mailbox-login' }
foreach ($domain in $MailboxDomain) { $LaunchArgs += @('--mailbox-domain', $domain) }
foreach ($address in $AdminEmail) { $LaunchArgs += @('--admin-email', $address) }
$OriginalDeepSeekKey = $env:DEEPSEEK_API_KEY
$OriginalWorkBuddyKey = $env:WORKBUDDY_API_KEY
$OriginalLayering = $env:MARKUSH_ENABLE_LAYERING
# Preserve explicit overrides. Only the local account service opts in by default.
$WorkspaceDefaults = @{
    MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES = '1'
    MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS = '1'
    MARKUSH_WORKSPACE_AGENT_MERGE = '0'
    MARKUSH_WORKSPACE_AGENT_EXAMPLES = '0'
}
$Defaulted = @()
$LocalAccounts = $ListenAddress -eq '127.0.0.1' -and $Port -eq 8765 -and !$LocalPreview -and !$LocalTlsProxy -and !$MailboxLogin -and !$Certificate -and !$SkipModelKeys
Push-Location -LiteralPath $AppRoot
try {
    if (!$OriginalLayering) {
        $env:MARKUSH_ENABLE_LAYERING = 'admin'
    }
    if (!$SkipModelKeys -and !$OriginalWorkBuddyKey) {
        $WorkBuddyKeyPath = Join-Path $env:LOCALAPPDATA 'MarkushLab\workbuddy-api.clixml'
        if (Test-Path -LiteralPath $WorkBuddyKeyPath -PathType Leaf) {
            try {
                $WorkBuddyKey = Import-Clixml -LiteralPath $WorkBuddyKeyPath
                if ($WorkBuddyKey -is [System.Security.SecureString]) {
                    $env:WORKBUDDY_API_KEY = [System.Net.NetworkCredential]::new('', $WorkBuddyKey).Password
                }
            } catch {
                Write-Warning 'WorkBuddy API is unavailable. Check the saved credential for this Windows account.'
            }
        }
    }
    if (!$SkipModelKeys -and ($LocalPreview -or ($MailboxLogin -and $ListenAddress -eq '127.0.0.1')) -and !$OriginalDeepSeekKey) {
        $DeepSeekKeyPath = Join-Path $env:LOCALAPPDATA 'MarkushLab\deepseek-dev.clixml'
        if (Test-Path -LiteralPath $DeepSeekKeyPath -PathType Leaf) {
            try {
                $DeepSeekKey = Import-Clixml -LiteralPath $DeepSeekKeyPath
                if ($DeepSeekKey -is [System.Security.SecureString]) {
                    $env:DEEPSEEK_API_KEY = [System.Net.NetworkCredential]::new('', $DeepSeekKey).Password
                }
            } catch {
                Write-Warning 'DeepSeek Flash is unavailable. Check the saved credential for this Windows account.'
            }
        }
    }
    if ($LocalAccounts) {
        foreach ($name in $WorkspaceDefaults.Keys) {
            if ($null -eq [Environment]::GetEnvironmentVariable($name, 'Process')) {
                [Environment]::SetEnvironmentVariable($name, $WorkspaceDefaults[$name], 'Process')
                $Defaulted += $name
            }
        }
    }
    & $Runtime @LaunchArgs
    exit $LASTEXITCODE
} finally {
    foreach ($name in $Defaulted) {
        [Environment]::SetEnvironmentVariable($name, $null, 'Process')
    }
    $env:DEEPSEEK_API_KEY = $OriginalDeepSeekKey
    $env:WORKBUDDY_API_KEY = $OriginalWorkBuddyKey
    $env:MARKUSH_ENABLE_LAYERING = $OriginalLayering
    Pop-Location
}


# Use exactly the same process-scoped settings for the normal and versioned launchers.
function Invoke-MarkushWorkspaceRuntime {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][scriptblock]$Action,
        [switch]$LocalAccounts,
        [switch]$LocalOnly
    )
    $disabled = $LocalOnly -or ($env:MARKUSH_LOCAL_ONLY -and $env:MARKUSH_LOCAL_ONLY.Trim() -notin @('0','off','no','false'))
    $defaults = [ordered]@{
        MARKUSH_WORKSPACE_AGENT_REPRESENTATIVES = '1'
        MARKUSH_WORKSPACE_AGENT_ASSIGNMENTS = '1'
        MARKUSH_WORKSPACE_AGENT_MERGE = '0'
        MARKUSH_WORKSPACE_AGENT_EXAMPLES = '0'
    }
    $added = @()
    $saved = $null
    $previousKey = $env:WORKBUDDY_API_KEY
    $previousLayering = $env:MARKUSH_ENABLE_LAYERING
    try {
        if (!$previousLayering) { $env:MARKUSH_ENABLE_LAYERING = 'admin' }
        if (!$disabled -and [string]::IsNullOrWhiteSpace($previousKey) -and
                [string]::IsNullOrWhiteSpace($env:WORKBUDDY_API_KEYS) -and $env:LOCALAPPDATA) {
            $credentialPath = Join-Path $env:LOCALAPPDATA 'MarkushLab\workbuddy-api.clixml'
            if (Test-Path -LiteralPath $credentialPath -PathType Leaf) {
                try {
                    $saved = Import-Clixml -LiteralPath $credentialPath -ErrorAction Stop
                    if ($saved -isnot [System.Security.SecureString] -or !$saved.Length) {
                        throw 'Invalid WorkBuddy credential format.'
                    }
                    $env:WORKBUDDY_API_KEY = [System.Net.NetworkCredential]::new('', $saved).Password
                } catch {
                    Write-Warning 'Could not load the saved WorkBuddy credential for this Windows account.'
                }
            }
        }
        if ($LocalAccounts -and !$disabled) {
            foreach ($name in $defaults.Keys) {
                if ($null -eq [Environment]::GetEnvironmentVariable($name, 'Process')) {
                    [Environment]::SetEnvironmentVariable($name, $defaults[$name], 'Process')
                    $added += $name
                }
            }
        }
        & $Action
    } finally {
        foreach ($name in $added) {
            Remove-Item -LiteralPath ("Env:" + $name) -ErrorAction SilentlyContinue
        }
        $env:WORKBUDDY_API_KEY = $previousKey
        $env:MARKUSH_ENABLE_LAYERING = $previousLayering
        if ($saved -is [System.Security.SecureString]) { $saved.Dispose() }
    }
}

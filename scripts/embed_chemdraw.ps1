param(
    [Parameter(Mandatory = $true)][string] $Directory,
    [ValidateSet('ChemDraw.Application','ChemDraw_x64.Application')][string] $ChemDrawApplication = 'ChemDraw.Application'
)

$ErrorActionPreference = 'Stop'
$folder = (Resolve-Path -LiteralPath $Directory).Path
$items = @(Get-Content -LiteralPath (Join-Path $folder 'figures.json') -Raw | ConvertFrom-Json)
$wordWasOpen = [bool](Get-Process -Name WINWORD -ErrorAction SilentlyContinue)
$word = $null
$document = $null
$chemDraw = $null
$missing = [Type]::Missing
$displayAlerts = $null
$automationSecurity = $null

try {
    $chemDraw = New-Object -ComObject $ChemDrawApplication
    foreach ($item in $items) {
        $source = Join-Path $folder $item.source
        $cdx = [IO.Path]::ChangeExtension($source, '.cdx')
        $figure = $chemDraw.Documents.Open($source)
        if ($null -eq $figure) { throw 'ChemDraw could not open a structure.' }
        try { $figure.SaveAs($cdx) } finally { $figure.Close() }
        $bytes = [IO.File]::ReadAllBytes($cdx)
        if ($bytes.Length -lt 8 -or [Text.Encoding]::ASCII.GetString($bytes, 0, 8) -ne 'VjCD0100') {
            throw 'ChemDraw did not produce a valid CDX file.'
        }
    }

    $word = New-Object -ComObject Word.Application
    $displayAlerts = $word.DisplayAlerts
    $automationSecurity = $word.AutomationSecurity
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $document = $word.Documents.Open((Join-Path $folder 'draft.docx'), $false, $false, $false)
    foreach ($item in $items) {
        $range = $document.Content
        $find = $range.Find
        $find.ClearFormatting()
        $find.Text = $item.marker
        $find.Wrap = 0
        $find.MatchWildcards = $false
        if (!$find.Execute()) { throw 'The document is missing a structure location.' }
        $position = $range.Start
        [void]$range.Delete()
        $anchor = $document.Range($position, $position)
        $cdx = [IO.Path]::ChangeExtension((Join-Path $folder $item.source), '.cdx')
        if ($cdx -match '[^\x00-\x7F]') {
            $filesystem = New-Object -ComObject Scripting.FileSystemObject
            $cdx = $filesystem.GetFile($cdx).ShortPath
        }
        $ole = $document.InlineShapes.AddOLEObject($missing, $cdx, $false, $false, $missing, $missing, $missing, $anchor)
        $ole.LockAspectRatio = -1
        $maxWidth = 72 * $item.width
        $maxHeight = 72 * $item.height
        if ($ole.Width -gt $maxWidth) { $ole.Width = $maxWidth }
        if ($ole.Height -gt $maxHeight) { $ole.Height = $maxHeight }
    }
    $document.SaveAs2((Join-Path $folder 'editable.docx'), 16)
} finally {
    if ($document) { $document.Close(0) }
    if ($word) {
        if ($null -ne $displayAlerts) { $word.DisplayAlerts = $displayAlerts }
        if ($null -ne $automationSecurity) { $word.AutomationSecurity = $automationSecurity }
        if (!$wordWasOpen -and $word.Documents.Count -eq 0) { $word.Quit(0) }
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($word)
    }
    if ($chemDraw) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($chemDraw) }
}

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataReader,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfPageRenderOptions,Windows.Data.Pdf,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapEncoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime] | Out-Null

$methods = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 }
$asTask = $methods | Where-Object { $_.IsGenericMethod -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }
$asAction = $methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' }

function Wait-Operation($operation, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
    $task.GetAwaiter().GetResult()
}

$request = [Console]::ReadLine() | ConvertFrom-Json
$engines = @{}
if (!$request.render) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if (!$engine) { exit 3 }
}
$fileStream = [System.IO.File]::OpenRead($request.path)
$randomStream = $null
try {
$randomStream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fileStream)
$pdf = Wait-Operation ([Windows.Data.Pdf.PdfDocument]::LoadFromStreamAsync($randomStream)) ([Windows.Data.Pdf.PdfDocument])

foreach ($number in $request.pages) {
    $page = $null
    $stream = $null
    $bitmap = $null
    $reader = $null
    $result = @{ page = $number; text = ''; failed = $false }
    try {
        $pageEngine = $engine
        if (!$request.render -and $request.languages -and ($entry = $request.languages.PSObject.Properties[[string]$number])) {
            $language = [string]$entry.Value
            if (!$engines.ContainsKey($language)) {
                $engines[$language] = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage(
                    [Windows.Globalization.Language]::new($language))
            }
            $pageEngine = $engines[$language]
            if (!$pageEngine) {
                $result.failed = $true
                [Console]::WriteLine(($result | ConvertTo-Json -Compress))
                continue
            }
        }
        $page = $pdf.GetPage($number - 1)
        $options = [Windows.Data.Pdf.PdfPageRenderOptions]::new()
        # Bound memory use even for oversized source pages.
        $edge = if ($request.render) { 2000 } else { 2600 }
        if ($request.render -and $request.long_edge) { $edge = [Math]::Min(3200, [Math]::Max(1200, [int]$request.long_edge)) }
        $scale = $edge / [Math]::Max($page.Size.Width, $page.Size.Height)
        $options.DestinationWidth = [uint32][Math]::Max(1, [Math]::Round($page.Size.Width * $scale))
        $options.DestinationHeight = [uint32][Math]::Max(1, [Math]::Round($page.Size.Height * $scale))
        if ($request.render) { $options.BitmapEncoderId = [Windows.Graphics.Imaging.BitmapEncoder]::PngEncoderId }
        $stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
        $task = $asAction.Invoke($null, @($page.RenderToStreamAsync($stream, $options)))
        [void]$task.GetAwaiter().GetResult()
        $stream.Seek(0)
        if ($request.render) {
            $reader = [Windows.Storage.Streams.DataReader]::new($stream.GetInputStreamAt(0))
            $count = Wait-Operation ($reader.LoadAsync([uint32]$stream.Size)) ([uint32])
            $bytes = New-Object byte[] $count
            $reader.ReadBytes($bytes)
            $result.png = [Convert]::ToBase64String($bytes)
            [Console]::WriteLine(($result | ConvertTo-Json -Compress))
            continue
        }
        $decoder = Wait-Operation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Wait-Operation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $ocr = Wait-Operation ($pageEngine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $result.language = $pageEngine.RecognizerLanguage.LanguageTag
        $result.text = ($ocr.Lines | ForEach-Object Text) -join "`n"
    } catch {
        $result.failed = $true
    } finally {
        if ($bitmap) { $bitmap.Dispose() }
        if ($reader) { $reader.Dispose() }
        if ($stream) { $stream.Dispose() }
        if ($page) { $page.Dispose() }
    }
    [Console]::WriteLine(($result | ConvertTo-Json -Compress))
}
} finally {
    if ($randomStream) { $randomStream.Dispose() }
    if ($fileStream) { $fileStream.Dispose() }
}

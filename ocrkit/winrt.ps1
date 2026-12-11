# Windows built-in OCR (Windows.Media.Ocr) and PDF page rendering (Windows.Data.Pdf) for ocrkit.
# Run by ocrkit through Windows PowerShell 5.1 with -EncodedCommand; ocrkit puts a line
#   $P = @{ Mode = '...'; ... }
# in front of this text. The result is written as UTF-8 JSON to $P.Out. Nothing is sent anywhere.
$ErrorActionPreference = 'Stop'
$result = [ordered]@{ ok = $false; mode = $P.Mode }
try {
    $result.language_mode = $ExecutionContext.SessionState.LanguageMode.ToString()
    $result.ps_version = $PSVersionTable.PSVersion.ToString()
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTaskOp = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    $asTaskAct = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]
    function Await($op, [Type]$type) {
        $t = $asTaskOp.MakeGenericMethod($type).Invoke($null, @($op))
        $t.Wait(-1) | Out-Null
        $t.Result
    }
    function AwaitAction($act) {
        $t = $asTaskAct.Invoke($null, @($act))
        $t.Wait(-1) | Out-Null
    }
    [void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
    [void][Windows.Storage.StorageFolder, Windows.Storage, ContentType = WindowsRuntime]
    [void][Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
    [void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
    [void][Windows.Graphics.Imaging.BitmapEncoder, Windows.Graphics, ContentType = WindowsRuntime]
    [void][Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime]
    [void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
    [void][Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]

    if ($P.Mode -eq 'check') {
        $result.ocr_languages = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
        $result.max_image_dimension = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension
        try {
            [void][Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]
            $result.pdf_renderer = $true
        } catch { $result.pdf_renderer = $false; $result.pdf_renderer_error = $_.Exception.Message }
        $result.ok = $true
    }
    elseif ($P.Mode -eq 'ocr') {
        $lang = [Windows.Globalization.Language]::new($P.Lang)
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
        if ($null -eq $engine) { throw "OCR language not installed: $($P.Lang)" }
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($P.Image)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $w = [int]$decoder.PixelWidth; $h = [int]$decoder.PixelHeight
        $max = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension
        $scale = 1.0
        if ($w -gt $max -or $h -gt $max) { $scale = [Math]::Min($max / $w, $max / $h) }
        if ($scale -lt 1.0) {
            $tf = New-Object Windows.Graphics.Imaging.BitmapTransform
            $tf.ScaledWidth = [uint32][Math]::Floor($w * $scale)
            $tf.ScaledHeight = [uint32][Math]::Floor($h * $scale)
            $tf.InterpolationMode = [Windows.Graphics.Imaging.BitmapInterpolationMode]::Fant
            $bmp = Await ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
                [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied, $tf,
                [Windows.Graphics.Imaging.ExifOrientationMode]::IgnoreExifOrientation,
                [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)) ([Windows.Graphics.Imaging.SoftwareBitmap])
        } else {
            $bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        }
        $ocr = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $lines = @()
        foreach ($ln in $ocr.Lines) {
            $words = @()
            foreach ($wd in $ln.Words) {
                $r = $wd.BoundingRect
                $words += [ordered]@{ text = $wd.Text; x = $r.X / $scale; y = $r.Y / $scale; w = $r.Width / $scale; h = $r.Height / $scale }
            }
            $lines += [ordered]@{ text = $ln.Text; words = $words }
        }
        $result.lines = $lines
        $result.width = $w; $result.height = $h; $result.scale = $scale
        $result.text_angle = $ocr.TextAngle
        $result.language = $engine.RecognizerLanguage.LanguageTag
        $stream.Dispose()
        $result.ok = $true
    }
    elseif ($P.Mode -eq 'render') {
        [void][Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]
        [void][Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType = WindowsRuntime]
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($P.Pdf)) ([Windows.Storage.StorageFile])
        $doc = Await ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
        $page = $doc.GetPage([uint32]($P.Page - 1))
        $size = $page.Size   # DIP, 96 per inch
        $opt = New-Object Windows.Data.Pdf.PdfPageRenderOptions
        $opt.DestinationWidth = [uint32][Math]::Round($size.Width * $P.Dpi / 96.0)
        $opt.DestinationHeight = [uint32][Math]::Round($size.Height * $P.Dpi / 96.0)
        $opt.BitmapEncoderId = [Windows.Graphics.Imaging.BitmapEncoder]::PngEncoderId
        $folder = Await ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($P.OutDir)) ([Windows.Storage.StorageFolder])
        $outFile = Await ($folder.CreateFileAsync($P.OutName, [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])
        $os = Await ($outFile.OpenAsync([Windows.Storage.FileAccessMode]::ReadWrite)) ([Windows.Storage.Streams.IRandomAccessStream])
        AwaitAction ($page.RenderToStreamAsync($os, $opt))
        $os.Dispose(); $page.Dispose()
        $result.page_size_dip = @($size.Width, $size.Height)
        $result.requested_pixels = @($opt.DestinationWidth, $opt.DestinationHeight)
        $result.path = Join-Path $P.OutDir $P.OutName
        $result.ok = $true
    }
    else { throw "unknown mode $($P.Mode)" }
}
catch {
    $result.error = $_.Exception.GetType().FullName + ': ' + $_.Exception.Message
}
$json = $result | ConvertTo-Json -Depth 8 -Compress
[System.IO.File]::WriteAllText($P.Out, $json, (New-Object System.Text.UTF8Encoding($false)))

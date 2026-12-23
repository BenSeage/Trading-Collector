$ErrorActionPreference='Stop'
$csc=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) {
    $csc=Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe'
}
$refs=@('System.Windows.Forms.dll','System.Drawing.dll','System.Net.Http.dll','System.Web.Extensions.dll') | ForEach-Object { '/reference:'+$_ }
$sources=@((Join-Path $PSScriptRoot 'CollectorTray.cs'),(Join-Path $PSScriptRoot 'TrayStatus.cs'))
& $csc /nologo /optimize+ /target:winexe ("/out:"+(Join-Path $PSScriptRoot 'CollectorTray.exe')) @refs @sources
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Output '行情收集系統匣已建置。'


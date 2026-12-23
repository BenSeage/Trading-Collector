param([switch]$Native)
$ErrorActionPreference='Stop'
$csc=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) {
    $csc=Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe'
}
$root=Split-Path $PSScriptRoot -Parent
$refs=@('System.Windows.Forms.dll','System.Drawing.dll','System.Net.Http.dll','System.Web.Extensions.dll') | ForEach-Object { '/reference:'+$_ }
$binary=Join-Path $PSScriptRoot 'TrayTests.exe'
& $csc /nologo /optimize+ /target:exe /main:TrayTests ("/out:"+$binary) @refs (Join-Path $root 'CollectorTray.cs') (Join-Path $root 'TrayStatus.cs') (Join-Path $PSScriptRoot 'TrayTests.cs')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $binary
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($Native) {
    & $binary --native
    exit $LASTEXITCODE
}

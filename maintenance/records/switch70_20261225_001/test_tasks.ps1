# Fixture only. A folder object in memory replaces Task Scheduler. COM is used to parse definitions, never to register.
param([string]$BindingPath, [string]$Direction, [string]$Store, [string]$Break = '')
. (Join-Path $PSScriptRoot 'tasks.ps1')
$service = New-Object -ComObject Schedule.Service
$service.Connect()
$folder = [pscustomobject]@{Store=$Store;Service=$service;Break=$Break;Calls=0}
$folder | Add-Member ScriptMethod GetTask {
    param($name)
    $xml = [IO.File]::ReadAllText((Join-Path $this.Store ($name + '.xml')))
    $definition = $this.Service.NewTask(0)
    $definition.XmlText = $xml
    $task = [pscustomobject]@{Name=$name;Xml=$xml;Definition=$definition;Enabled=$true;Busy=($this.Break -eq ('busy:' + $name))}
    $task | Add-Member ScriptMethod GetInstances { param($flags) if ($this.Busy) { ,@('running') } else { ,@() } }
    $task
}
$folder | Add-Member ScriptMethod RegisterTaskDefinition {
    param($name, $definition, $flags, $user, $password, $logon, $sddl)
    if ($flags -notin 1,4 -or ($logon -eq 1) -ne [bool]$password) { throw 'fixture_registration_arguments' }
    if ($flags -eq 1) { return }
    $this.Calls++
    if ($this.Break -eq ('fail:' + $this.Calls)) { throw 'fixture_register_failed' }
    [IO.File]::WriteAllText((Join-Path $this.Store ($name + '.xml')), $definition.XmlText, [Text.Encoding]::Unicode)
}
try {
    $binding = Read-Json $BindingPath
    $run = Join-Path (Split-Path -Parent $BindingPath) 'run'
    $secret = New-Object Security.SecureString
    'fixture'.ToCharArray() | ForEach-Object { $secret.AppendChar($_) }
    Test-Tasks $folder $binding $Direction 'fixture' $secret $run
    Wait-Release $binding $Direction $run 2
    Set-Tasks $folder $binding $Direction 'fixture' $secret $run
    Write-Output 'BOUND'
} catch { Write-Output ('FAILED ' + $_.Exception.Message); exit 2 }

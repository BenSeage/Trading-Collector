# Task binding functions. They change only the action arguments and never start a task.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Read-Json([string]$Path) { Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json }

function Write-Json([string]$Path, $Value) {
    [IO.File]::WriteAllText($Path, ($Value | ConvertTo-Json -Depth 8), (New-Object Text.UTF8Encoding($false)))
}

function Get-TextSha([string]$Text) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text)))).Replace('-','').ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function Get-Preserved([string]$Xml) {
    # Everything except the action must survive the update.
    # The Start task has an empty Triggers element, so select nodes instead of properties.
    $root = ([xml]$Xml).DocumentElement
    -join ('Triggers','Settings','Principals' | ForEach-Object { $root.SelectSingleNode("*[local-name()='$_']").OuterXml })
}

function Get-TaskEdits($Folder, $Binding, [string]$Direction) {
    foreach ($item in $Binding.tasks) {
        $from, $to = if ($Direction -eq 'forward') { $item.from, $item.to } else { $item.to, $item.from }
        $task = $Folder.GetTask($item.name)
        $definition = $task.Definition
        $action = $definition.Actions.Item(1)
        $logon = $definition.Principal.LogonType
        if (-not $task.Enabled -or $definition.Actions.Count -ne 1 -or $action.Type -ne 0 -or
            $action.Path -ine $Binding.python -or $logon -notin 1,3 -or $definition.Principal.RunLevel -ne 0 -or
            $action.Arguments -cnotin $from,$to) { throw ('task_changed:' + $item.name) }
        if ($Direction -eq 'forward' -and $action.Arguments -ceq $from -and (Get-TextSha $task.Xml) -cne $item.xml_sha256) {
            throw ('task_changed:' + $item.name)
        }
        $preserved = Get-Preserved $definition.XmlText
        $xml = $task.Xml
        $done = $action.Arguments -ceq $to
        $action.Arguments = $to
        [pscustomobject]@{Name=$item.name;Definition=$definition;Expected=$to;Logon=$logon;Preserved=$preserved;Xml=$xml;Done=$done}
    }
}

function Register-Edit($Folder, $Edit, [string]$Account, [Security.SecureString]$Password, [int]$Flags) {
    if ($Edit.Logon -eq 3) {
        $null = $Folder.RegisterTaskDefinition($Edit.Name, $Edit.Definition, $Flags, $Edit.Definition.Principal.UserId, $null, 3, $null)
        return
    }
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Password)
    try {
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
        $null = $Folder.RegisterTaskDefinition($Edit.Name, $Edit.Definition, $Flags, $Account, $plain, 1, $null)
    } finally {
        $plain = $null
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    }
}

function Test-Tasks($Folder, $Binding, [string]$Direction, [string]$Account, $Password, [string]$Run) {
    # TASK_VALIDATE_ONLY = 1. Nothing is registered.
    foreach ($edit in Get-TaskEdits $Folder $Binding $Direction) { Register-Edit $Folder $edit $Account $Password 1 }
    Write-Json (Join-Path $Run 'WINDOWS_READY.json') @{at=[DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffzzz');direction=$Direction;pid=$PID;tasks=@($Binding.tasks).Count}
}

function Set-Tasks($Folder, $Binding, [string]$Direction, [string]$Account, $Password, [string]$Run) {
    # A rerun skips tasks that already name the requested release.
    $saved = Join-Path $Run ('task-xml-' + $Direction)
    $null = New-Item -ItemType Directory -Force -Path $saved
    $result = @()
    foreach ($edit in @(Get-TaskEdits $Folder $Binding $Direction)) {
        if (-not $edit.Done) {
            # Recovery fires every minute and exits by itself while the hold exists.
            if ($edit.Name -cne 'IMDC Collector Recovery' -and $Folder.GetTask($edit.Name).GetInstances(0).Count) { throw ('task_running:' + $edit.Name) }
            [IO.File]::WriteAllText((Join-Path $saved ($edit.Name + '.xml')), $edit.Xml, [Text.Encoding]::Unicode)
            Register-Edit $Folder $edit $Account $Password 4
        }
        $task = $Folder.GetTask($edit.Name)
        $definition = $task.Definition
        if (-not $task.Enabled -or $definition.Actions.Count -ne 1 -or $definition.Actions.Item(1).Arguments -cne $edit.Expected -or
            (Get-Preserved $definition.XmlText) -cne $edit.Preserved) { throw ('task_readback_failed:' + $edit.Name) }
        $result += @{name=$edit.Name;arguments=$edit.Expected;xml_sha256=(Get-TextSha $task.Xml)}
    }
    Write-Json (Join-Path $Run ('TASKS_' + $Direction.ToUpperInvariant() + '.json')) @{at=[DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffzzz');tasks=$result}
}

function Wait-Release($Binding, [string]$Direction, [string]$Run, [int]$Minutes) {
    # Do not touch a task before the files and the registry name the same release.
    $gate = Join-Path $Run $(if ($Direction -eq 'forward') { 'INSTALLED.json' } else { 'ROLLED_BACK.json' })
    $side = if ($Direction -eq 'forward') { $Binding.to } else { $Binding.from }
    $deadline = [DateTime]::UtcNow.AddMinutes($Minutes)
    while (-not (Test-Path -LiteralPath $gate)) {
        if ([DateTime]::UtcNow -ge $deadline) { throw 'release_not_ready_in_time' }
        Start-Sleep -Seconds 1
    }
    $registry = Read-Json (Join-Path $Binding.workspace 'tools\collector-operations\collector-current.json')
    if ($registry.source_sha256 -cne $side.source_sha256) { throw 'registry_not_on_expected_release' }
}

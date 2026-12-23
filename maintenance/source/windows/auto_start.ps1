param(
    [ValidateSet('enable','disable','status','request-background')][string]$Action='status',
    [string]$RequestId=''
)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$bootName='IMDC Collector Boot'
$manualName='IMDC Collector Start'
$recoveryName='IMDC Collector Recovery'

function Test-TaskDuration([AllowNull()][string]$Value, [TimeSpan]$Expected) {
    if ($Value -cnotmatch '^P(?=[0-9T])(?:[0-9]+D)?(?:T(?=[0-9])(?:[0-9]+H)?(?:[0-9]+M)?(?:[0-9]+(?:\.[0-9]{1,7})?S)?)?$') { return $false }
    try { return [Xml.XmlConvert]::ToTimeSpan($Value) -eq $Expected } catch { return $false }
}

function Fail-Operation([string]$Message) {
    throw ('【操作提示】'+$Message)
}

function Get-CollectorExec($Registry, [string]$RegistryPath, [bool]$Boot) {
    $name=if($Boot){'boot_collector.py'}else{'manual_background.py'}
    $entry=Join-Path $Registry.collector_root ('windows\'+$name)
    if(-not (Test-Path -LiteralPath $entry -PathType Leaf)){
        Fail-Operation '正式啟動程式不存在。請先完成核准版本的安裝。'
    }
    $arguments='-X utf8 "'+$entry+'" --registry "'+$RegistryPath+'"'
    if(-not $Boot){$arguments+=' --request-id "$(Arg0)"'}
    return [pscustomobject]@{Path=$Registry.python_executable;Arguments=$arguments;Directory=$Registry.workspace}
}

function New-CollectorDefinition($Scheduler, $Exec, [string]$Account, [bool]$Boot, [bool]$Recovery=$false) {
    $definition=$Scheduler.NewTask(0)
    $definition.RegistrationInfo.Description=if($Boot){'行情收集器開機自動啟動，每次開機最多一次。'}elseif($Recovery){'行情收集器安全關閉後的限量背景恢復。'}else{'行情收集器的非互動式按需啟動，須提供本次手動要求。'}
    $definition.Principal.UserId=$Account
    $definition.Principal.LogonType=1 # TASK_LOGON_PASSWORD
    $definition.Principal.RunLevel=0
    if($Boot){
        $trigger=$definition.Triggers.Create(8) # TASK_TRIGGER_BOOT
        $trigger.Delay='PT60S';$trigger.Enabled=$true
    }
    if($Recovery){
        $trigger=$definition.Triggers.Create(2) # TASK_TRIGGER_DAILY
        $trigger.StartBoundary=(Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')
        $trigger.DaysInterval=1
        $trigger.Repetition.Interval='PT1M'
        $trigger.Repetition.Duration='P1D'
        $trigger.Repetition.StopAtDurationEnd=$false
        $trigger.Enabled=$true
    }
    $command=$definition.Actions.Create(0)
    $command.Path=$Exec.Path
    $command.Arguments=$Exec.Arguments
    $command.WorkingDirectory=$Exec.Directory
    $settings=$definition.Settings
    $settings.AllowDemandStart=(-not ($Boot -or $Recovery))
    $settings.MultipleInstances=2 # TASK_INSTANCES_IGNORE_NEW
    $settings.DisallowStartIfOnBatteries=$false
    $settings.StopIfGoingOnBatteries=$false
    $settings.AllowHardTerminate=$false
    $settings.ExecutionTimeLimit='PT0S'
    $settings.RestartCount=0
    $settings.StartWhenAvailable=$false
    $settings.Enabled=$true
    return $definition
}

function Assert-CollectorDefinition($Task, $Exec, [string]$PrincipalSid, [string]$Kind='Manual') {
    $definition=$Task.Definition
    $principal=$definition.Principal
    $registeredName=$principal.UserId
    $registeredSid=if($registeredName -match '^S-1-'){
        $registeredName
    }else{
        ([Security.Principal.NTAccount]::new($registeredName)).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $settings=$definition.Settings
    $expectedTriggers=if($Kind -eq 'Manual'){0}else{1}
    if($definition.Triggers.Count -ne $expectedTriggers -or $definition.Actions.Count -ne 1 -or
        $principal.LogonType -ne 1 -or $principal.RunLevel -ne 0 -or $registeredSid -ne $PrincipalSid -or
        -not $Task.Enabled -or $settings.AllowDemandStart -ne ($Kind -eq 'Manual') -or $settings.MultipleInstances -ne 2 -or
        $settings.RestartCount -ne 0 -or $settings.StartWhenAvailable -or $settings.AllowHardTerminate -or
        -not (Test-TaskDuration $settings.ExecutionTimeLimit ([TimeSpan]::Zero))){
        Fail-Operation '背景任務的帳戶、觸發條件或重試設定與正式政策不符。'
    }
    if($expectedTriggers){
        $trigger=$definition.Triggers.Item(1)
        if(-not $trigger.Enabled){Fail-Operation '正式觸發條件未啟用。'}
        if($Kind -eq 'Boot' -and ($trigger.Type -ne 8 -or -not (Test-TaskDuration $trigger.Delay ([TimeSpan]::FromMinutes(1))))){
            Fail-Operation '開機延遲與政策不符。'
        }
        if($Kind -eq 'Recovery' -and ($trigger.Type -ne 2 -or $trigger.DaysInterval -ne 1 -or
            -not (Test-TaskDuration $trigger.Repetition.Interval ([TimeSpan]::FromMinutes(1))) -or
            -not (Test-TaskDuration $trigger.Repetition.Duration ([TimeSpan]::FromDays(1))) -or $trigger.Repetition.StopAtDurationEnd)){
            Fail-Operation '自動恢復週期與政策不符。'
        }
    }
    $command=$definition.Actions.Item(1)
    if($command.Type -ne 0 -or [IO.Path]::GetFullPath($command.Path) -ne [IO.Path]::GetFullPath($Exec.Path) -or $command.Arguments -cne $Exec.Arguments -or
        [IO.Path]::GetFullPath($command.WorkingDirectory) -ne [IO.Path]::GetFullPath($Exec.Directory)){
        Fail-Operation '手動背景任務未綁定目前正式來源。'
    }
}

function Assert-ManualDefinition($Task,$Exec,[string]$PrincipalSid) {
    Assert-CollectorDefinition $Task $Exec $PrincipalSid 'Manual'
}

function Show-RegisteredTask($Folder, [string]$Name, $States) {
    try {
        $task=$Folder.GetTask($Name)
    } catch {
        Write-Output ('未取得任務：'+$Name)
        return
    }
    $state=$States.PSObject.Properties[[string]$task.State]
    [pscustomobject]@{
        '任務名稱'=$task.Name
        '狀態'=if($state){$state.Value}else{'狀態未知'}
        '是否啟用'=if($task.Enabled){'已啟用'}else{'已停用'}
        '自動觸發數'=$task.Definition.Triggers.Count
        '按需啟動'=if($task.Definition.Settings.AllowDemandStart){'允許'}else{'停用'}
        '最後執行時間'=$task.LastRunTime
        '最後執行結果代碼'=$task.LastTaskResult
    } | Format-List
}

try {
    $registryPath=Join-Path $PSScriptRoot 'collector-current.json'
    $registry=Get-Content -LiteralPath $registryPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $scheduler=New-Object -ComObject 'Schedule.Service'
    $scheduler.Connect()
    $folder=$scheduler.GetFolder('\')
    if($Action -eq 'status'){
        $languagePath=Join-Path $registry.collector_root 'dashboard\src\zh-TW.json'
        $states=(Get-Content -LiteralPath $languagePath -Raw -Encoding UTF8 | ConvertFrom-Json).windowsTaskStates
        Show-RegisteredTask $folder $bootName $states
        Show-RegisteredTask $folder $manualName $states
        Show-RegisteredTask $folder $recoveryName $states
        exit 0
    }
    if($Action -eq 'disable'){
        $folder.GetTask($bootName).Enabled=$false
        try {$folder.GetTask($recoveryName).Enabled=$false} catch {}
        Write-Output '已停用日後的開機與自動恢復觸發。手動背景入口仍可使用。'
        exit 0
    }

    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    $manualExec=Get-CollectorExec $registry $registryPath $false
    if($Action -eq 'request-background'){
        if($RequestId -cnotmatch '^[a-f0-9]{32}$'){
            Fail-Operation '手動背景要求的識別碼無效。'
        }
        $task=$folder.GetTask($manualName)
        Assert-ManualDefinition $task $manualExec $identity.User.Value
        if($task.State -ne 3){Fail-Operation '手動背景任務尚未就緒。'}
        $null=$task.Run([string[]]@($RequestId))
        Write-Output '工作排程已收到要求，收集狀態仍須核對。'
        exit 0
    }

    $bootExec=Get-CollectorExec $registry $registryPath $true
    $bootEntry=Join-Path $registry.collector_root 'windows\boot_collector.py'
    & $registry.python_executable -X utf8 $bootEntry --registry $registryPath --check-only
    if($LASTEXITCODE -ne 0){Fail-Operation '開機啟動政策預檢受阻。'}
    if(-not ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){
        Fail-Operation '登錄開機與背景任務需要以系統管理員身分執行。'
    }
    $config=Get-Content -LiteralPath $registry.config -Raw -Encoding UTF8 | ConvertFrom-Json
    $policy=Get-Content -LiteralPath $config.long_term_policy_path -Raw -Encoding UTF8 | ConvertFrom-Json
    $binding=$policy.ManualBackgroundStart
    if($policy.Approved -ne $true -or $policy.SourceSHA256 -ne $registry.source_sha256 -or
        $binding.TaskName -ne $manualName -or $binding.WindowsSID -ne $identity.User.Value -or
        $binding.ComputerName -ne $env:COMPUTERNAME){
        Fail-Operation '手動背景啟動尚未核准，或帳戶與電腦綁定不符。'
    }
    $account=$identity.Name
    $credentials=Get-Credential -UserName $account -Message '為目前帳戶登錄行情收集器的開機與手動背景任務。Windows 密碼只交由本機工作排程器使用。'
    if($null -eq $credentials -or $credentials.UserName -ne $account){
        Fail-Operation '請在安全視窗輸入目前 Windows 帳戶的密碼。'
    }
    $boot=New-CollectorDefinition $scheduler $bootExec $account $true
    $manual=New-CollectorDefinition $scheduler $manualExec $account $false
    $recovery=$null
    if($policy.AutomaticRecovery.Approved -eq $true -and $policy.AutomaticRecovery.SourceSHA256 -eq $registry.source_sha256){
        $entry=Join-Path $registry.collector_root 'windows\recovery_watchdog.py'
        $recoveryExec=[pscustomobject]@{Path=$registry.python_executable;Arguments=('-B -X utf8 "'+$entry+'" --registry "'+$registryPath+'"');Directory=$registry.workspace}
        $recovery=New-CollectorDefinition $scheduler $recoveryExec $account $false $true
    }
    $passwordPointer=[IntPtr]::Zero
    try {
        $passwordPointer=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($credentials.Password)
        $password=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPointer)
        $task=$folder.RegisterTaskDefinition($manualName,$manual,6,$account,$password,1,$null)
        Assert-ManualDefinition $task $manualExec $identity.User.Value
        $bootTask=$folder.RegisterTaskDefinition($bootName,$boot,6,$account,$password,1,$null)
        Assert-CollectorDefinition $bootTask $bootExec $identity.User.Value 'Boot'
        if($null -ne $recovery){
            $recoveryTask=$folder.RegisterTaskDefinition($recoveryName,$recovery,6,$account,$password,1,$null)
            Assert-CollectorDefinition $recoveryTask $recoveryExec $identity.User.Value 'Recovery'
        }
        Write-Output '已綁定並讀回核准的背景任務。未要求立即執行。'
    } finally {
        $password=$null;$credentials=$null
        if($passwordPointer -ne [IntPtr]::Zero){[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPointer)}
    }
} catch {
    $message=$_.Exception.Message
    if($message.StartsWith('【操作提示】')){
        [Console]::Error.WriteLine($message.Substring('【操作提示】'.Length))
    }else{
        [Console]::Error.WriteLine('工作排程操作失敗（代碼：'+$_.Exception.GetType().Name+'）。')
    }
    exit 1
}


# Run once in an elevated window. The Windows password stays in this process and is never written.
param([ValidateSet('forward','rollback')][string]$Direction = 'forward',
      [string]$BindingPath = (Join-Path $PSScriptRoot 'BINDING.json'))
. (Join-Path $PSScriptRoot 'tasks.ps1')
try {
    $binding = Read-Json $BindingPath
    $run = Join-Path (Split-Path -Parent $BindingPath) 'run'
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'administrator_required' }
    $approval = Read-Json (Join-Path (Split-Path -Parent $BindingPath) 'APPROVAL.json')
    $tools = @{}
    foreach ($name in 'tasks.ps1','bind_tasks.ps1','switch69.py') { $tools[$name] = (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant() }
    if ($approval.approved -ne $true -or $approval.binding -cne (Get-FileHash -LiteralPath $BindingPath -Algorithm SHA256).Hash.ToLowerInvariant() -or
        @($tools.Keys | Where-Object { $approval.tools.$_ -cne $tools[$_] }).Count) { throw 'final_approval_does_not_match_files' }
    $policy = Read-Json (Join-Path $binding.workspace ('releases\' + $binding.from.version + '\policies\AUTO_START_POLICY.json'))
    if ($policy.WindowsSID -cne $identity.User.Value -or $policy.ComputerName -ine $env:COMPUTERNAME) { throw 'windows_account_mismatch' }
    $credential = Get-Credential -UserName $identity.Name -Message '請輸入目前 Windows 帳戶的密碼，用來更新行情收集器的背景工作。密碼只留在這個視窗。'
    if ($null -eq $credential -or $credential.UserName -ne $identity.Name) { throw 'windows_password_required' }
    Add-Type -AssemblyName System.DirectoryServices.AccountManagement
    $context = New-Object DirectoryServices.AccountManagement.PrincipalContext([DirectoryServices.AccountManagement.ContextType]::Machine)
    if (-not $context.ValidateCredentials($env:USERNAME, $credential.GetNetworkCredential().Password)) { throw 'windows_password_rejected' }
    $service = New-Object -ComObject Schedule.Service
    $service.Connect()
    $folder = $service.GetFolder('\')
    Test-Tasks $folder $binding $Direction $identity.Name $credential.Password $run
    Write-Output '密碼與四項工作已核對。請保持這個視窗開啟，電腦不要登出、睡眠或重新開機。最多等待 5 小時。'
    Wait-Release $binding $Direction $run 300
    Set-Tasks $folder $binding $Direction $identity.Name $credential.Password $run
    Write-Output '四項工作已更新並讀回，可以關閉這個視窗。'
} catch {
    Write-Output ('未完成：' + $_.Exception.Message)
    exit 2
}

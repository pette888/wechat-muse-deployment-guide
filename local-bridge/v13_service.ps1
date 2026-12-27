[CmdletBinding()]
param([Parameter(Mandatory)][ValidateSet('check','install','pause','edit','resume','status')][string]$Mode)
$ErrorActionPreference='Stop'
$taskName='Muse-Alpha-Review-V13'
$homeDir='D:\MuseBridge\outputs\data\Muse-Alpha-V13-Release'
$private=Join-Path $homeDir 'private'
$flag=Join-Path $private 'disabled'
$pyDir=Join-Path $homeDir 'sdk-env\Scripts'
$py=Join-Path $pyDir 'python.exe'
$pyw=Join-Path $pyDir 'pythonw.exe'
$app=$PSScriptRoot
if((Split-Path -Parent $app) -ne $homeDir -or (Split-Path -Leaf $app) -notmatch '^app-V[0-9]+(-[a-z]+)?$'){
    throw 'Use a deployed application folder'
}
$worker=Join-Path $app 'v13_resident.py'
$arguments='-I -B -X utf8 "'+$worker+'" --run'
$me=[Security.Principal.WindowsIdentity]::GetCurrent()
function Get-ReviewTask {
    Get-ScheduledTask -TaskPath '\' -TaskName $taskName -ErrorAction SilentlyContinue
}
function Assert-ReviewTask($item){
    if(!$item -or $item.Actions.Count -ne 1 -or $item.Actions[0].Execute -ne $pyw -or
       $item.Actions[0].Arguments -ne $arguments -or $item.Actions[0].WorkingDirectory -ne $app -or
       $item.Principal.UserId -notin @($me.Name,$me.User.Value,$env:USERNAME) -or
       $item.Principal.RunLevel -ne 'Limited'){
        throw 'Unrecognized task, leaving it untouched'
    }
}
function Test-ReviewPolicy {
    & $py -I -B -X utf8 $worker --check
    if($LASTEXITCODE){throw 'Selection or device not confirmed'}
}
if($Mode -eq 'status'){
    & $py -I -B -X utf8 $worker --status
    return
}
$existing=Get-ReviewTask
if($Mode -in @('install','check')){
    if($existing){throw 'Task already present, no overwrite'}
    Test-ReviewPolicy
    if(Test-Path -LiteralPath $flag){throw 'Paused'}
    $action=New-ScheduledTaskAction -Execute $pyw -Argument $arguments -WorkingDirectory $app
    $trigger=New-ScheduledTaskTrigger -AtLogOn -User $me.Name
    $principal=New-ScheduledTaskPrincipal -UserId $me.Name -LogonType Interactive -RunLevel Limited
    $settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([timespan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
    $task=New-ScheduledTask -Action $action -Principal $principal -Trigger $trigger -Settings $settings
    Assert-ReviewTask $task
    if($Mode -eq 'check'){'TASK_DEFINITION_OK';return}
    Register-ScheduledTask -TaskName $taskName -TaskPath '\' -InputObject $task | Out-Null
    Assert-ReviewTask (Get-ReviewTask)
    Start-ScheduledTask -TaskPath '\' -TaskName $taskName
    'START_REQUESTED'
    return
}
Assert-ReviewTask $existing
if($Mode -eq 'pause'){
    if(!(Test-Path -LiteralPath $flag)){
        [IO.File]::Open($flag,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write).Dispose()
    }
    Disable-ScheduledTask -TaskName $taskName -TaskPath '\'|Out-Null
    'PAUSE_REQUESTED'
    return
}
if(!(Test-Path -LiteralPath $flag) -or $existing.State -ne 'Disabled'){throw 'Pause before editing or resuming'}
$marker=Get-Item -LiteralPath $flag -Force
if($marker.PSIsContainer -or $marker.Length -ne 0 -or ($marker.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Unexpected marker'}
$lockPath=Join-Path $private 'worker.lock'
if(Test-Path -LiteralPath $lockPath){
    [IO.File]::Open($lockPath,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::None).Dispose()
}
if($Mode -eq 'edit'){
    Start-Process -FilePath $pyw -WorkingDirectory $app -ArgumentList @('-I','-B','-X','utf8',('"'+(Join-Path $app 'v13_local.py')+'"'),'--edit') -Wait
    return
}
Test-ReviewPolicy
Enable-ScheduledTask -TaskName $taskName -TaskPath '\'|Out-Null
Remove-Item -LiteralPath $flag
Start-ScheduledTask -TaskName $taskName -TaskPath '\'
'RESUME_REQUESTED'

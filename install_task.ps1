# Runs Jarvis at every login through Task Scheduler (fully independent of any
# other app), hidden and listening for "Hey Jarvis". Undo:
#   Unregister-ScheduledTask -TaskName Jarvis -Confirm:$false
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$action = New-ScheduledTaskAction -Execute (Join-Path $root '.venv\Scripts\pythonw.exe') `
    -Argument ('"' + (Join-Path $root 'main.py') + '" --minimized') -WorkingDirectory $root
$logon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
# Also on every screen unlock: a no-op while Jarvis runs (IgnoreNew below),
# and a restart if it had stopped for any reason.
$cls = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler -ClassName MSFT_TaskSessionStateChangeTrigger
$unlock = New-CimInstance -CimClass $cls -ClientOnly
$unlock.StateChange = 8          # TASK_SESSION_UNLOCK
$unlock.UserId = "$env:USERDOMAIN\$env:USERNAME"
$unlock.Enabled = $true
$trigger = @($logon, $unlock)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName 'Jarvis' -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Jarvis voice assistant - listens for Hey Jarvis' -Force | Out-Null

# The Startup-folder shortcut would start a second copy - the task replaces it.
$old = Join-Path ([Environment]::GetFolderPath('Startup')) 'Jarvis.lnk'
if (Test-Path $old) { Remove-Item $old -Force }

Write-Host "Task registered: $([bool](Get-ScheduledTask -TaskName Jarvis -ErrorAction SilentlyContinue))  Old startup shortcut removed: $(-not (Test-Path $old))"

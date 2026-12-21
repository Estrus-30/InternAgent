# Windows PowerShell 5.1 / PowerShell 7. Preview is read-only.
[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateSet("Preview", "Install", "Status", "Remove")]
    [string] $Action = "Preview",
    [string] $Python = ""
)
$ErrorActionPreference = "Stop"
$name = "InternAgent-Discovery"
$owner = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$work = $PSScriptRoot
$description = "InternAgent discovery preview only - $work"

if ($Action -in "Status", "Remove", "Install") {
    $existing = Get-ScheduledTask -TaskPath "\" | Where-Object { $_.TaskName -eq $name }
    if ($existing -and $existing.Description -ne $description) {
        throw "Another task uses this name. Nothing was changed."
    }
    if ($Action -eq "Status") {
        if ($existing) {
            Get-ScheduledTaskInfo -InputObject $existing | Select-Object LastRunTime, LastTaskResult, NextRunTime
        } else { Write-Output "Not installed" }
        return
    }
    if ($Action -eq "Remove") {
        if ($existing -and $PSCmdlet.ShouldProcess($name, "Remove discovery task")) {
            Unregister-ScheduledTask -InputObject $existing -Confirm:$false
        }
        return
    }
    if ($existing) { throw "Task already exists. Use Status to inspect it." }
}
if (-not $Python) {
    $Python = Join-Path (Split-Path -Parent $work) ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        $Python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
    }
}
$pythonExe = (Get-Item -LiteralPath $Python).FullName
$pythonWindowless = (Get-Item -LiteralPath (Join-Path (Split-Path -Parent $pythonExe) "pythonw.exe")).FullName
if (-not (Test-Path -LiteralPath (Join-Path $work "apply_bot\daily_discovery.py") -PathType Leaf)) {
    throw "Cannot find InternAgent."
}
$arguments = "-X utf8 -m apply_bot.daily_discovery --due"
$run = New-ScheduledTaskAction -Execute $pythonWindowless -Argument $arguments -WorkingDirectory $work
$triggers = @(
    New-ScheduledTaskTrigger -AtLogOn -User $owner
    New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
)
$principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$plan = New-ScheduledTask -Action $run -Trigger $triggers -Principal $principal -Settings $settings -Description $description
if ($Action -eq "Preview") {
    Write-Output "Preview only. No Windows task will be registered."
    $plan.Actions | Select-Object Execute, Arguments, WorkingDirectory | Format-List
    Write-Output ("Login plus interval: " + $plan.Triggers[1].Repetition.Interval)
    return
}
if ($PSCmdlet.ShouldProcess($name, "Register per-user discovery task")) {
    Register-ScheduledTask -TaskName $name -TaskPath "\" -InputObject $plan | Select-Object TaskName, State
}
